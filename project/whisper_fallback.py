"""Whisper transcription fallback via yt-dlp + ffmpeg + Groq API.

Downloads audio-only via yt-dlp, compresses/converts with ffmpeg,
optionally chunks large files, transcribes via Groq Whisper API,
and immediately cleans up all temp files.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

logger = logging.getLogger(__name__)

# Retry config for Groq API calls
_RETRY_KWARGS = {
    "stop": stop_after_attempt(3),
    "wait": wait_exponential(multiplier=2, min=2, max=10),
    "retry": retry_if_exception_type((requests.RequestException, ConnectionError, TimeoutError)),
    "reraise": True,
}

GROQ_API_URL = "https://api.groq.com/openai/v1/audio/transcriptions"


def _download_audio(video_id: str, temp_dir: Path) -> Path:
    """Download audio-only from a YouTube video using yt-dlp.

    Downloads best audio format, converted to opus at 32kbps,
    16kHz mono (lossless for Whisper purposes).

    Args:
        video_id: YouTube video ID.
        temp_dir: Directory to store the downloaded audio.

    Returns:
        Path to the downloaded audio file.

    Raises:
        subprocess.CalledProcessError: If yt-dlp fails.
    """
    output_template = str(temp_dir / f"{video_id}.%(ext)s")
    url = f"https://www.youtube.com/watch?v={video_id}"

    cmd = [
        "yt-dlp",
        "-f", "bestaudio",
        "--extract-audio",
        "--audio-format", "opus",
        "--audio-quality", "32K",
        "--postprocessor-args", "ffmpeg:-ar 16000 -ac 1",
        "-o", output_template,
        "--no-playlist",
        "--no-warnings",
        "--quiet",
        url,
    ]

    logger.info("Downloading audio for video %s via yt-dlp", video_id)
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600)

    # Find the output file
    opus_file = temp_dir / f"{video_id}.opus"
    if opus_file.exists():
        return opus_file

    # Fallback: try looking for any file starting with video_id
    for f in temp_dir.iterdir():
        if f.name.startswith(video_id) and f.suffix != ".tmp":
            return f

    raise FileNotFoundError(f"yt-dlp output not found for video {video_id}")


def _get_file_size_mb(path: Path) -> float:
    """Get file size in megabytes.

    Args:
        path: File path.

    Returns:
        Size in MB.
    """
    return path.stat().st_size / (1024 * 1024)


def _split_audio(audio_path: Path, chunk_duration_seconds: int, temp_dir: Path) -> List[Path]:
    """Split an audio file into sequential chunks using ffmpeg.

    Each chunk is written as an opus file.

    Args:
        audio_path: Path to the audio file to split.
        chunk_duration_seconds: Duration of each chunk in seconds.
        temp_dir: Directory to write chunk files.

    Returns:
        List of paths to chunk files, in order.
    """
    chunk_pattern = str(temp_dir / f"{audio_path.stem}_chunk_%03d.opus")
    logger.info(
        "Splitting %s into %d-second chunks",
        audio_path.name,
        chunk_duration_seconds,
    )

    cmd = [
        "ffmpeg",
        "-i", str(audio_path),
        "-f", "segment",
        "-segment_time", str(chunk_duration_seconds),
        "-c", "copy",
        "-reset_timestamps", "1",
        "-loglevel", "error",
        chunk_pattern,
    ]

    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)

    # Collect chunks in order
    chunks = sorted(
        [f for f in temp_dir.iterdir() if f.name.startswith(f"{audio_path.stem}_chunk_")],
        key=lambda x: x.name,
    )

    logger.info("Split into %d chunks", len(chunks))
    return chunks


@retry(**_RETRY_KWARGS)
def _transcribe_chunk(audio_path: Path, api_key: str, model: str) -> str:
    """Transcribe a single audio chunk via Groq Whisper API.

    Args:
        audio_path: Path to the audio file.
        api_key: Groq API key.
        model: Whisper model name (e.g. 'whisper-large-v3').

    Returns:
        Transcribed text.

    Raises:
        requests.RequestException: On API failure.
    """
    logger.debug("Transcribing chunk: %s (%.1f MB)", audio_path.name, _get_file_size_mb(audio_path))

    url = GROQ_API_URL
    headers = {"Authorization": f"Bearer {api_key}"}

    with open(audio_path, "rb") as f:
        files = {
            "file": (audio_path.name, f, "audio/opus"),
        }
        data = {
            "model": model,
            "response_format": "json",
        }

        response = requests.post(url, headers=headers, files=files, data=data, timeout=120)
        response.raise_for_status()

    result = response.json()
    return result.get("text", "")


def transcribe_via_whisper(
    video_id: str,
    api_key: str,
    whisper_config: Dict[str, Any],
) -> Optional[str]:
    """Full Whisper fallback pipeline for a YouTube video.

    Steps:
    1. Download audio-only via yt-dlp.
    2. Convert to 16kHz mono low-bitrate opus via ffmpeg.
    3. Split into chunks if exceeds Groq's 25MB free-tier limit.
    4. Transcribe each chunk via Groq Whisper API.
    5. Concatenate results.
    6. Immediately delete all temp files.

    Args:
        video_id: YouTube video ID.
        api_key: Groq API key.
        whisper_config: Whisper configuration from config.yaml.

    Returns:
        Full transcript text, or None if the pipeline fails.
    """
    model = whisper_config.get("model", "whisper-large-v3")
    max_upload_mb = whisper_config.get("max_upload_mb", 24)
    chunk_duration_minutes = whisper_config.get("chunk_duration_minutes", 20)
    chunk_duration_seconds = chunk_duration_minutes * 60

    temp_dir = Path(tempfile.mkdtemp(prefix="channelsentry_whisper_"))
    audio_path = None

    try:
        # Step 1: Download audio
        audio_path = _download_audio(video_id, temp_dir)
        file_size_mb = _get_file_size_mb(audio_path)
        logger.info(
            "Downloaded audio for %s: %.1f MB",
            video_id,
            file_size_mb,
        )

        # Step 3: Determine if chunking is needed
        if file_size_mb > max_upload_mb:
            logger.info(
                "Audio file (%.1f MB) exceeds %.0f MB limit, chunking",
                file_size_mb,
                max_upload_mb,
            )
            chunks = _split_audio(audio_path, chunk_duration_seconds, temp_dir)
        else:
            chunks = [audio_path]

        # Step 4: Transcribe each chunk
        transcripts: List[str] = []
        for i, chunk_path in enumerate(chunks):
            logger.info(
                "Transcribing chunk %d/%d for video %s",
                i + 1,
                len(chunks),
                video_id,
            )
            # Small delay between API calls to avoid rate limiting
            if i > 0:
                time.sleep(1)

            try:
                text = _transcribe_chunk(chunk_path, api_key, model)
                transcripts.append(text)
                logger.debug("Chunk %d transcribed: %d characters", i + 1, len(text))
            except Exception as e:
                logger.error("Failed to transcribe chunk %d for %s: %s", i + 1, video_id, e)
                # Continue with other chunks rather than failing entirely
                transcripts.append(f"[Transcription failed for segment {i + 1}]")

        # Concatenate
        full_text = " ".join(transcripts)
        logger.info(
            "Whisper transcription complete for %s: %d characters across %d chunks",
            video_id,
            len(full_text),
            len(chunks),
        )

        return full_text if full_text.strip() else None

    except subprocess.CalledProcessError as e:
        logger.error("Command failed for video %s: %s", video_id, e)
        if e.stderr:
            logger.error("stderr: %s", e.stderr)
        return None
    except FileNotFoundError as e:
        logger.error("Required tool not found: %s", e)
        return None
    except Exception:
        logger.error("Whisper pipeline failed for video %s", video_id, exc_info=True)
        return None
    finally:
        # Step 6: Clean up temp files immediately
        try:
            if temp_dir.exists():
                for f in temp_dir.iterdir():
                    try:
                        f.unlink()
                    except OSError:
                        logger.warning("Could not delete temp file: %s", f)
                temp_dir.rmdir()
                logger.debug("Cleaned up temp directory: %s", temp_dir)
        except OSError:
            logger.warning("Could not fully clean up temp directory: %s", temp_dir)