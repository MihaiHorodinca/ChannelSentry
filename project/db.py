"""SQLite database schema, connection management, and CRUD functions.

Provides both low-level functions (requiring a sqlite3.Connection) and
high-level convenience wrappers that manage connections internally.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DB_PATH: Optional[Path] = None


def set_db_path(path: Path) -> None:
    """Override the default database path (useful for testing).

    Args:
        path: The path to use for the SQLite database.
    """
    global DB_PATH
    DB_PATH = path


def get_db_path() -> Path:
    """Get the path to the SQLite database file.

    Resolves relative to the project root, ensuring the parent
    directory exists.

    Returns:
        Absolute path to the SQLite database file.
    """
    global DB_PATH
    if DB_PATH is not None:
        return DB_PATH
    root = Path(__file__).resolve().parent
    db_path = root / "data" / "app.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Create and return a connection to the SQLite database.

    Args:
        db_path: Optional path to the database file.
                 Defaults to data/app.db in the project root.

    Returns:
        A sqlite3.Connection object with row_factory set to sqlite3.Row.
    """
    if db_path is None:
        db_path = get_db_path()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: Optional[sqlite3.Connection] = None) -> None:
    """Create database tables if they do not already exist.

    Args:
        conn: Optional existing connection. If None, creates a new one.
    """
    should_close = conn is None
    if conn is None:
        conn = get_connection()

    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS channels (
                channel_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                uploads_playlist_id TEXT NOT NULL,
                ntfy_topic TEXT,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS videos (
                video_id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL REFERENCES channels(channel_id),
                title TEXT,
                published_at TIMESTAMP,
                detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                processed_at TIMESTAMP,
                transcript_source TEXT,
                summary_text TEXT,
                status TEXT NOT NULL,
                error_message TEXT
            )
        """)
        # Create indexes for common queries
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_videos_channel_id
            ON videos(channel_id)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_videos_status
            ON videos(status)
        """)
        # Migrate: add ntfy_topic column if missing from existing databases
        _migrate_add_ntfy_topic(conn)

        conn.commit()
        logger.info("Database initialized")
    finally:
        if should_close:
            conn.close()


# ---------------------------------------------------------------------------
# Low-level channel CRUD (requires explicit connection)
# ---------------------------------------------------------------------------

def _migrate_add_ntfy_topic(conn: sqlite3.Connection) -> None:
    """Add ntfy_topic column to channels if it doesn't exist (schema migration)."""
    cursor = conn.execute("PRAGMA table_info(channels)")
    columns = [row["name"] for row in cursor.fetchall()]
    if "ntfy_topic" not in columns:
        conn.execute("ALTER TABLE channels ADD COLUMN ntfy_topic TEXT")
        logger.info("Migration: added ntfy_topic column to channels table")


def insert_channel_row(conn: sqlite3.Connection, channel_id: str, name: str, uploads_playlist_id: str, ntfy_topic: str | None = None) -> None:
    """Insert a new channel into the channels table.

    Args:
        conn: Database connection.
        channel_id: YouTube channel ID.
        name: Display name of the channel.
        uploads_playlist_id: Cached uploads playlist ID.
        ntfy_topic: Optional per-channel ntfy topic override.
    """
    conn.execute(
        "INSERT OR REPLACE INTO channels (channel_id, name, uploads_playlist_id, ntfy_topic) VALUES (?, ?, ?, ?)",
        (channel_id, name, uploads_playlist_id, ntfy_topic),
    )
    conn.commit()


