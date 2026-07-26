"""YouTube Data API v3 integration for detecting new video uploads.

Quota-efficient: uses channels.list once per channel (cached), then
playlistItems.list and videos.list on each check. Never uses search.list.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

logger = logging.getLogger(__name__)


# Retry configuration: 3 attempts, exponential backoff 2s/4s/8s
_RETRY_KWARGS = {
    "stop": stop_after_attempt(3),
    "wait": wait_exponential(multiplier=2, min=2, max=8),
    "retry": retry_if_exception_type((HttpError, ConnectionError, TimeoutError)),
    "reraise": True,
}


def _get_youtube_client(api_key: str):
    """Build and return a YouTube Data API v3 service client.

    Args:
        api_key: YouTube Data API v3 key from environment.

    Returns:
        A googleapiclient Resource object for the YouTube API.
    """
    return build("youtube", "v3", developerKey=api_key)


@retry(**_RETRY_KWARGS)
def resolve_channel_uploads_playlist(api_key: str, channel_id: str) -> Optional[Dict[str, str]]:
    """Resolve a channel's uploads playlist ID via channels.list.

    Called once per channel on first sight. The uploads playlist ID
    is cached in the DB and never re-fetched.

    Args:
        api_key: YouTube Data API v3 key.
        channel_id: YouTube channel ID.

    Returns:
        Dict with 'channel_id', 'name', and 'uploads_playlist_id',
        or None if the channel was not found.
    """
    youtube = _get_youtube_client(api_key)
    logger.info("Resolving uploads playlist for channel %s", channel_id)

    request = youtube.channels().list(
        part="snippet,contentDetails",
        id=channel_id,
        maxResults=1,
    )
    response = request.execute()

    items = response.get("items", [])
    if not items:
        logger.warning("Channel %s not found via API", channel_id)
        return None

    channel_data = items[0]
    return {
        "channel_id": channel_id,
        "name": channel_data["snippet"]["title"],
        "uploads_playlist_id": channel_data["contentDetails"]["relatedPlaylists"]["uploads"],
    }


@retry(**_RETRY_KWARGS)
def fetch_playlist_items(api_key: str, uploads_playlist_id: str, max_results: int = 3) -> List[Dict[str, Any]]:
    """Fetch recent items from an uploads playlist.

    Uses playlistItems.list (1 quota unit per call). Returns the most
    recent items from the playlist.

    Args:
        api_key: YouTube Data API v3 key.
        uploads_playlist_id: The uploads playlist ID to query.
        max_results: Maximum number of results to return (1-50).

    Returns:
        List of playlist item dictionaries containing video IDs and metadata.
    """
    youtube = _get_youtube_client(api_key)
    logger.debug("Fetching playlist items for uploads playlist %s", uploads_playlist_id)

    request = youtube.playlistItems().list(
        part="snippet,contentDetails",
        playlistId=uploads_playlist_id,
        maxResults=max_results,
    )
    response = request.execute()

    items = response.get("items", [])
    logger.debug("Got %d playlist items for playlist %s", len(items), uploads_playlist_id)
    return items


@retry(**_RETRY_KWARGS)
def fetch_video_details(api_key: str, video_ids: List[str]) -> List[Dict[str, Any]]:
    """Fetch full metadata for a batch of video IDs.

    Uses videos.list (1 quota unit per call). Retrieves: title,
    published date, duration, and live broadcast status.

    Args:
        api_key: YouTube Data API v3 key.
        video_ids: List of YouTube video IDs (max 50).

    Returns:
        List of video detail dictionaries with keys:
        id, title, published_at, duration, live_broadcast_content.
    """
    if not video_ids:
        return []

    youtube = _get_youtube_client(api_key)
    ids_str = ",".join(video_ids)
    logger.debug("Fetching details for %d videos", len(video_ids))

    request = youtube.videos().list(
        part="snippet,contentDetails,liveStreamingDetails",
        id=ids_str,
        maxResults=50,
    )
    response = request.execute()

    results: List[Dict[str, Any]] = []
    for item in response.get("items", []):
        snippet = item.get("snippet", {})
        content_details = item.get("contentDetails", {})
        live_details = item.get("liveStreamingDetails", {})

        # Determine live broadcast status
        live_status = snippet.get("liveBroadcastContent", "none")

        # published_at from snippet (normal videos) or liveStreamingDetails (past streams)
        published_at = snippet.get("publishedAt", "")
        if live_details and not published_at:
            published_at = live_details.get("actualStartTime", live_details.get("scheduledStartTime", ""))

        results.append({
            "id": item["id"],
            "title": snippet.get("title", ""),
            "published_at": published_at,
            "duration": content_details.get("duration", ""),
            "live_broadcast_content": live_status,
        })

    return results


def _parse_duration_seconds(iso_duration: str) -> int:
    """Parse an ISO 8601 duration string to total seconds.

    Handles YouTube's duration format (e.g. 'PT45S', 'PT5M30S', 'PT1H2M10S').

    Args:
        iso_duration: ISO 8601 duration string from YouTube API.

    Returns:
        Total duration in seconds. Returns 0 if parsing fails.
    """
    pattern = re.compile(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?')
    match = pattern.match(iso_duration.strip())
    if not match:
        return 0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


def should_process_video(video_details: Dict[str, Any]) -> bool:
    """Determine whether a video should be processed.

    Videos are skipped if:
    - They are currently live or in 'upcoming' premiere state
    - They are YouTube Shorts (duration under 60 seconds)

    Only normal VODs (liveBroadcastContent == 'none') that are not
    Shorts are processed.

    Args:
        video_details: Dictionary from fetch_video_details.

    Returns:
        True if the video should be processed, False if it should be skipped.
    """
    video_id = video_details["id"]

    live_status = video_details.get("live_broadcast_content", "none")
    if live_status != "none":
        logger.info(
            "Skipping video %s: live_broadcast_content=%s",
            video_id,
            live_status,
        )
        return False

    duration_iso = video_details.get("duration", "")
    duration_sec = _parse_duration_seconds(duration_iso)
    if 0 < duration_sec < 60:
        logger.info(
            "Skipping video %s: YouTube Short (duration=%ds)",
            video_id,
            duration_sec,
        )
        return False

    return True


def detect_new_videos(
    api_key: str,
    channel_id: str,
    uploads_playlist_id: str,
    known_video_ids: List[str],
) -> List[Dict[str, Any]]:
    """Detect new videos for a channel that are not already known.

    Performs the full detection loop for one channel:
    1. Fetches recent playlist items.
    2. Filters out already-known video IDs.
    3. Fetches full metadata for new video IDs.
    4. Filters out live/upcoming videos.

    Args:
        api_key: YouTube Data API v3 key.
        channel_id: YouTube channel ID.
        uploads_playlist_id: Cached uploads playlist ID.
        known_video_ids: List of video IDs already in the database.

    Returns:
        List of new video detail dictionaries ready for processing.
    """
    playlist_items = fetch_playlist_items(api_key, uploads_playlist_id)

    # Extract video IDs from playlist items (returned newest-first by API)
    candidate_ids: List[str] = []
    for item in playlist_items:
        vid = item.get("contentDetails", {}).get("videoId", "")
        if vid and vid not in known_video_ids:
            candidate_ids.append(vid)

    if not candidate_ids:
        logger.info("No new videos found for channel %s", channel_id)
        return []

    # Limit to the N most recent new videos to avoid processing deep backlogs
    max_new = 1
    if len(candidate_ids) > max_new:
        logger.info(
            "Capping %d new candidates to latest %d for channel %s",
            len(candidate_ids),
            max_new,
            channel_id,
        )
        candidate_ids = candidate_ids[:max_new]

    logger.info(
        "Found %d new candidate videos for channel %s",
        len(candidate_ids),
        channel_id,
    )

    # Fetch full details
    video_details = fetch_video_details(api_key, candidate_ids)

    # Filter: only process videos that are fully available (not live/upcoming)
    new_videos = []
    for details in video_details:
        if should_process_video(details):
            details["channel_id"] = channel_id
            new_videos.append(details)
        else:
            logger.info("Video %s will be skipped (live/upcoming)", details["id"])

    logger.info(
        "After filtering, %d/%d videos are ready for processing for channel %s",
        len(new_videos),
        len(video_details),
        channel_id,
    )

    return new_videos