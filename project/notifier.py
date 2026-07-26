"""Notification module for sending summaries via ntfy.sh.

Sends one notification per new video via HTTP POST to the public
ntfy.sh server. Attaches the HTML summary as a downloadable file
and includes a "Watch on YouTube" action button.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from typing import Any, Dict

import requests
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

logger = logging.getLogger(__name__)

# Retry configuration: 3 attempts, exponential backoff
_RETRY_KWARGS = {
    "stop": stop_after_attempt(3),
    "wait": wait_exponential(multiplier=2, min=2, max=8),
    "retry": retry_if_exception_type((requests.RequestException, ConnectionError, TimeoutError)),
    "reraise": True,
}


def _sanitize_filename(name: str) -> str:
    """Sanitize a string for use as a filename and HTTP header.

    Decomposes Unicode (smart-quotes → ASCII equivalents), then
    drops any remaining non-ASCII characters.  The result is safe
    for Latin-1 HTTP headers and most filesystems.
    """
    # Replace whitespace with single spaces, then collapse
    name = " ".join(name.split())
    # Decompose smart-quotes / ligatures into ASCII equivalents
    name = unicodedata.normalize("NFKD", name)
    # Drop any remaining non-ASCII characters (Cyrillic, CJK, emoji, etc.)
    safe = "".join(c for c in name if ord(c) < 128 and (c.isalnum() or c in " _-."))
    safe = safe.strip()
    # Limit to 80 chars
    if len(safe) > 80:
        safe = safe[:77] + "..."
    return safe or "report"


@retry(**_RETRY_KWARGS)
def send_notification(
    channel_name: str,
    video_title: str,
    html_summary: str,
    video_id: str,
    ntfy_server: str,
    ntfy_topic: str,
) -> bool:
    """Send a notification via ntfy.sh for a single video.

    Attaches the HTML summary as a downloadable file attachment
    using ntfy's Filename header support.

    Args:
        channel_name: YouTube channel display name.
        video_title: Video title (used as notification title).
        html_summary: Full HTML summary content.
        video_id: YouTube video ID (for click-action URL).
        ntfy_server: ntfy.sh server URL (e.g. 'https://ntfy.sh').
        ntfy_topic: ntfy topic name to publish to.

    Returns:
        True if the notification was sent successfully, False otherwise.
    """
    # Normalize title for HTTP header (Latin-1 safe, decomposes
    #  smart-quotes / em-dashes and replaces any remaining non-
    #  Latin-1 codepoints)
    title = unicodedata.normalize("NFKD", video_title).encode("latin-1", errors="replace").decode("latin-1")
    video_url = f"https://youtube.com/watch?v={video_id}"

    # Build an action button that opens YouTube without dismissing the notification
    actions = [
        {
            "action": "view",
            "label": "Watch on YouTube",
            "url": video_url,
            "clear": False,
        }
    ]

    # Generate a safe filename from the video title
    safe_title = _sanitize_filename(video_title)
    filename = f"{safe_title}.html"

    logger.info("Sending ntfy notification for video %s (attachment: %s)", video_id, filename)

    response = requests.post(
        f"{ntfy_server}/{ntfy_topic}",
        data=html_summary.encode("utf-8"),
        headers={
            "Title": title,
            "Message": "",
            "Filename": filename,
            "Actions": json.dumps(actions),
            "Priority": "default",
            "Tags": "robot,information_source",
        },
        timeout=30,
    )

    if response.status_code in (200, 201, 202):
        logger.info("ntfy notification sent successfully for video %s", video_id)
        return True
    else:
        logger.error(
            "ntfy notification failed for video %s: HTTP %d - %s",
            video_id,
            response.status_code,
            response.text,
        )
        return False


def send_video_notification(
    channel_name: str,
    video: Dict[str, Any],
    config: Dict[str, Any],
    ntfy_topic_override: str | None = None,
) -> bool:
    """Send a notification for a processed video.

    Convenience wrapper that extracts notification config and calls
    send_notification.

    Args:
        channel_name: YouTube channel display name.
        video: Video dictionary from database with 'id', 'title', 'summary_text'.
        config: Full application configuration.
        ntfy_topic_override: Optional per-channel ntfy topic. Falls back
                             to notification.ntfy_topic from config if None.

    Returns:
        True if notification was sent, False otherwise.
    """
    notif_cfg = config.get("notification", {})
    ntfy_server = notif_cfg.get("ntfy_server", "https://ntfy.sh")

    # Use per-channel override if provided, otherwise global default
    ntfy_topic = ntfy_topic_override or notif_cfg.get("ntfy_topic", "")

    if not ntfy_topic:
        logger.error("ntfy_topic not configured — cannot send notification")
        return False

    try:
        return send_notification(
            channel_name=channel_name,
            video_title=video.get("title", "Untitled"),
            html_summary=video.get("summary_text", ""),
            video_id=video.get("video_id", video.get("id", "")),
            ntfy_server=ntfy_server,
            ntfy_topic=ntfy_topic,
        )
    except Exception:
        logger.error("Failed to send notification for video %s", video.get("id"), exc_info=True)
        return False
