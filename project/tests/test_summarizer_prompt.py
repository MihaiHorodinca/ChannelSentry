"""Tests for summarizer.py: validate prompt template loading and transcript substitution."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest


@pytest.fixture
def temp_prompt_file(tmp_path):
    """Create a temporary prompt template file matching the real format."""
    prompt_content = (
        "Channel: %%CHANNEL_NAME%%\n"
        "Video Title: %%VIDEO_TITLE%%\n\n"
        "Use this structure:\n"
        "## Main Topics Covered\n"
        "## In-Depth Findings Per Topic\n"
        "## Conclusions\n\n"
        "TRANSCRIPT:\n%%TRANSCRIPT%%\n"
    )
    prompt_path = tmp_path / "summary_prompt.txt"
    prompt_path.write_text(prompt_content, encoding="utf-8")
    return str(prompt_path)


@pytest.fixture
def sample_transcript():
    """Return a sample transcript for substitution."""
    return (
        "In this video we discuss three things. "
        "First, the importance of AI safety. "
        "Second, recent advances in LLM technology. "
        "Third, the future of prompt engineering."
    )


class MockResponse:
    """Mock response object for OpenAI API calls."""

    def __init__(self, content: str) -> None:
        self.choices = [MagicMock()]
        self.choices[0].message = MagicMock()
        self.choices[0].message.content = content


def test_prompt_template_loads_file(temp_prompt_file, sample_transcript):
    """The summarizer should load the prompt template from the file system."""
    from summarizer import _load_prompt_template

    template = _load_prompt_template(temp_prompt_file)
    assert "%%CHANNEL_NAME%%" in template
    assert "%%VIDEO_TITLE%%" in template
    assert "%%TRANSCRIPT%%" in template


def test_prompt_template_missing_file():
    """Should raise FileNotFoundError when prompt file does not exist."""
    from summarizer import _load_prompt_template

    with pytest.raises(FileNotFoundError):
        _load_prompt_template("/nonexistent/path/prompt.txt")


def test_prompt_template_substitution(temp_prompt_file, sample_transcript):
    """Prompt should correctly substitute placeholders."""
    from summarizer import _load_prompt_template, _build_prompt

    template = _load_prompt_template(temp_prompt_file)

    prompt = _build_prompt(
        transcript=sample_transcript,
        video_title="Test Video Title",
        channel_name="Test Channel",
        prompt_template=template,
    )

    assert "Test Channel" in prompt
    assert "Test Video Title" in prompt
    assert sample_transcript in prompt
    # Original placeholders should be gone
    assert "%%CHANNEL_NAME%%" not in prompt
    assert "%%VIDEO_TITLE%%" not in prompt
    assert "%%TRANSCRIPT%%" not in prompt


@patch("summarizer.OpenAI")
def test_summarize_transcript_calls_api(mock_openai, temp_prompt_file, sample_transcript):
    """summarize_transcript should call the DeepSeek API with the prompt and return result."""
    mock_client = MagicMock()
    mock_response = MockResponse(
        "## Main Topics Covered\n- Topic 1\n\n## In-Depth Findings\nDetails...\n\n## Conclusions\nTakeaway"
    )
    mock_client.chat.completions.create.return_value = mock_response
    mock_openai.return_value = mock_client

    from summarizer import summarize_transcript

    # Mock _load_prompt_template to use our temp file
    with patch("summarizer._load_prompt_template", return_value="Test prompt: %%TRANSCRIPT%%"):
        result = summarize_transcript(
            transcript=sample_transcript,
            video_title="Test Video",
            channel_name="Test Channel",
            api_key="sk-test-key",
            cfg={"summarization": {"model": "deepseek-v4-pro", "prompt_file": temp_prompt_file}},
        )

    assert result is not None
    assert "Main Topics Covered" in result
    mock_client.chat.completions.create.assert_called_once()


@patch("summarizer.OpenAI")
def test_summarize_transcript_api_error_returns_none(mock_openai, temp_prompt_file, sample_transcript):
    """If the API call fails, summarize_transcript should return None."""
    mock_client = MagicMock()
    mock_client.chat.completions.create.side_effect = Exception("API connection error")
    mock_openai.return_value = mock_client

    from summarizer import summarize_transcript

    with patch("summarizer._load_prompt_template", return_value="Test prompt: %%TRANSCRIPT%%"):
        result = summarize_transcript(
            transcript=sample_transcript,
            video_title="Test Video",
            channel_name="Test Channel",
            api_key="sk-test-key",
            cfg={"summarization": {"model": "deepseek-v4-pro", "prompt_file": temp_prompt_file}},
        )

    assert result is None


def test_is_already_summarized():
    """is_already_summarized should detect if a video has an existing summary."""
    from summarizer import is_already_summarized

    assert is_already_summarized({"summary_text": "A summary"}) is True
    assert is_already_summarized({"summary_text": None}) is False
    assert is_already_summarized({"summary_text": ""}) is False
    assert is_already_summarized({}) is False