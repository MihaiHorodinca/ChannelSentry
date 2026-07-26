"""Tests for config.py: validate config loading and error handling."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from config import load_config


def _write_temp_yaml(content: dict, path: Path) -> None:
    """Write a YAML file to the given path."""
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(content, f)


def _write_env(path: Path, **kwargs: str) -> None:
    """Write a .env file at the given path."""
    lines = [f"{k}={v}" for k, v in kwargs.items()]
    path.write_text("\n".join(lines), encoding="utf-8")


class TestConfigErrors:
    """Tests for config load failures."""

    def test_missing_config_yaml(self, tmp_path):
        """Should exit with error when config.yaml is missing but .env exists."""
        env_path = tmp_path / ".env"
        _write_env(env_path, YOUTUBE_API_KEY="k1", DEEPSEEK_API_KEY="k2", GROQ_API_KEY="k3")

        with pytest.raises(SystemExit):
            load_config(config_path=str(tmp_path / "nonexistent.yaml"), env_path=str(env_path))

    def test_missing_env_file_falls_back_to_os_environ(self, tmp_path, monkeypatch):
        """Should not exit when .env is missing — uses os.environ instead (Docker mode)."""
        cfg_path = tmp_path / "config.yaml"
        _write_temp_yaml({
            "check_interval_minutes": 15,
            "channels": [],
            "notification": {"ntfy_server": "https://ntfy.sh", "ntfy_topic": "test"},
            "summarization": {"model": "deepseek-v4-pro", "prompt_file": "prompts/summary_prompt.txt"},
            "whisper": {"provider": "groq", "model": "whisper-large-v3", "max_upload_mb": 24, "chunk_duration_minutes": 20},
            "logging": {"level": "INFO", "file": "logs/app.log"},
        }, cfg_path)

        # Inject secrets via environment (Docker style), no .env file needed
        monkeypatch.setenv("YOUTUBE_API_KEY", "yt_docker_key")
        monkeypatch.setenv("DEEPSEEK_API_KEY", "ds_docker_key")
        monkeypatch.setenv("GROQ_API_KEY", "gr_docker_key")

        # Should load without SystemExit — .env is missing but os.environ has secrets
        loaded = load_config(config_path=str(cfg_path), env_path=str(tmp_path / ".env"))
        assert loaded["YOUTUBE_API_KEY"] == "yt_docker_key"
        assert loaded["DEEPSEEK_API_KEY"] == "ds_docker_key"
        assert loaded["GROQ_API_KEY"] == "gr_docker_key"

    def test_missing_required_secrets(self, tmp_path):
        """Should exit when secrets are missing."""
        cfg_path = tmp_path / "config.yaml"
        _write_temp_yaml({
            "check_interval_minutes": 15,
            "channels": [],
            "notification": {"ntfy_server": "https://ntfy.sh", "ntfy_topic": "test"},
            "summarization": {"model": "deepseek-v4-pro", "prompt_file": "prompts/summary_prompt.txt"},
            "whisper": {"provider": "groq", "model": "whisper-large-v3", "max_upload_mb": 24, "chunk_duration_minutes": 20},
            "logging": {"level": "INFO", "file": "logs/app.log"},
        }, cfg_path)

        env_path = tmp_path / ".env"
        _write_env(env_path, YOUTUBE_API_KEY="yt_key")  # missing DEEPSEEK and GROQ

        with pytest.raises(SystemExit):
            load_config(config_path=str(cfg_path), env_path=str(env_path))

    def test_missing_required_config_fields(self, tmp_path):
        """Should exit when required config sections are missing."""
        cfg_path = tmp_path / "config.yaml"
        _write_temp_yaml({
            "check_interval_minutes": 15,
            "channels": [],
            # Missing notification, whisper, logging
        }, cfg_path)

        env_path = tmp_path / ".env"
        _write_env(env_path, YOUTUBE_API_KEY="k1", DEEPSEEK_API_KEY="k2", GROQ_API_KEY="k3")

        with pytest.raises(SystemExit):
            load_config(config_path=str(cfg_path), env_path=str(env_path))

    def test_missing_channel_name(self, tmp_path):
        """Should exit when a channel entry is missing 'name'."""
        cfg_path = tmp_path / "config.yaml"
        _write_temp_yaml({
            "check_interval_minutes": 15,
            "channels": [{"id": "UC123"}],  # missing 'name'
            "notification": {"ntfy_server": "https://ntfy.sh", "ntfy_topic": "test"},
            "summarization": {"model": "deepseek-v4-pro", "prompt_file": "prompts/summary_prompt.txt"},
            "whisper": {"provider": "groq", "model": "whisper-large-v3", "max_upload_mb": 24, "chunk_duration_minutes": 20},
            "logging": {"level": "INFO", "file": "logs/app.log"},
        }, cfg_path)

        env_path = tmp_path / ".env"
        _write_env(env_path, YOUTUBE_API_KEY="k1", DEEPSEEK_API_KEY="k2", GROQ_API_KEY="k3")

        with pytest.raises(SystemExit):
            load_config(config_path=str(cfg_path), env_path=str(env_path))


class TestConfigSuccess:
    """Tests for successful config loads."""

    def test_successful_load(self, tmp_path):
        """Should load a valid config without errors, with API keys injected."""
        cfg_path = tmp_path / "config.yaml"
        _write_temp_yaml({
            "check_interval_minutes": 30,
            "channels": [{"id": "UC123", "name": "Test Channel"}],
            "notification": {"ntfy_server": "https://ntfy.sh", "ntfy_topic": "test-topic"},
            "summarization": {"model": "deepseek-v4-pro", "prompt_file": "prompts/summary_prompt.txt"},
            "whisper": {"provider": "groq", "model": "whisper-large-v3", "max_upload_mb": 24, "chunk_duration_minutes": 20},
            "logging": {"level": "DEBUG", "file": "logs/app.log"},
        }, cfg_path)

        env_path = tmp_path / ".env"
        _write_env(env_path, YOUTUBE_API_KEY="yt_key_abc", DEEPSEEK_API_KEY="ds_key_def", GROQ_API_KEY="gr_key_ghi")

        loaded = load_config(config_path=str(cfg_path), env_path=str(env_path))

        # Config fields preserved
        assert loaded["check_interval_minutes"] == 30
        assert len(loaded["channels"]) == 1
        assert loaded["channels"][0]["id"] == "UC123"
        assert loaded["channels"][0]["name"] == "Test Channel"

        # Secrets injected
        assert loaded["YOUTUBE_API_KEY"] == "yt_key_abc"
        assert loaded["DEEPSEEK_API_KEY"] == "ds_key_def"
        assert loaded["GROQ_API_KEY"] == "gr_key_ghi"

        # Notification config
        assert loaded["notification"]["ntfy_server"] == "https://ntfy.sh"
        assert loaded["notification"]["ntfy_topic"] == "test-topic"