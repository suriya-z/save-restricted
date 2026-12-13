import pytest
import os
from unittest.mock import MagicMock, AsyncMock, patch
import helpers
import memory_injector
import hacks
import socket

def test_helpers_is_owner_executes_cleanly():
    with patch("config.OWNER_IDS", [12345]):
        assert helpers.is_owner(12345) is True
        assert helpers.is_owner(99999) is False

def test_hacks_does_not_monkeypatch_socket_constructor():
    # Verify standard socket constructor is untouched
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        assert not isinstance(s, getattr(hacks, "FastSocket", type(None)))
    finally:
        s.close()

@pytest.mark.asyncio
async def test_hydra_downloader_rejects_corrupted_shards():
    mock_client = MagicMock()
    downloader = memory_injector.HydraDownloader(apps=[mock_client])
    
    # Mock message with 10MB file
    mock_msg = MagicMock()
    mock_media = MagicMock()
    mock_media.file_size = 10 * 1024 * 1024
    mock_media.file_id = "test_file_id"
    mock_media.file_name = "../traversal_test.mp4"
    mock_msg.photo = None
    mock_msg.video = mock_media
    mock_msg.document = None
    mock_msg.audio = None
    mock_msg.voice = None
    
    # Force get_shard to return empty bytes (simulating failed retries)
    downloader.get_shard = AsyncMock(return_value=(0, b""))
    
    with patch("memory_injector.FileId.decode") as mock_decode:
        mock_file_obj = MagicMock()
        mock_file_obj.file_type = MagicMock()
        mock_decode.return_value = mock_file_obj
        
        with pytest.raises(IOError, match="Hydra download incomplete"):
            await downloader.download(mock_msg)
    
    # Verify traversal was sanitized and no file was left in root
    assert not os.path.exists("traversal_test.mp4")

def test_init_db_skips_ddl_when_schema_ready():
    import database
    mock_cur = MagicMock()
    mock_cur.fetchall.side_effect = [
        [{"table_name": t} for t in ("users", "stats", "premium_keys", "link_cache", "donated_sessions")],
        [{"column_name": c} for c in ("session_string", "silent", "tier", "daily_bytes", "last_used_date", "premium_expiry")],
    ]
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_conn.cursor.return_value.__exit__.return_value = False
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value = mock_conn
    mock_ctx.__exit__.return_value = False

    with patch("database.get_conn", return_value=mock_ctx):
        database.init_db()

    executed_sql = "\n".join(call.args[0] for call in mock_cur.execute.call_args_list)
    assert "ALTER TABLE" not in executed_sql
    assert "CREATE TABLE" not in executed_sql
    assert "INSERT INTO stats" in executed_sql

def test_get_conn_discards_dead_pooled_connection():
    import database
    import psycopg2
    dead_conn = MagicMock()
    dead_conn.closed = 0
    dead_conn.rollback.side_effect = psycopg2.OperationalError("server closed the connection")

    live_conn = MagicMock()
    live_conn.closed = 0
    live_cur = MagicMock()
    live_conn.cursor.return_value.__enter__.return_value = live_cur
    live_conn.cursor.return_value.__exit__.return_value = False

    mock_pool = MagicMock()
    mock_pool.getconn.side_effect = [dead_conn, live_conn]

    with patch("database.SUPABASE_DB_URL", "postgresql://test"), patch("database.get_pool", return_value=mock_pool):
        with database.get_conn() as conn:
            assert conn is live_conn

    mock_pool.putconn.assert_any_call(dead_conn, close=True)
    mock_pool.putconn.assert_any_call(live_conn, close=False)
