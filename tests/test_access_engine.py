import pytest
from unittest.mock import MagicMock, patch
from access_engine import AccessEngine, InMemoryAccessAdapter, PostgresAccessAdapter

@pytest.fixture
def in_memory_engine():
    adapter = InMemoryAccessAdapter()
    engine = AccessEngine(adapter=adapter, owner_ids=[999999])
    return engine, adapter

def test_owner_bypasses_all_restrictions(in_memory_engine):
    engine, _ = in_memory_engine
    owner_id = 999999

    # Owner can execute album, dump, and unlimited single downloads
    allowed, reason = engine.can_execute(owner_id, feature="album")
    assert allowed is True
    assert reason == ""

    allowed, reason = engine.can_execute(owner_id, feature="dump")
    assert allowed is True

    allowed, reason = engine.can_execute(owner_id, feature="single", file_size_bytes=2 * 1024 * 1024 * 1024)
    assert allowed is True

def test_free_user_blocked_from_exclusive_features(in_memory_engine):
    engine, adapter = in_memory_engine
    user_id = 1001
    adapter.set_user(user_id, tier="free", daily_bytes=0)

    # Album requires Gold
    allowed, reason = engine.can_execute(user_id, feature="album")
    assert allowed is False
    assert "Gold" in reason

    # Dump requires Gold
    allowed, reason = engine.can_execute(user_id, feature="dump")
    assert allowed is False
    assert "Gold" in reason

def test_free_user_file_and_daily_limits(in_memory_engine):
    engine, adapter = in_memory_engine
    user_id = 1002
    adapter.set_user(user_id, tier="free", daily_bytes=0)

    # Single file > 500MB blocked
    allowed, reason = engine.can_execute(user_id, feature="single", file_size_bytes=550 * 1024 * 1024)
    assert allowed is False
    assert "500MB" in reason

    # Single file 250MB allowed
    allowed, reason = engine.can_execute(user_id, feature="single", file_size_bytes=250 * 1024 * 1024)
    assert allowed is True

    # Record 1900MB usage
    engine.record_usage(user_id, 1900 * 1024 * 1024)

    # Further 200MB exceeds 2GB (2048MB) daily quota
    allowed, reason = engine.can_execute(user_id, feature="single", file_size_bytes=200 * 1024 * 1024)
    assert allowed is False
    assert "2GB" in reason

def test_gold_user_allowed_features_and_unlimited_quota(in_memory_engine):
    engine, adapter = in_memory_engine
    user_id = 2001
    adapter.set_user(user_id, tier="gold", daily_bytes=0)

    allowed, _ = engine.can_execute(user_id, feature="album")
    assert allowed is True

    allowed, _ = engine.can_execute(user_id, feature="dump")
    assert allowed is True

    allowed, _ = engine.can_execute(user_id, feature="single", file_size_bytes=1024 * 1024 * 1024)
    assert allowed is True

def test_get_user_plan_resets_stale_daily_bytes_and_usage_updates_date():
    import database
    mock_cur = MagicMock()
    mock_cur.fetchone.return_value = {"tier": "free", "daily_bytes": 0, "premium_expiry": None}
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_conn.cursor.return_value.__exit__.return_value = False
    mock_ctx = MagicMock()
    mock_ctx.__enter__.return_value = mock_conn
    mock_ctx.__exit__.return_value = False

    with patch("database.get_conn", return_value=mock_ctx):
        plan = database.get_user_plan(4242)

    assert plan["daily_bytes"] == 0
    executed_sql = "\n".join(call.args[0] for call in mock_cur.execute.call_args_list)
    assert "last_used_date < CURRENT_DATE" in executed_sql
    assert "SET daily_bytes = 0" in executed_sql

    mock_cur.execute.reset_mock()
    adapter = PostgresAccessAdapter(database)
    with patch("database.get_conn", return_value=mock_ctx):
        adapter.add_user_bytes(4242, 1024)

    update_sql = mock_cur.execute.call_args_list[-1].args[0]
    assert "last_used_date = CURRENT_DATE" in update_sql
