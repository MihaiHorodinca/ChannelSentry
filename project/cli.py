"""CLI commands for ChannelSentry using click.

Provides: add-channel, remove-channel, list-channels, run-once, dry-run, serve.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Dict

import click
import yaml

logger = logging.getLogger(__name__)


def _get_config_path() -> Path:
    """Get the path to config.yaml in the project root."""
    return Path(__file__).resolve().parent / "config.yaml"


def _load_config_yaml() -> Dict[str, Any]:
    """Load config.yaml as a raw dictionary (no .env validation needed)."""
    cfg_path = _get_config_path()
    if not cfg_path.exists():
        click.echo(f"ERROR: config.yaml not found at {cfg_path}", err=True)
        click.echo("Copy config.example.yaml to config.yaml and fill in your settings.")
        sys.exit(1)
    with open(cfg_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f.read())


def _save_config_yaml(cfg: Dict[str, Any]) -> None:
    """Save config dictionary back to config.yaml."""
    cfg_path = _get_config_path()
    with open(cfg_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, default_flow_style=False, allow_unicode=True, sort_keys=False)


def _extract_channel_id_from_url(url_or_id: str) -> str:
    """Extract a channel ID from a YouTube URL, or return as-is if it's already an ID.

    Handles:
    - Direct channel ID (UC...)
    - youtube.com/channel/UC...
    - youtube.com/@handle (returns handle as-is — could also resolve via API)
    - youtube.com/c/customname

    Args:
        url_or_id: A YouTube channel URL or raw channel ID.

    Returns:
        The channel ID.
    """
    import re

    # If it starts with UC and is ~24 chars, treat as channel ID
    if url_or_id.startswith("UC") and len(url_or_id) >= 24:
        return url_or_id

    # Try /channel/UC... pattern
    match = re.search(r"/channel/(UC[\w-]+)", url_or_id)
    if match:
        return match.group(1)

    # Try /@handle pattern — return as-is (will be resolved by API)
    match = re.search(r"/@([\w.-]+)", url_or_id)
    if match:
        handle = match.group(1)
        click.echo(f"Note: Detected handle @{handle}. The API will resolve this to a channel ID.")
        return f"@{handle}"

    # Try /c/customname pattern
    match = re.search(r"/c/([\w.-]+)", url_or_id)
    if match:
        custom = match.group(1)
        click.echo(f"Note: Detected custom URL /c/{custom}. The API will resolve this.")
        return custom

    # Return as-is if we can't parse it
    return url_or_id


@click.group()
def cli() -> None:
    """ChannelSentry — YouTube channel monitor & AI summarizer."""
    pass


@cli.command("add-channel")
@click.argument("channel_id_or_url")
@click.option("--name", default=None, help="Display name for the channel (auto-detected if omitted)")
@click.option("--ntfy-topic", default=None, help="Per-channel ntfy topic (overrides global notification.ntfy_topic)")
def add_channel(channel_id_or_url: str, name: str | None, ntfy_topic: str | None) -> None:
    """Add a YouTube channel to monitor.

    CHANNEL_ID_OR_URL can be a channel ID (UC...), a channel URL,
    or a @handle.
    """
    channel_id = _extract_channel_id_from_url(channel_id_or_url)
    cfg = _load_config_yaml()

    # Check if channel already exists
    channels: list = cfg.get("channels", [])
    existing = [ch for ch in channels if ch.get("id") == channel_id]
    if existing:
        click.echo(f"Channel {channel_id} is already in the config (name: {existing[0].get('name', 'N/A')})")
        return

    # Add the channel
    display_name = name or channel_id
    entry = {"id": channel_id, "name": display_name}
    if ntfy_topic:
        entry["ntfy_topic"] = ntfy_topic
    channels.append(entry)
    cfg["channels"] = channels
    _save_config_yaml(cfg)

    click.echo(f"Added channel: {channel_id} (name: {display_name})")
    if ntfy_topic:
        click.echo(f"  Per-channel ntfy topic: {ntfy_topic}")
    click.echo(f"Total channels monitored: {len(channels)}")
    click.echo("Note: The uploads playlist will be resolved on next startup.")


@cli.command("remove-channel")
@click.argument("channel_id")
def remove_channel(channel_id: str) -> None:
    """Remove a YouTube channel from monitoring.

    CHANNEL_ID is the YouTube channel ID (UC...).
    """
    cfg = _load_config_yaml()
    channels: list = cfg.get("channels", [])

    # Find the channel
    channel_data = None
    for ch in channels:
        if ch.get("id") == channel_id:
            channel_data = ch
            break

    if channel_data is None:
        click.echo(f"Channel {channel_id} not found in config.")
        sys.exit(1)

    # Remove it
    channels = [ch for ch in channels if ch.get("id") != channel_id]
    cfg["channels"] = channels
    _save_config_yaml(cfg)

    click.echo(f"Removed channel: {channel_data.get('name', channel_id)} ({channel_id})")
    click.echo(f"Total channels monitored: {len(channels)}")
    click.echo("Note: Existing video data for this channel is preserved in the database.")


@cli.command("list-channels")
def list_channels() -> None:
    """List all monitored YouTube channels."""
    cfg = _load_config_yaml()
    channels: list = cfg.get("channels", [])

    if not channels:
        click.echo("No channels configured.")
        click.echo("Use 'python main.py add-channel <channel_id_or_url>' to add one.")
        return

    click.echo(f"Monitored channels ({len(channels)}):")
    for i, ch in enumerate(channels, 1):
        click.echo(f"  {i}. {ch.get('name', 'N/A')} — {ch.get('id', 'N/A')}")


@cli.command("run-once")
def run_once() -> None:
    """Run a single detection-and-processing cycle (real run, DB is updated)."""
    from main import run_pipeline
    click.echo("Running single check cycle (real run, DB will be updated)...")
    run_pipeline(dry_run=False)
    click.echo("Cycle complete.")


@cli.command("dry-run")
def dry_run() -> None:
    """Run a full pipeline cycle without persisting to the database.

    Videos processed during a dry-run will be detected again on the next real run.
    """
    from main import run_pipeline
    click.echo("Running single check cycle (dry-run, DB will NOT be updated)...")
    run_pipeline(dry_run=True)
    click.echo("Dry-run complete.")


@cli.command("list-videos")
def list_videos() -> None:
    """List all videos in the database with their status."""
    from db import list_all_videos, get_db_path, init_db

    init_db()

    db_path = get_db_path()
    click.echo(f"Database: {db_path}")
    click.echo()

    videos = list_all_videos()
    if not videos:
        click.echo("No videos in the database.")
        return

    click.echo(f"{'Video ID':<14} {'Channel':<20} {'Status':<14} {'Title'}")
    click.echo("-" * 80)
    for v in videos:
        title = (v.get("title") or "")[:40]
        channel = (v.get("channel_name") or v.get("channel_id", ""))[:18]
        status = v.get("status", "?")
        click.echo(f"{v['video_id']:<14} {channel:<20} {status:<14} {title}")


@cli.command("reset-video")
@click.argument("video_id")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt.")
def reset_video(video_id: str, yes: bool) -> None:
    """Delete a video from the database so it can be re-processed.

    VIDEO_ID is the YouTube video ID (e.g. dQw4w9WgXcQ).
    """
    from db import delete_video, get_video, init_db

    init_db()

    existing = get_video(video_id)
    if existing is None:
        click.echo(f"Video {video_id} not found in the database.")
        return

    title = existing.get("title") or "(no title)"
    status = existing.get("status", "?")

    if not yes:
        click.echo(f"Video:    {title}")
        click.echo(f"ID:       {video_id}")
        click.echo(f"Status:   {status}")
        click.echo()
        if not click.confirm("Delete this video from the database?"):
            click.echo("Aborted.")
            return

    deleted = delete_video(video_id)
    if deleted:
        click.echo(f"Deleted video {video_id} ({title}). It will be re-detected on the next run.")
    else:
        click.echo(f"Failed to delete video {video_id}.")


@cli.command("serve")
def serve() -> None:
    """Start the scheduler loop (runs continuously)."""
    from main import main_serve
    click.echo("Starting ChannelSentry scheduler...")
    main_serve()


if __name__ == "__main__":
    cli()