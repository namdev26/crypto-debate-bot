import json

import pytest

from cdbot.models import Candle
from cdbot.stats.scoring import (H, MIN, brier, calibration, direction_correct, first_touch, score_pending,
                                 wilson)
from cdbot.storage.db import DB


def _c(lo, hi, t=0, close=100.0):
    return Candle(t, close, hi, lo, close, 1.0, t + 59_999)


def test_wilson():
    lo, hi = wilson(7, 10)
    assert (round(lo, 4), round(hi, 4)) == (0.3968, 0.8922)
    assert wilson(0, 0) == (0.0, 0.0)


def test_brier():
    assert brier([0.8, 0.6], [1, 0]) == pytest.approx(0.2)
    assert brier([], []) is None


def test_first_touch_long_tp():
    assert first_touch("long", 95, 110, [_c(99, 105), _c(100, 111)]) == "tp"


def test_first_touch_short_tp():
    assert first_touch("short", 105, 90, [_c(95, 100), _c(89, 100)]) == "tp"
    assert first_touch("short", 105, 90, [_c(95, 106)]) == "sl"


def test_first_touch_same_candle_sl():
    assert first_touch("long", 95, 110, [_c(94, 111)]) == "sl"


def test_first_touch_none():
    assert first_touch("long", 95, 110, [_c(99, 105)]) == "none"


def test_direction():
    assert direction_correct("flat", 100, 101, atr=4)  # |1| < 2
    assert not direction_correct("flat", 100, 102, atr=4)  # boundary excluded
    assert direction_correct("long", 100, 101, 4) and not direction_correct("long", 100, 100, 4)
    assert direction_correct("short", 100, 99, 4) and not direction_correct("short", 100, 100, 4)


def test_calibration():
    got = calibration([0.4, 0.5, 0.55, 1.0, 0.95], [0, 1, 1, 1, 0])
    assert got == [(0, 0.5, 1, 0.4, 0.0), (0.5, 0.6, 2, pytest.approx(0.525), 1.0),
                   (0.9, 1.0, 2, pytest.approx(0.975), 0.5)]


class FakeRest:
    def __init__(self, candles):
        self.candles, self.calls = candles, 0

    async def klines_range(self, symbol, interval, start, end):
        self.calls += 1
        return [c for c in self.candles if start <= c.open_time < end]


def _mk(db, ts, dec, atr=2.0):
    return db.insert_debate("BTCUSDT", ts, {}, "f", [], dec, "ok", None, 1, 0.0, 100.0, atr)


PEND = {"scored": 0, "unscorable": 0, "pending": 1}


