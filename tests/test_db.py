from cdbot.models import Candle, Position
from cdbot.storage.db import DB


def _pos(**kw):
    d = dict(id=0, symbol="BTCUSDT", side="long", qty=0.01, entry_price=100.0, stop_loss=95.0,
             take_profit=110.0, opened_at=1000, expires_at=9000, debate_id=7)
    d.update(kw)
    return Position(**d)


def _debate(db, ts, status="ok"):
    return db.insert_debate(symbol="BTCUSDT", ts=ts, trigger={"k": 1}, features_text="f",
                            transcript_json=[{"a": 1}], decision_json={"action": "long"}, status=status,
                            error=None, duration_ms=5, usage_usd=0.1, decision_price=100.0, atr_1h=2.0)


def test_roundtrip_position(tmp_path):
    db = DB(tmp_path / "sub" / "t.db")
    db.init()
    db.init()  # idempotent
    p = _pos()
    assert db.upsert_position(p) == p.id and p.id
    assert db.open_positions() == [p]
    p.status, p.closed_at, p.exit_price, p.pnl, p.close_reason = "closed", 2000, 110.0, 0.1, "tp"
    assert db.upsert_position(p) == p.id
    assert db.open_positions() == []
    assert db.closed_positions_between(2000, 2001) == [p]
    assert db.closed_positions_between(1000, 2000) == []  # end exclusive


def test_open_positions_after_reopen_db(tmp_path):
    path = tmp_path / "t.db"
    db = DB(path)
    db.init()
    p = _pos()
    db.upsert_position(p)
    db.close()
    db2 = DB(path)
    db2.init()
    assert db2.open_positions() == [p]


def test_count_debates_between(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    _debate(db, 100)
    _debate(db, 200, status="error")
    _debate(db, 300)
    assert db.count_debates_between(100, 300) == 2


def test_scores_events_risk(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    d1, d2 = _debate(db, 100), _debate(db, 200)
    _debate(db, 300, status="error")
    db.insert_risk_check(d1, True, "ok", {"x": 1}, 100)
    assert [r["id"] for r in db.unscored_debates(10**9)] == [d1, d2]
    db.save_score(d1, True, None, False, "tp", 500)
    assert [r["id"] for r in db.unscored_debates(10**9)] == [d2]
    assert db.last_heartbeat_ms() is None
    db.log_event("heartbeat", None, "a")
    db.log_event("other", "BTCUSDT", "b")
    assert db.last_heartbeat_ms() is not None


def test_1m_cache_dedup(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    cs = [Candle(60_000 * i, 1, 2, 0.5, 1.5, 10, 60_000 * i + 59_999) for i in range(3)]
    db.cache_1m("BTCUSDT", cs)
    db.cache_1m("BTCUSDT", cs[1:])
    assert db.get_1m("BTCUSDT", 0, 180_000) == cs
    assert db.get_1m("BTCUSDT", 60_000, 120_000) == cs[1:2]
    assert db.get_1m("ETHUSDT", 0, 180_000) == []


def test_log_event_explicit_ts(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    db.log_event("heartbeat", None, "a", ts=1234)
    assert db.last_heartbeat_ms() == 1234


def test_upsert_position_with_missing_id_inserts(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    p = _pos(id=42)
    assert db.upsert_position(p) == 42
    assert db.open_positions() == [p]


def test_readonly_reads_but_never_writes_or_creates(tmp_path):
    import sqlite3

    import pytest
    db = DB(tmp_path / "t.db")
    db.init()
    db.log_event("heartbeat", None, None, ts=1234)
    db.close()
    before = (tmp_path / "t.db").read_bytes()
    ro = DB(tmp_path / "t.db", readonly=True)
    assert ro.last_heartbeat_ms() == 1234
    with pytest.raises(sqlite3.OperationalError):
        ro.log_event("heartbeat", None, None, ts=5)
    ro.close()
    assert (tmp_path / "t.db").read_bytes() == before
    with pytest.raises(sqlite3.OperationalError):  # a missing file is an error, never a new empty DB
        DB(tmp_path / "nope" / "x.db", readonly=True)
    assert not (tmp_path / "nope").exists()
