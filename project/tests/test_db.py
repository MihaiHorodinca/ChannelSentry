"""Tests for db.py: validate SQLite schema creation and CRUD operations."""

from __future__ import annotations

import sqlite3
from typing import Any, Dict

import pytest

from db import (
    init_db,
    get_channel,
    upsert_channel,
    insert_video,
    update_video,
    list_known_video_ids,
    set_db_path,
    get_connection,
)


@pytest.fixture(autouse=True)
def _isolate_db(tmp_path):
    """Use a temp database for each test and create fresh schema."""
    db_file = str(tmp_path / "test.db")
    set_db_path(db_file)
    init_db()


def test_init_db_creates_tables(tmp_path):
    """Should create channels and videos tables."""
    conn = get_connection()
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    tables = [row[0] for row in cursor.fetchall()]
    conn.close()
    assert "channels" in tables
    assert "videos" in tables


def test_upsert_channel_insert():
    """Should insert a new channel."""
    upsert_channel({
        "channel_id": "UC_TEST",
        "name": "Test Channel",
        "uploads_playlist_id": "UU_TEST",
    })

    channel = get_channel("UC_TEST")
    assert channel is not None
    assert channel["channel_id"] == "UC_TEST"
    assert channel["name"] == "Test Channel"
    assert channel["uploads_playlist_id"] == "UU_TEST"


def test_upsert_channel_update():
    """Should update an existing channel's fields."""
    # Insert first
    upsert_channel({
        "channel_id": "UC_UPDATE",
        "name": "Old Name",
        "uploads_playlist_id": "UU_OLD",
    })

    # Update
    upsert_channel({
        "channel_id": "UC_UPDATE",
        "name": "New Name",
        "uploads_playlist_id": "UU_NEW",
    })

    channel = get_channel("UC_UPDATE")
    assert channel["name"] == "New Name"
    assert channel["uploads_playlist_id"] == "UU_NEW"


def test_get_channel_nonexistent():
    """Should return None for a non-existent channel."""
    channel = get_channel("UC_NOPE")
    assert channel is None


def test_insert_video_and_list_known_ids():
    """Should insert a video and list its ID."""
    # Insert a channel first (FK constraint)
    upsert_channel({
        "channel_id": "UC_VIDS",
        "name": "Video Channel",
        "uploads_playlist_id": "UU_VIDS",
    })

    insert_video({
        "video_id": "vid_001",
        "channel_id": "UC_VIDS",
        "title": "Test Video",
        "published_at": "2024-01-01T00:00:00Z",
        "transcript_source": "caption",
        "summary_text": "A summary",
        "status": "summarized",
    })

    known = list_known_video_ids("UC_VIDS")
    assert "vid_001" in known


def test_list_known_video_ids_empty_for_new_channel():
    """Should return empty list for a channel with no videos."""
    upsert_channel({
        "channel_id": "UC_EMPTY",
        "name": "Empty Channel",
        "uploads_playlist_id": "UU_EMPTY",
    })

    known = list_known_video_ids("UC_EMPTY")
    assert known == []


def test_insert_video_duplicate_id_updates():
    """Inserting a video with an existing ID should update it (upsert)."""
    upsert_channel({
        "channel_id": "UC_DUP",
        "name": "Dup Channel",
        "uploads_playlist_id": "UU_DUP",
    })

    # Insert first
    insert_video({
        "video_id": "vid_dup",
        "channel_id": "UC_DUP",
        "title": "Original",
        "published_at": "2024-01-01T00:00:00Z",
        "status": "pending",
    })

    # Insert again with same ID (should update)
    insert_video({
        "video_id": "vid_dup",
        "channel_id": "UC_DUP",
        "title": "Updated Title",
        "published_at": "2024-01-01T00:00:00Z",
        "status": "summarized",
    })

    conn = get_connection()
    row = conn.execute(
        "SELECT title, status FROM videos WHERE video_id = ?", ("vid_dup",)
    ).fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "Updated Title"
    assert row[1] == "summarized"


def test_update_video():
    """update_video should update specific fields on an existing video."""
    upsert_channel({
        "channel_id": "UC_UPD",
        "name": "Update Test",
        "uploads_playlist_id": "UU_UPD",
    })

    insert_video({
        "video_id": "vid_upd",
        "channel_id": "UC_UPD",
        "title": "Original",
        "published_at": "2024-01-01T00:00:00Z",
        "status": "summarized",
    })

    update_video("vid_upd", {"status": "notified"})

    conn = get_connection()
    row = conn.execute(
        "SELECT status FROM videos WHERE video_id = ?", ("vid_upd",)
    ).fetchone()
    conn.close()
    assert row[0] == "notified"


def test_insert_video_skipped_live():
    """Should handle skipped_live status correctly."""
    upsert_channel({
        "channel_id": "UC_LIVE",
        "name": "Live Channel",
        "uploads_playlist_id": "UU_LIVE",
    })

    insert_video({
        "video_id": "vid_live",
        "channel_id": "UC_LIVE",
        "title": "Live Stream",
        "published_at": "2024-01-01T00:00:00Z",
        "status": "skipped_live",
    })

    known = list_known_video_ids("UC_LIVE")
    assert "vid_live" in known