"""Transcript retrieval for YouTube videos.

Primary path: youtube-transcript-api for original-language captions.
Fallback path: yt-dlp audio extraction + Groq Whisper (via whisper_fallback.py).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import (
    TranscriptsDisabled,
    NoTranscriptFound,
    VideoUnavailable,
)

logger = logging.getLogger(__name__)

# Retry configuration for transcript API calls
_RETRY_KWARGS = {
    "stop": stop_after_attempt(3),
    "wait": wait_exponential(multiplier=2, min=1, max=8),
    "retry": retry_if_exception_type((ConnectionError, TimeoutError)),
    "reraise": True,
}


@retry(**_RETRY_KWARGS)
def fetch_captions(video_id: str) -> Optional[str]:
    """Fetch original-language captions for a YouTube video.

    Uses youtube-transcript-api (v1.x instance API) to retrieve
    the transcript. Prefers English, falls back to any language.

    Args:
        video_id: YouTube video ID.

    Returns:
        Full transcript text as a single string, or None if no
        captions are available.
    """
    logger.info("Attempting to fetch captions for video %s", video_id)

    api = YouTubeTranscriptApi()

    # Try English captions first, then fall back to any available language
    for attempt_languages in (["en"], []):
        try:
            transcript = api.fetch(video_id, languages=attempt_languages or None)
        except NoTranscriptFound:
            if attempt_languages:
                # Try again with any language
                continue
            logger.info("No transcript found for video %s", video_id)
            return None
        except (TranscriptsDisabled, VideoUnavailable):
            logger.info(
                "No transcript track available for video %s", video_id
            )
            return None
        except Exception:
            logger.warning(
                "Unexpected error fetching transcript for %s",
                video_id,
                exc_info=True,
            )
            return None
        else:
            # Success — build full text from snippet objects
            full_text = " ".join(
                snippet.text for snippet in transcript if snippet.text
            )

            if not full_text:
                logger.info("Empty transcript for video %s", video_id)
                return None

            logger.info(
                "Successfully fetched captions for video %s "
                "(%d characters)",
                video_id,
                len(full_text),
            )
            return full_text

    # Exhausted all attempts without success
    return None


def get_transcript(
    video_id: str,
    api_key: str,
    whisper_config: Dict[str, Any],
) -> tuple[Optional[str], Optional[str]]:
    """Get transcript for a video, trying captions first, then Whisper fallback.

    Primary path: youtube-transcript-api (captions).
    Fallback path: yt-dlp + ffmpeg + Groq Whisper.

    Args:
        video_id: YouTube video ID.
        api_key: Groq API key for Whisper fallback.
        whisper_config: Configuration dictionary for whisper settings.

    Returns:
        Tuple of (transcript_text, source) where source is 'caption' or
        'whisper'. Both are None if both paths fail.
    """
    # Primary path: captions
    logger.info(
        "Getting transcript for video %s (primary: captions)", video_id
    )

    transcript_text = fetch_captions(video_id)
    if transcript_text:
        return transcript_text, "caption"

    # Fallback path: Whisper via Groq
    logger.info(
        "Captions not available for %s, falling back to Whisper", video_id
    )

    # Small delay to avoid rate-limiting on unofficial endpoints
    time.sleep(1)

    try:
        from whisper_fallback import transcribe_via_whisper

        transcript_text = transcribe_via_whisper(
            video_id, api_key, whisper_config
        )
        if transcript_text:
            return transcript_text, "whisper"
    except ImportError:
        logger.error(
            "whisper_fallback module not available", exc_info=True
        )
    except Exception:
        logger.error(
            "Whisper fallback failed for video %s",
            video_id,
            exc_info=True,
        )

    return None, None