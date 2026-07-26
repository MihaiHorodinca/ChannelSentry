"""Logging configuration for the application.

Sets up stdlib logging to both console and a rotating file,
with structured log format including timestamp, level, module, and message.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Any, Dict


def setup_logging(cfg: Dict[str, Any]) -> None:
    """Configure application-wide logging.

    Sets up two handlers:
    - Console handler (stdout) for docker compose logs.
    - Rotating file handler for persistent logs on disk.

    Log format: timestamp  LEVEL  module  message

    Args:
        cfg: Validated configuration dictionary. Uses cfg['logging']['level']
             and cfg['logging']['file'].
    """
    log_config = cfg.get("logging", {})
    level_name = log_config.get("level", "INFO").upper()
    log_file = log_config.get("file", "logs/app.log")

    # Resolve log file path relative to project root
    root = Path(__file__).resolve().parent
    log_path = root / log_file
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Format
    fmt = logging.Formatter(
        "%(asctime)s  %(levelname)-8s  %(name)-20s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level_name, logging.INFO))

    # Remove any existing handlers to avoid duplicates on reload
    root_logger.handlers.clear()

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(getattr(logging, level_name, logging.INFO))
    console_handler.setFormatter(fmt)
    root_logger.addHandler(console_handler)

    # Rotating file handler (10 MB per file, keep 5 backups)
    file_handler = logging.handlers.RotatingFileHandler(
        str(log_path), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(getattr(logging, level_name, logging.INFO))
    file_handler.setFormatter(fmt)
    root_logger.addHandler(file_handler)

    # Quiet down noisy third-party loggers
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("googleapiclient").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)

    logger = logging.getLogger(__name__)
    logger.info("Logging initialized (level=%s, file=%s)", level_name, log_path)