def get_channel_row(conn: sqlite3.Connection, channel_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a channel by its ID.

    Args:
        conn: Database connection.
        channel_id: YouTube channel ID.

    Returns:
        Dictionary with channel data, or None if not found.
    """
    row = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
    return dict(row) if row else None


def get_all_channels(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Retrieve all channels from the database.

    Args:
        conn: Database connection.

    Returns:
        List of channel dictionaries.
    """
    rows = conn.execute("SELECT * FROM channels ORDER BY added_at").fetchall()
    return [dict(row) for row in rows]


def channel_exists(conn: sqlite3.Connection, channel_id: str) -> bool:
    """Check whether a channel exists in the database.

    Args:
        conn: Database connection.
        channel_id: YouTube channel ID.

    Returns:
        True if the channel exists, False otherwise.
    """
    row = conn.execute("SELECT 1 FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# Low-level video CRUD (requires explicit connection)
# ---------------------------------------------------------------------------

def insert_video_row(
    conn: sqlite3.Connection,
    video_id: str,
    channel_id: str,
    title: str,
    published_at: str,
    status: str = "pending",
) -> None:
    """Insert a new video record into the videos table.

    Args:
        conn: Database connection.
        video_id: YouTube video ID.
        channel_id: YouTube channel ID.
        title: Video title.
        published_at: ISO-formatted publication timestamp.
        status: Initial status (default 'pending').
    """
    conn.execute(
        """
        INSERT OR IGNORE INTO videos (video_id, channel_id, title, published_at, status)
        VALUES (?, ?, ?, ?, ?)
        """,
        (video_id, channel_id, title, published_at, status),
    )
    conn.commit()


def video_exists(conn: sqlite3.Connection, video_id: str) -> bool:
    """Check whether a video exists in the database.

    Args:
        conn: Database connection.
        video_id: YouTube video ID.

    Returns:
        True if the video exists, False otherwise.
    """
    row = conn.execute("SELECT 1 FROM videos WHERE video_id = ?", (video_id,)).fetchone()
    return row is not None


def get_video_row(conn: sqlite3.Connection, video_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a video by its ID.

    Args:
        conn: Database connection.
        video_id: YouTube video ID.

    Returns:
        Dictionary with video data, or None if not found.
    """
    row = conn.execute("SELECT * FROM videos WHERE video_id = ?", (video_id,)).fetchone()
    return dict(row) if row else None


def get_videos_by_channel(conn: sqlite3.Connection, channel_id: str) -> List[Dict[str, Any]]:
    """Retrieve all videos for a given channel.

    Args:
        conn: Database connection.
        channel_id: YouTube channel ID.

    Returns:
        List of video dictionaries, ordered by published_at descending.
    """
    rows = conn.execute(
        "SELECT * FROM videos WHERE channel_id = ? ORDER BY published_at DESC",
        (channel_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def list_known_video_ids_row(conn: sqlite3.Connection, channel_id: str) -> List[str]:
    """Get a list of known video IDs for a channel.

    Args:
        conn: Database connection.
        channel_id: YouTube channel ID.

    Returns:
        List of video_id strings.
    """
    rows = conn.execute(
        "SELECT video_id FROM videos WHERE channel_id = ?",
        (channel_id,),
    ).fetchall()
    return [row["video_id"] for row in rows]


def update_video_status_row(
    conn: sqlite3.Connection,
    video_id: str,
    status: str,
    error_message: Optional[str] = None,
) -> None:
    """Update the status (and optionally error message) of a video.

    Args:
        conn: Database connection.
        video_id: YouTube video ID.
        status: New status value ('summarized', 'notified', 'failed', 'skipped_live').
        error_message: Optional error description (only relevant for 'failed').
    """
    if error_message:
        conn.execute(
            "UPDATE videos SET status = ?, error_message = ? WHERE video_id = ?",
            (status, error_message, video_id),
        )
    else:
        conn.execute(
            "UPDATE videos SET status = ? WHERE video_id = ?",
            (status, video_id),
        )
    conn.commit()


def mark_video_processed_row(
    conn: sqlite3.Connection,
    video_id: str,
    transcript_source: str,
    summary_text: str,
    status: str = "summarized",
) -> None:
    """Mark a video as processed with transcript source and summary.

    Args:
        conn: Database connection.
        video_id: YouTube video ID.
        transcript_source: 'caption' or 'whisper'.
        summary_text: The generated summary text.
        status: Status to set (default 'summarized').
    """
    conn.execute(
        """
        UPDATE videos
        SET processed_at = ?, transcript_source = ?, summary_text = ?, status = ?
        WHERE video_id = ?
        """,
        (datetime.utcnow().isoformat(), transcript_source, summary_text, status, video_id),
    )
    conn.commit()


def get_unnotified_videos_row(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Retrieve all videos that have been summarized but not yet notified.

    Args:
        conn: Database connection.

    Returns:
        List of video dictionaries with status 'summarized'.
    """
    rows = conn.execute(
        "SELECT * FROM videos WHERE status = 'summarized' AND summary_text IS NOT NULL"
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# High-level convenience wrappers (used by main.py — manage connections
# internally so callers don't need to pass a connection around)
# ---------------------------------------------------------------------------

def get_channel(channel_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a channel by ID (convenience wrapper).

    Args:
        channel_id: YouTube channel ID.

    Returns:
        Channel dict or None.
    """
    conn = get_connection()
    try:
        return get_channel_row(conn, channel_id)
    finally:
        conn.close()


def upsert_channel(data: Dict[str, Any]) -> None:
    """Insert or replace a channel (convenience wrapper).

    Args:
        data: Dict with 'channel_id', 'name', 'uploads_playlist_id',
              and optionally 'ntfy_topic'.
    """
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO channels (channel_id, name, uploads_playlist_id, ntfy_topic) VALUES (?, ?, ?, ?)",
            (data["channel_id"], data["name"], data["uploads_playlist_id"], data.get("ntfy_topic")),
        )
        conn.commit()
    finally:
        conn.close()


def insert_video(data: Dict[str, Any]) -> None:
    """Insert a video record (convenience wrapper).

    Args:
        data: Dict with keys matching the videos table columns.
              Required: video_id, channel_id, status.
              Optional: title, published_at, transcript_source,
                        summary_text, error_message.
    """
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO videos
                (video_id, channel_id, title, published_at, transcript_source,
                 summary_text, status, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data.get("video_id", ""),
                data.get("channel_id", ""),
                data.get("title", ""),
                data.get("published_at", ""),
                data.get("transcript_source"),
                data.get("summary_text"),
                data.get("status", "pending"),
                data.get("error_message"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_video(video_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a video by ID (convenience wrapper).

    Args:
        video_id: YouTube video ID.

    Returns:
        Video dict or None.
    """
    conn = get_connection()
    try:
        return get_video_row(conn, video_id)
    finally:
        conn.close()


def list_all_videos() -> List[Dict[str, Any]]:
    """Retrieve all videos from the database (convenience wrapper).

    Returns:
        List of video dictionaries, ordered by detected_at descending.
    """
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT v.*, c.name AS channel_name
            FROM videos v
            LEFT JOIN channels c ON v.channel_id = c.channel_id
            ORDER BY v.detected_at DESC
        """).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def delete_video(video_id: str) -> bool:
    """Delete a video from the database by ID (convenience wrapper).

    Args:
        video_id: YouTube video ID.

    Returns:
        True if a row was deleted, False if the video was not found.
    """
    conn = get_connection()
    try:
        cursor = conn.execute("DELETE FROM videos WHERE video_id = ?", (video_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def update_video(video_id: str, data: Dict[str, Any]) -> None:
    """Update fields on a video record (convenience wrapper).

    Args:
        video_id: YouTube video ID.
        data: Dict of column → value to update.
    """
    if not data:
        return
    conn = get_connection()
    try:
        set_clauses = ", ".join(f"{key} = ?" for key in data)
        values = list(data.values()) + [video_id]
        conn.execute(f"UPDATE videos SET {set_clauses} WHERE video_id = ?", values)
        conn.commit()
    finally:
        conn.close()


def list_known_video_ids(channel_id: str) -> List[str]:
    """Get all known video IDs for a channel (convenience wrapper).

    Args:
        channel_id: YouTube channel ID.

    Returns:
        List of video_id strings.
    """
    conn = get_connection()
    try:
        return list_known_video_ids_row(conn, channel_id)
    finally:
        conn.close()