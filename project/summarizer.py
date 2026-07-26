"""Summarization module using the DeepSeek V4-Pro API.

Builds a prompt from an editable template file, sends the full
transcript to DeepSeek in a single call (1M token context window),
and returns the structured summary.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from openai import OpenAI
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
    "wait": wait_exponential(multiplier=2, min=2, max=10),
    "retry": retry_if_exception_type((requests.RequestException, ConnectionError, TimeoutError, Exception)),
    "reraise": True,
}


def _load_prompt_template(prompt_file_path: str) -> str:
    """Load the summarization prompt template from a file.

    Args:
        prompt_file_path: Path to the prompt template file.

    Returns:
        The prompt template string.

    Raises:
        FileNotFoundError: If the prompt file doesn't exist.
    """
    # Resolve relative to project root
    root = Path(__file__).resolve().parent
    full_path = root / prompt_file_path

    if not full_path.exists():
        raise FileNotFoundError(f"Prompt template file not found: {full_path}")

    with open(full_path, "r", encoding="utf-8") as f:
        template = f.read().strip()

    if not template:
        raise ValueError(f"Prompt template file is empty: {full_path}")

    logger.info("Loaded prompt template from %s (%d characters)", prompt_file_path, len(template))
    return template


def _build_prompt(transcript: str, video_title: str, channel_name: str, prompt_template: str) -> str:
    """Build the final prompt by substituting video metadata into the template.

    Args:
        transcript: Full video transcript text.
        video_title: Title of the video.
        channel_name: Name of the YouTube channel.
        prompt_template: The raw prompt template with {placeholders}.

    Returns:
        The populated prompt string ready to send to the API.
    """
    prompt = (
        prompt_template
        .replace("%%CHANNEL_NAME%%", channel_name)
        .replace("%%VIDEO_TITLE%%", video_title)
        .replace("%%TRANSCRIPT%%", transcript)
    )
    return prompt


@retry(**_RETRY_KWARGS)
def _call_deepseek_api(prompt: str, api_key: str, model: str) -> str:
    """Call the DeepSeek V4-Pro API for summarization.

    Uses the OpenAI-compatible chat completions endpoint.

    Args:
        prompt: The full prompt with transcript to summarize.
        api_key: DeepSeek API key.
        model: Model name (e.g. 'deepseek-v4-pro').

    Returns:
        The summary text from the API.

    Raises:
        Exception: On API failure after retries.
    """
    logger.info("Calling DeepSeek API (model=%s, prompt length=%d)", model, len(prompt))

    client = OpenAI(
        api_key=api_key,
        base_url="https://api.deepseek.com/v1",
    )

    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": prompt,
            }
        ],
        temperature=0.3,
    )

    summary = response.choices[0].message.content or ""
    logger.info("DeepSeek API returned summary: %d characters", len(summary))
    return summary


def summarize_transcript(
    transcript: str,
    video_title: str,
    channel_name: str,
    api_key: str,
    cfg: Dict[str, Any],
) -> Optional[str]:
    """Summarize a video transcript using DeepSeek V4-Pro.

    Loads the prompt template, builds the prompt with video metadata,
    sends to DeepSeek API, and returns the structured summary.

    Args:
        transcript: Full transcript text.
        video_title: Video title.
        channel_name: Channel name.
        api_key: DeepSeek API key.
        cfg: Full application configuration (for summarization settings).

    Returns:
        Summary text, or None if summarization fails.
    """
    summarization_cfg = cfg.get("summarization", {})
    model = summarization_cfg.get("model", "deepseek-v4-pro")
    prompt_file = summarization_cfg.get("prompt_file", "prompts/summary_prompt.txt")

    try:
        # Load prompt template
        prompt_template = _load_prompt_template(prompt_file)

        # Build the full prompt
        prompt = _build_prompt(transcript, video_title, channel_name, prompt_template)

        # Call the API
        summary = _call_deepseek_api(prompt, api_key, model)

        if not summary or not summary.strip():
            logger.warning("DeepSeek returned empty summary for video")
            return None

        return summary

    except FileNotFoundError:
        logger.error("Prompt template file not found: %s", prompt_file)
        return None
    except ValueError as e:
        logger.error("Prompt template error: %s", e)
        return None
    except Exception:
        logger.error("Summarization failed", exc_info=True)
        return None


def is_already_summarized(video: Dict[str, Any]) -> bool:
    """Check if a video already has a stored summary (cache hit).

    Args:
        video: Video dictionary from the database.

    Returns:
        True if the video already has a summary_text, False otherwise.
    """
    return bool(video.get("summary_text"))