async def test_score_pending_waits_for_horizon(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    ts = 1_000_000
    _mk(db, ts, {"action": "long", "horizon_hours": 6, "stop_loss": 95, "take_profit": 110})
    rest = FakeRest([])
    assert await score_pending(db, rest, ts + 4 * H + MIN) == PEND  # 4h passed but horizon is 6h
    assert await score_pending(db, rest, ts + 6 * H) == PEND  # still missing the 60s margin
    assert rest.calls == 0 and db.conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == 0


async def test_score_pending_scores_and_skips_bad(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    ts = 1_000_000
    long_id = _mk(db, ts, {"action": "long", "horizon_hours": 2, "stop_loss": 95, "take_profit": 101.5})
    flat_id = _mk(db, ts, {"action": "flat", "horizon_hours": 2})
    bad = [_mk(db, ts, d) for d in (None, {"confidence": 0.5}, {"action": "long"},
                                    {"action": "long", "horizon_hours": 25}, {"action": "long", "horizon_hours": 2.5},
                                    {"action": "long", "horizon_hours": "4"})]
    # price rises: close = 100 + minutes/60 -> +1h: ~101, +4h: ~104
    n = 4 * 60 + 5
    first = -(-ts // MIN) * MIN
    cs = [Candle(first + i * MIN, 100, 100 + i / 60 + .1, 100 + i / 60 - .1, 100 + i / 60, 1.0, first + i * MIN + 59_999)
          for i in range(n)]
    rest = FakeRest(cs)
    now = ts + 4 * H + MIN
    assert await score_pending(db, rest, now) == {"scored": 2, "unscorable": 6, "pending": 0}
    assert rest.calls == 1  # second debate reuses the cache
    r = {x["debate_id"]: tuple(x) for x in db.conn.execute("SELECT * FROM scores")}
    assert r[long_id] == (long_id, 1, 1, 1, "tp", now)
    # flat: atr 2 -> |d|<1 required; +1h d~0.98 ok, +2h and +4h d>=2 no
    assert r[flat_id][1:4] == (1, 0, 0) and r[flat_id][4] is None
    assert all(r[b] == (b, None, None, None, "unscorable", now) for b in bad)
    assert await score_pending(db, rest, now) == {"scored": 0, "unscorable": 0, "pending": 0} and rest.calls == 1


def _line(ts, upto, **kw):  # flat 100-priced 1m candles from the first aligned minute to < upto
    first = -(-ts // MIN) * MIN
    return [Candle(t, 100, 100, 100, 100, 1.0, t + 59_999) for t in range(first, upto, MIN)]


async def test_boundaries_mid_minute_ts_and_exclusive_horizon_end(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    ts = 1_000_000  # mid-minute: first candle opens at 1_020_000
    did = _mk(db, ts, {"action": "long", "horizon_hours": 1, "stop_loss": 95, "take_profit": 110})
    cs = {c.open_time: c for c in _line(ts, ts + 4 * H)}
    cs[ts + H] = Candle(ts + H, 100, 120, 90, 50.0, 1.0, ts + H + 59_999)  # opens exactly at +1h: must be ignored
    cs[960_000] = Candle(960_000, 100, 120, 90, 100.0, 1.0, 1_019_999)  # opens before ts: must be ignored
    db.cache_1m("BTCUSDT", list(cs.values()))
    rest = FakeRest([])
    now = ts + 4 * H + MIN
    assert await score_pending(db, rest, now) == {"scored": 1, "unscorable": 0, "pending": 0}
    assert rest.calls == 0  # aligned first candle counts as full coverage
    # price at +1h is the close of the last candle opening before ts+1h (100, flat) -> long wrong; no touch
    assert tuple(db.conn.execute("SELECT * FROM scores").fetchone()) == (did, 0, 0, 0, "none", now)


async def test_incomplete_coverage_retries_then_gives_up(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    ts = 1_020_000
    did = _mk(db, ts, {"action": "long", "horizon_hours": 4, "stop_loss": 95, "take_profit": 110})
    rest = FakeRest([c for c in _line(ts, ts + 4 * H) if c.open_time != ts + 100 * MIN])  # one-minute hole
    mature = ts + 4 * H + MIN
    assert await score_pending(db, rest, mature) == PEND and rest.calls == 1
    assert await score_pending(db, rest, mature + 24 * H - 1) == PEND and rest.calls == 2  # still retrying
    assert db.conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == 0
    assert await score_pending(db, rest, mature + 24 * H) == {"scored": 0, "unscorable": 1, "pending": 0}
    assert tuple(db.conn.execute("SELECT * FROM scores").fetchone()) == (
        did, None, None, None, "unscorable", mature + 24 * H)
    assert await score_pending(db, rest, mature + 25 * H) == {"scored": 0, "unscorable": 0, "pending": 0}
    assert rest.calls == 3  # no more REST calls once given up


async def test_one_failing_debate_does_not_stop_the_pass(tmp_path, caplog):
    db = DB(tmp_path / "t.db")
    db.init()
    ts = 1_020_000
    _mk(db, ts, {"action": "long", "horizon_hours": 4, "stop_loss": "abc", "take_profit": 110})  # malformed number
    ok = _mk(db, ts, {"action": "long", "horizon_hours": 4, "stop_loss": 95, "take_profit": 110})
    rest = FakeRest(_line(ts, ts + 4 * H))
    assert await score_pending(db, rest, ts + 4 * H + MIN) == {"scored": 1, "unscorable": 0, "pending": 1}
    assert [r["debate_id"] for r in db.conn.execute("SELECT * FROM scores")] == [ok]
    assert "scoring debate" in caplog.text
