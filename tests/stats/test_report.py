import json
import re

import pytest

from cdbot.models import Candle, Position
from cdbot.stats.report import WARNING, aggregate, baselines, print_summary, render_html
from cdbot.stats.scoring import H
from cdbot.storage.db import DB

TZ = "Asia/Ho_Chi_Minh"
DAY = 24 * H
T0 = 1_700_000_000_000 - 1_700_000_000_000 % DAY  # a UTC midnight


def _debate(db, ts, symbol="BTCUSDT", trigger="4h", dec=None, status="ok", price=100.0, usage=0.0, dur=1000):
    return db.insert_debate(symbol, ts, trigger, "f", [], dec, status, None, dur, usage, price, 2.0)


def _trade(db, ts, pnl, side="long", symbol="BTCUSDT", trigger="4h", fees=0.0, funding=0.0, wc=0.4, entry=100.0,
           dprice=100.0):
    d = _debate(db, ts, symbol, trigger, price=dprice)
    db.insert_risk_check(d, True, "ok", {"worst_case": wc}, ts)
    db.upsert_position(Position(0, symbol, side, 1.0, entry, 95, 110, ts, ts + H, fees, funding, "closed", 100.0,
                                ts + H, "tp", pnl, d))


def _db(tmp_path):
    db = DB(tmp_path / "t.db")
    db.init()
    return db


def _five(db):
    for i, p in enumerate([0.46, -0.38, 0.46, -0.38, 0.46]):
        _trade(db, T0 + i * H, p, fees=0.1, funding=0.02)


def test_aggregate_known_db(tmp_path):
    db = _db(tmp_path)
    _five(db)
    t = aggregate(db, T0, T0 + DAY, TZ).trading
    assert t["n"] == 5 and t["win_rate"] == 0.6
    assert t["net_pnl"] == pytest.approx(0.62)
    assert t["profit_factor"] == pytest.approx(1.38 / 0.76)
    assert t["expectancy_usd"] == pytest.approx(0.124)
    assert t["expectancy_r"] == pytest.approx(0.124 / 0.4)  # worst_case 0.4 for every trade
    assert t["max_drawdown"] == pytest.approx(0.38)  # +.46 -.38 +.46 -.38 +.46: peak .46 -> .08
    assert t["win_ci"][0] < 0.6 < t["win_ci"][1]
    assert t["by_symbol"]["BTCUSDT"]["n"] == 5 and t["by_trigger"]["4h"]["n"] == 5


def test_fees_reported_separately(tmp_path):
    db = _db(tmp_path)
    _five(db)
    t = aggregate(db, T0, T0 + DAY, TZ).trading
    assert t["fees"] == pytest.approx(0.5) and t["funding"] == pytest.approx(0.1)
    assert t["gross_pnl"] == pytest.approx(0.62 + 0.5 - 0.1)  # pnl is already net of fees and funding


def test_slippage_sign_and_groups(tmp_path):
    db = _db(tmp_path)
    _trade(db, T0, 1.0, side="long", entry=100.1)  # filled higher than decision: bad (+10 bps)
    _trade(db, T0 + H, 1.0, side="short", entry=100.1, trigger="1h:rsi=75", symbol="ETHUSDT")  # short fills higher: good
    t = aggregate(db, T0, T0 + DAY, TZ).trading
    assert t["by_side"]["long"]["avg_slippage_bps"] == pytest.approx(10)
    assert t["by_side"]["short"]["avg_slippage_bps"] == pytest.approx(-10)
    assert set(t["by_trigger"]) == {"4h", "1h"} and set(t["by_symbol"]) == {"BTCUSDT", "ETHUSDT"}


def test_rejections_floor_days_ops(tmp_path):
    db = _db(tmp_path)
    d1 = _debate(db, T0 + 1, dur=1000, usage=0.5)
    d2 = _debate(db, T0 + 2, "ETHUSDT", status="failed", dur=3000, usage=0.25)
    for ts, reason, d in [(T0 + 10, "no_budget", d1), (T0 + 20, "no_budget", d1), (T0 + 30, "size_below_min", d2),
                          (T0 + DAY + 5, "no_budget", d1)]:  # last one is outside the window
        db.insert_risk_check(d, False, reason, None, ts)
    db.log_event("reconnect", "BTCUSDT", {"gap_start_ms": 1000, "gap_end_ms": 61_000}, T0 + 5)
    db.log_event("reconnect", "BTCUSDT", "garbage", T0 + 6)
    r = aggregate(db, T0, T0 + DAY, TZ)
    assert r.rejections["by_reason"] == {"no_budget": 2, "size_below_min": 1}
    assert r.rejections["by_symbol"]["ETHUSDT"] == {"size_below_min": 1}
    assert r.trading["floor_days"] == 1
    assert r.ops == {"debates_ok": 1, "debates_failed": 1, "avg_duration_ms": 2000, "usage_usd": 0.75,
                     "downtime_ms": 60_000}


def test_prediction_excludes_unscorable_and_calibrates(tmp_path):
    db = _db(tmp_path)
    mk = lambda conf: {"action": "long", "confidence": conf, "horizon_hours": 4}
    a = _debate(db, T0 + 1, dec=mk(0.7))
    b = _debate(db, T0 + 2, dec=mk(0.7))
    c = _debate(db, T0 + 3, dec=mk(0.7))
    db.save_score(a, 1, 1, 1, "tp", 0)
    db.save_score(b, 0, 0, 0, "sl", 0)
    db.save_score(c, None, None, None, "unscorable", 0)
    p = aggregate(db, T0, T0 + DAY, TZ).prediction
    assert (p["scored"], p["unscorable"]) == (2, 1)
    assert p["accuracy"]["1h"]["n"] == 2 and p["accuracy"]["1h"]["k"] == 1
    assert p["first_touch"] == {"tp": 1, "sl": 1, "none": 0}
    assert p["brier"] == pytest.approx((0.09 + 0.49) / 2) and p["n_calibrated"] == 2
    assert p["calibration"] == [(0.7, 0.8, 2, pytest.approx(0.7), 0.5)]


