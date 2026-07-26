"""APScheduler integration for periodic channel checking.

Sets up an in-process scheduler that runs the detection and processing
pipeline at the configured interval.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)


def create_scheduler(interval_minutes: int, job_func: Callable[[], None]) -> BackgroundScheduler:
    """Create and configure an APScheduler BackgroundScheduler.

    The scheduler runs the provided job function at the specified
    interval, and starts immediately (no initial delay).

    Args:
        interval_minutes: Interval in minutes between job runs.
        job_func: The function to call on each tick. Must accept no arguments.

    Returns:
        A configured and started BackgroundScheduler instance.
    """
    scheduler = BackgroundScheduler(
        daemon=True,
        job_defaults={
            "coalesce": True,  # Skip missed runs if job took too long
            "max_instances": 1,  # Only one instance of the job at a time
        },
    )

    scheduler.add_job(
        job_func,
        trigger=IntervalTrigger(minutes=interval_minutes),
        id="check_channels",
        name="Check YouTube channels for new videos",
        replace_existing=True,
    )

    logger.info(
        "Scheduler configured: check every %d minute(s)",
        interval_minutes,
    )

    scheduler.start()
    logger.info("Scheduler started")

    return scheduler


def run_scheduler(cfg: Dict[str, Any], job_func: Callable[[], None]) -> BackgroundScheduler:
    """Start the scheduler loop.

    Convenience function that extracts the interval from config
    and creates/starts the scheduler.

    Args:
        cfg: Validated application configuration.
        job_func: The function to call on each tick.

    Returns:
        The running BackgroundScheduler instance.
    """
    interval = cfg.get("check_interval_minutes", 15)
    return create_scheduler(interval, job_func)