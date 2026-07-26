"""Main entrypoint for ChannelSentry.

Wires all modules together. Provides:
- run_pipeline(): Single detection-and-processing cycle.
- main_serve(): Starts the APScheduler loop.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time
from typing import Any, Dict, List

from dotenv import load_dotenv

from config import load_config
from db import get_connection, init_db, list_known_video_ids, get_channel, upsert_channel, insert_video, update_video
from logging_config import setup_logging
from youtube_detector import detect_new_videos, resolve_channel_uploads_playlist
from transcript import get_transcript
from summarizer import summarize_transcript, is_already_summarized
from notifier import send_video_notification

logger = logging.getLogger(__name__)


def _reconcile_channels(cfg: Dict[str, Any]) -> None:
    """Ensure all configured channels exist in the database.

    For each channel in config.yaml, resolves its uploads playlist ID
    if not already cached, and upserts into the channels table.

    Args:
        cfg: Validated application configuration.
    """
    api_key = cfg["YOUTUBE_API_KEY"]
    channels: list = cfg.get("channels", [])

    for ch_cfg in channels:
        channel_id = ch_cfg["id"]
        config_name = ch_cfg.get("name", channel_id)

        # Skip channels that are not proper channel IDs (e.g., @handles)
        # The user needs to provide a UC... ID or let the API resolve it
        existing = get_channel(channel_id)

        if existing is None or not existing.get("uploads_playlist_id"):
            # Resolve via API
            logger.info("Resolving channel info for %s", channel_id)
            channel_info = resolve_channel_uploads_playlist(api_key, channel_id)

            if channel_info is None:
                logger.error(
                    "Could not resolve channel %s. Make sure it's a valid channel ID (UC...). "
                    "Use 'python main.py add-channel <id_or_url>' to update.",
                    channel_id,
                )
                continue

            # Use API-provided name if config didn't specify a custom one
            if config_name == channel_id:
                channel_info["name"] = channel_info.get("name", config_name)
            else:
                channel_info["name"] = config_name

            # Carry per-channel ntfy_topic from config (None if not set)
            channel_info["ntfy_topic"] = ch_cfg.get("ntfy_topic")

            upsert_channel(channel_info)
            logger.info(
                "Channel %s resolved: name=%s, uploads_playlist=%s",
                channel_id,
                channel_info["name"],
                channel_info["uploads_playlist_id"],
            )
        else:
            # Channel exists, update name and ntfy_topic if changed in config
            name_changed = config_name != channel_id and config_name != existing.get("name")
            config_topic = ch_cfg.get("ntfy_topic")
            topic_changed = config_topic != existing.get("ntfy_topic")

            if name_changed or topic_changed:
                upsert_channel({
                    "channel_id": channel_id,
                    "name": config_name if name_changed else existing["name"],
                    "uploads_playlist_id": existing["uploads_playlist_id"],
                    "ntfy_topic": config_topic,
                })


def _process_video(
    video: Dict[str, Any],
    channel_name: str,
    cfg: Dict[str, Any],
    dry_run: bool,
    ntfy_topic: str | None = None,
) -> None:
    """Process a single new video: transcript → summarize → notify.

    Args:
        video: Video detail dictionary from youtube_detector.
        channel_name: Display name of the channel.
        cfg: Full application configuration.
        dry_run: If True, do not persist results to the database.
        ntfy_topic: Optional per-channel ntfy topic override.
    """
    video_id = video["id"]
    logger.info("Processing video: %s - %s", video_id, video.get("title", ""))

    # Step 1: Get transcript
    transcript_text, transcript_source = get_transcript(
        video_id,
        cfg["GROQ_API_KEY"],
        cfg.get("whisper", {}),
    )

    if transcript_text is None:
        logger.error("Could not get transcript for video %s", video_id)
        if not dry_run:
            insert_video({
                "video_id": video_id,
                "channel_id": video["channel_id"],
                "title": video.get("title", ""),
                "published_at": video.get("published_at", ""),
                "status": "failed",
                "error_message": "Failed to retrieve transcript (both caption and Whisper paths)",
            })
        return

    # Step 2: Summarize
    summary = summarize_transcript(
        transcript_text,
        video.get("title", ""),
        channel_name,
        cfg["DEEPSEEK_API_KEY"],
        cfg,
    )

    if summary is None:
        logger.error("Could not summarize video %s", video_id)
        if not dry_run:
            insert_video({
                "video_id": video_id,
                "channel_id": video["channel_id"],
                "title": video.get("title", ""),
                "published_at": video.get("published_at", ""),
                "transcript_source": transcript_source,
                "status": "failed",
                "error_message": "Failed to summarize (DeepSeek API error)",
            })
        return

    # Step 3: Save to DB (skip if dry-run)
    if not dry_run:
        insert_video({
            "video_id": video_id,
            "channel_id": video["channel_id"],
            "title": video.get("title", ""),
            "published_at": video.get("published_at", ""),
            "transcript_source": transcript_source,
            "summary_text": summary,
            "status": "summarized",
        })

    # Step 4: Send notification
    video_record = {
        "video_id": video_id,
        "id": video_id,
        "title": video.get("title", ""),
        "summary_text": summary,
    }
    notification_sent = send_video_notification(channel_name, video_record, cfg, ntfy_topic_override=ntfy_topic)

    # Step 5: Update status to 'notified' if notification succeeded
    if notification_sent and not dry_run:
        update_video(video_id, {"status": "notified"})
        logger.info("Video %s fully processed and notified", video_id)
    elif notification_sent:
        logger.info("Video %s processed (dry-run, notification sent but DB not updated)", video_id)
    elif not dry_run:
        logger.warning("Video %s summarized but notification failed", video_id)


def _run_cycle(dry_run: bool) -> None:
    """Execute one full detection-and-processing cycle.

    Args:
        dry_run: If True, do not write status updates to the database.
    """
    # Load config
    try:
        load_dotenv()
        cfg = load_config()
        setup_logging(cfg)
    except SystemExit:
        raise
    except Exception:
        logging.error("Failed to load configuration", exc_info=True)
        sys.exit(1)

    logger.info("Starting %s cycle", "dry-run" if dry_run else "real")

    # Initialize database
    init_db()

    # Reconcile channels (resolve uploads playlist IDs for new channels)
    _reconcile_channels(cfg)

    api_key = cfg["YOUTUBE_API_KEY"]
    channels: list = cfg.get("channels", [])

    total_new = 0
    for ch_cfg in channels:
        channel_id = ch_cfg["id"]

        # Get channel info from DB (should exist after reconciliation)
        db_channel = get_channel(channel_id)
        if db_channel is None:
            logger.warning("Channel %s not found in database, skipping", channel_id)
            continue

        channel_name = db_channel["name"]
        uploads_playlist_id = db_channel["uploads_playlist_id"]
        ntfy_topic = db_channel.get("ntfy_topic")  # None if not set, falls back to global

        if not uploads_playlist_id:
            logger.warning("Channel %s has no uploads playlist ID, skipping", channel_id)
            continue

        # Get known video IDs for this channel
        known_ids = list_known_video_ids(channel_id)

        # Detect new videos
        try:
            new_videos = detect_new_videos(api_key, channel_id, uploads_playlist_id, known_ids)
        except Exception:
            logger.error("Detection failed for channel %s", channel_id, exc_info=True)
            continue

        if not new_videos:
            logger.info("No new videos for channel %s (%s)", channel_name, channel_id)
            continue

        total_new += len(new_videos)
        logger.info("Processing %d new videos for channel %s", len(new_videos), channel_name)

        # Process each new video
        for video in new_videos:
            try:
                _process_video(video, channel_name, cfg, dry_run, ntfy_topic=ntfy_topic)
            except Exception:
                logger.error(
                    "Unhandled error processing video %s for channel %s",
                    video.get("id", "unknown"),
                    channel_id,
                    exc_info=True,
                )
                # Mark as failed in DB (skip if dry-run)
                if not dry_run:
                    insert_video({
                        "video_id": video.get("id", ""),
                        "channel_id": channel_id,
                        "title": video.get("title", ""),
                        "published_at": video.get("published_at", ""),
                        "status": "failed",
                        "error_message": f"Unhandled error: {sys.exc_info()[1]}",
                    })
                # Continue to next video
                continue

    logger.info("Cycle complete: processed %d new videos total", total_new)


def run_pipeline(dry_run: bool = False) -> None:
    """Public entry point: run a single pipeline cycle.

    Args:
        dry_run: If True, skip database persistence.
    """
    _run_cycle(dry_run)


def main_serve() -> None:
    """Start the scheduler and run continuously.

    Loads config, starts APScheduler, and blocks until interrupted.
    """
    # Load config and setup logging first
    load_dotenv()
    cfg = load_config()
    setup_logging(cfg)

    from scheduler import run_scheduler

    logger.info("ChannelSentry starting in serve mode")

    # Initialize DB
    init_db()

    # Reconcile channels on startup
    _reconcile_channels(cfg)

    # Define the job function as a closure that captures cfg
    def _tick() -> None:
        _run_cycle(dry_run=False)

    # Start scheduler
    scheduler = run_scheduler(cfg, _tick)

    # Run immediately on startup too
    logger.info("Running initial check on startup")
    try:
        _tick()
    except Exception:
        logger.error("Initial check failed", exc_info=True)

    # Block until interrupted
    def _shutdown(signum, frame):
        logger.info("Received signal %s, shutting down", signum)
        scheduler.shutdown(wait=False)
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    logger.info("Scheduler running. Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down")
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    # When run directly, default to serve mode
    from cli import cli
    cli()