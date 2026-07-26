"""Configuration loading and validation.

Loads config.yaml and .env, validates all required fields and secrets
are present, and exits with a clear error message if any are missing.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml
from dotenv import load_dotenv, dotenv_values


class ConfigError(Exception):
    """Raised when configuration is invalid or incomplete."""


def _find_project_root() -> Path:
    """Find the project root directory (where this config.py lives)."""
    return Path(__file__).resolve().parent


def _load_yaml(path: Path) -> Dict[str, Any]:
    """Load and parse a YAML file.

    Args:
        path: Path to the YAML file.

    Returns:
        Parsed YAML content as a dictionary.

    Raises:
        ConfigError: If the file is missing or contains invalid YAML.
    """
    if not path.exists():
        raise ConfigError(f"Configuration file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f.read())
        if data is None:
            raise ConfigError(f"Configuration file is empty: {path}")
        return data
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}")


def _validate_required(data: Dict[str, Any], path: str, required_keys: List[str]) -> None:
    """Validate that all required keys are present and non-empty in a dict.

    Args:
        data: The dictionary to check.
        path: Dot-notation path for error messages (e.g. 'config.notification').
        required_keys: List of key names that must be present and non-empty.

    Raises:
        ConfigError: If any required key is missing or empty.
    """
    for key in required_keys:
        if key not in data:
            raise ConfigError(f"Missing required config key: '{path}.{key}'")
        if data[key] is None or (isinstance(data[key], str) and data[key].strip() == ""):
            raise ConfigError(f"Config key '{path}.{key}' is empty but must be set")


def validate_config(cfg: Dict[str, Any]) -> None:
    """Validate the full configuration structure.

    Args:
        cfg: The parsed config.yaml dictionary.

    Raises:
        ConfigError: If any required section or key is missing/invalid.
    """
    # Top-level keys
    for key in ["check_interval_minutes", "channels", "notification", "summarization", "whisper", "logging"]:
        if key not in cfg:
            raise ConfigError(f"Missing required config section: '{key}'")

    if not isinstance(cfg["check_interval_minutes"], (int, float)) or cfg["check_interval_minutes"] <= 0:
        raise ConfigError("'check_interval_minutes' must be a positive number")

    if not isinstance(cfg["channels"], list):
        raise ConfigError("'channels' must be a list")
    for i, ch in enumerate(cfg["channels"]):
        if not isinstance(ch, dict):
            raise ConfigError(f"channels[{i}] must be a dictionary with 'id' and 'name'")
        if "id" not in ch or not ch["id"]:
            raise ConfigError(f"channels[{i}] is missing 'id'")
        if "name" not in ch or not ch["name"]:
            raise ConfigError(f"channels[{i}] is missing 'name'")
        # ntfy_topic is optional per-channel override; falls back to notification.ntfy_topic
        if "ntfy_topic" in ch and not isinstance(ch.get("ntfy_topic"), str):
            raise ConfigError(f"channels[{i}]: 'ntfy_topic' must be a string if provided")

    _validate_required(cfg["notification"], "notification", ["ntfy_server", "ntfy_topic"])
    _validate_required(cfg["summarization"], "summarization", ["model", "prompt_file"])
    _validate_required(cfg["whisper"], "whisper", ["provider", "model", "max_upload_mb", "chunk_duration_minutes"])
    _validate_required(cfg["logging"], "logging", ["level", "file"])


def validate_secrets(env_vars: Dict[str, str]) -> None:
    """Validate that all required secrets are present in environment.

    Args:
        env_vars: Dictionary of environment variables (e.g. loaded from .env).

    Raises:
        ConfigError: If any required secret is missing or empty.
    """
    required = ["YOUTUBE_API_KEY", "DEEPSEEK_API_KEY", "GROQ_API_KEY"]
    for key in required:
        value = env_vars.get(key, "")
        if not value:
            raise ConfigError(f"Missing required secret: '{key}'. Check your .env file.")


def _log_resolved_config(cfg: Dict[str, Any]) -> None:
    """Log the resolved configuration with secrets redacted.

    Args:
        cfg: Full configuration dict with injected secrets.
    """
    logger = logging.getLogger(__name__)

    safe: Dict[str, Any] = {}
    for key, value in cfg.items():
        if "API_KEY" in key:
            safe[key] = "***REDACTED***"
        elif isinstance(value, dict):
            safe[key] = {
                k: "***REDACTED***" if "API_KEY" in k.upper() else v
                for k, v in value.items()
            }
        else:
            safe[key] = value
    logger.info("Resolved configuration: %s", safe)


def load_config(config_path: str | None = None, env_path: str | None = None) -> Dict[str, Any]:
    """Load and validate all configuration.

    Loads .env from project root, then loads and validates config.yaml.
    Exits the process if validation fails, printing a clear error message.

    Args:
        config_path: Optional explicit path to config.yaml.
                     Defaults to 'config.yaml' in the project root.
        env_path: Optional explicit path to .env file.
                  Defaults to '.env' in the project root.

    Returns:
        A dictionary with the validated configuration, including injected
        secret keys (YOUTUBE_API_KEY, DEEPSEEK_API_KEY, GROQ_API_KEY).
    """
    project_root = _find_project_root()

    # Load secrets: prefer .env file, but fall back to os.environ (Docker case)
    if env_path is None:
        _env_path = project_root / ".env"
    else:
        _env_path = Path(env_path)

    if _env_path.exists():
        # Local/dev: read .env file directly
        env_vars = dotenv_values(str(_env_path))
        # Also load into os.environ so other modules can read secrets directly
        load_dotenv(dotenv_path=str(_env_path), override=True)
    else:
        # Docker/no .env file: pick secrets from the environment
        env_vars = dict(os.environ)

    try:
        validate_secrets(env_vars)
    except ConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    # Load config.yaml
    if config_path is None:
        cfg_path = project_root / "config.yaml"
    else:
        cfg_path = Path(config_path)

    if not cfg_path.exists():
        print(f"ERROR: config.yaml not found at {cfg_path}", file=sys.stderr)
        print("Copy config.example.yaml to config.yaml and fill in your settings.", file=sys.stderr)
        sys.exit(1)

    try:
        cfg = _load_yaml(cfg_path)
        validate_config(cfg)
    except ConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    # Inject secrets into the config dict so downstream code can use
    # cfg["YOUTUBE_API_KEY"], cfg["DEEPSEEK_API_KEY"], etc.
    cfg["YOUTUBE_API_KEY"] = env_vars.get("YOUTUBE_API_KEY", "")
    cfg["DEEPSEEK_API_KEY"] = env_vars.get("DEEPSEEK_API_KEY", "")
    cfg["GROQ_API_KEY"] = env_vars.get("GROQ_API_KEY", "")

    # Log resolved config (with secrets redacted)
    _log_resolved_config(cfg)

    return cfg


def get_config() -> Dict[str, Any]:
    """Get the loaded configuration (convenience function).

    Loads config from the default location. Can be called multiple times;
    re-loads on each call.

    Returns:
        Validated configuration dictionary with injected secrets.
    """
    return load_config()