def test_html_written_and_selfcontained(tmp_path):
    db = _db(tmp_path)
    _five(db)
    r = aggregate(db, T0, T0 + DAY, TZ)  # baselines missing: must still render
    out = tmp_path / "r.html"
    render_html(r, out)
    s = out.read_bytes().decode("utf-8")
    assert WARNING in s and s.index(WARNING) < s.index("<table")
    for tag in re.findall(r"<(?:script|link)\b[^>]*>", s):
        assert "http://" not in tag and "https://" not in tag
    assert "<script" not in s and "<link" not in s


def test_print_summary_without_baselines(tmp_path, capsys):
    db = _db(tmp_path)
    r = aggregate(db, T0, T0 + DAY, TZ)  # empty db: no division by zero anywhere
    print_summary(r)
    assert WARNING in capsys.readouterr().out


class FakeRest:
    def __init__(self, c1h, c1m):
        self.c = {"1h": c1h, "1m": c1m}

    async def klines_range(self, symbol, interval, start, end):  # Binance endTime is inclusive on open time
        return [c for c in self.c[interval] if start <= c.open_time <= end]


async def test_baselines(tmp_path):
    db = _db(tmp_path)
    start, end = T0 + 4 * DAY, T0 + 5 * DAY
    c1h = [Candle(t, 100, 101, 99, 100.0 + (t - start) / H * 0.1, 1, t + 3_599_999)
           for t in range(start - 100 * H, end + H, H)]  # includes a candle opening exactly at `end`: must be ignored
    # 1m data stops 12h after `end`; price spikes to 110 (>= any TP) during hours 2 and 30 only
    spikes = {(start + 2 * H) // H, (start + 30 * H) // H}
    c1m = [Candle(t, 100, 110 if t // H in spikes else 100, 100, 100, 1, t + 59_999)
           for t in range(start, end + 12 * H, 60_000)]
    b = (await baselines(FakeRest(c1h, c1m), db, ["BTCUSDT"], start, end))["BTCUSDT"]
    assert b["buy_hold"] == pytest.approx((100.0 + 23 * 0.1) / 100.0 - 1)  # open of first candle -> close of last < end
    a = b["always_long"]
    # 6 boundaries (+0h..+20h; `end` itself excluded). +16h/+20h lack the full 24h of 1m data: incomplete even
    # though their partial window already shows the hour-30 spike (tp), so an early hit is not cherry-picked.
    assert (a["tp"], a["sl"], a["none"], a["incomplete"], a["skipped"]) == (3, 0, 1, 2, 0) and a["n"] == 4
    assert a["tp_rate"] == 0.75
    r = aggregate(db, start, end, TZ)
    r.baselines = {"BTCUSDT": b}
    print_summary(r)


def test_direction_split_pending_open_positions(tmp_path):
    db = _db(tmp_path)
    mk = lambda act: {"action": act, "confidence": 0.6, "horizon_hours": 4}
    for act, h1 in [("long", 1), ("long", 0), ("short", 1), ("flat", 0)]:
        db.save_score(_debate(db, T0 + 1, dec=mk(act)), h1, h1, h1, None if act == "flat" else "tp", 0)
    _debate(db, T0 + 2, dec=mk("long"))  # ok but not scored yet
    _debate(db, T0 + 3, dec=None, status="failed")  # failed debates are not "pending"
    db.upsert_position(Position(0, "BTCUSDT", "long", 1, 100, 95, 110, T0 + 5, T0 + DAY, status="open"))
    db.upsert_position(Position(0, "BTCUSDT", "long", 1, 100, 95, 110, T0 + 5, T0 + DAY, status="closed",
                                closed_at=T0 + DAY + 1, pnl=1.0))  # closed after the window: still open at its end
    db.upsert_position(Position(0, "BTCUSDT", "long", 1, 100, 95, 110, T0 + DAY + 9, T0 + 2 * DAY))  # opened later
    r = aggregate(db, T0, T0 + DAY, TZ)
    p = r.prediction
    assert p["pending"] == 1
    assert p["accuracy"]["1h"]["n"] == 4 and p["accuracy"]["1h"]["k"] == 2
    by = p["accuracy_by_action"]
    assert (by["long"]["1h"]["n"], by["long"]["1h"]["k"]) == (2, 1)
    assert (by["short"]["1h"]["n"], by["short"]["1h"]["k"]) == (1, 1)
    assert (by["flat"]["1h"]["n"], by["flat"]["1h"]["k"]) == (1, 0)
    assert r.trading["open_at_end"] == 2


def test_flat_is_not_a_rejection_and_null_reason_safe(tmp_path):
    db = _db(tmp_path)
    d = _debate(db, T0 + 1)
    for reason in ("flat", "size_below_min", None):
        db.insert_risk_check(d, False, reason, None, T0 + 2)
    rj = aggregate(db, T0, T0 + DAY, TZ).rejections
    assert rj["total"] == 2 and rj["by_reason"] == {"?": 1, "size_below_min": 1}
    assert rj["by_symbol"]["BTCUSDT"] == {"?": 1, "size_below_min": 1}
