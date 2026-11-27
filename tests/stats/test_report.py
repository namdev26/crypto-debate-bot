import json
import re

import pytest

from cdbot.config import RiskCfg
from cdbot.models import Candle, Position
from cdbot.stats.report import WARNING, aggregate, baselines, print_summary, render_html
from cdbot.stats.scoring import H
from cdbot.storage.db import DB

TZ = "Asia/Ho_Chi_Minh"
RISK = RiskCfg(loss_floor=-1.0, lock_threshold=1.0, lock_ratio=0.10, lock_step=1.0, safety_factor=0.85,
               risk_per_trade=0.40, sl_atr_min=0.3, sl_atr_max=3.0, min_rr=1.2, max_positions=2, max_leverage=3,
               min_confidence=0.60, min_edge_r=0.15)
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
    t = aggregate(db, T0, T0 + DAY, TZ, RISK).trading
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
    t = aggregate(db, T0, T0 + DAY, TZ, RISK).trading
    assert t["fees"] == pytest.approx(0.5) and t["funding"] == pytest.approx(0.1)
    assert t["gross_pnl"] == pytest.approx(0.62 + 0.5 - 0.1)  # pnl is already net of fees and funding


def test_slippage_sign_and_groups(tmp_path):
    db = _db(tmp_path)
    _trade(db, T0, 1.0, side="long", entry=100.1)  # filled higher than decision: bad (+10 bps)
    _trade(db, T0 + H, 1.0, side="short", entry=100.1, trigger="1h:rsi=75", symbol="ETHUSDT")  # short fills higher: good
    t = aggregate(db, T0, T0 + DAY, TZ, RISK).trading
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
    db.log_event("reconnect", "BTCUSDT", {"gap_start_ms": T0 + 1000, "gap_end_ms": T0 + 61_000}, T0 + 5)
    db.log_event("reconnect", "BTCUSDT", "garbage", T0 + 6)
    r = aggregate(db, T0, T0 + DAY, TZ, RISK)
    assert r.rejections["by_reason"] == {"no_budget": 2, "size_below_min": 1}
    assert r.rejections["by_symbol"]["ETHUSDT"] == {"size_below_min": 1}
    assert r.trading["floor_days"] == 1
    assert r.ops == {"debates_ok": 1, "debates_failed": 1, "avg_duration_ms": 2000, "usage_usd": 0.75,
                     "downtime_ms": 60_000, "downtime_count": 1}


def test_prediction_excludes_unscorable_and_calibrates(tmp_path):
    db = _db(tmp_path)
    mk = lambda conf: {"action": "long", "confidence": conf, "horizon_hours": 4}
    a = _debate(db, T0 + 1, dec=mk(0.7))
    b = _debate(db, T0 + 2, dec=mk(0.7))
    c = _debate(db, T0 + 3, dec=mk(0.7))
    db.save_score(a, 1, 1, 1, "tp", 0)
    db.save_score(b, 0, 0, 0, "sl", 0)
    db.save_score(c, None, None, None, "unscorable", 0)
    p = aggregate(db, T0, T0 + DAY, TZ, RISK).prediction
    assert (p["scored"], p["unscorable"]) == (2, 1)
    assert p["accuracy"]["1h"]["n"] == 2 and p["accuracy"]["1h"]["k"] == 1
    assert p["first_touch"] == {"tp": 1, "sl": 1, "none": 0}
    assert p["brier"] == pytest.approx((0.09 + 0.49) / 2) and p["n_calibrated"] == 2
    assert p["calibration"] == [(0.7, 0.8, 2, pytest.approx(0.7), 0.5)]


def test_html_written_and_selfcontained(tmp_path):
    db = _db(tmp_path)
    _five(db)
    r = aggregate(db, T0, T0 + DAY, TZ, RISK)  # baselines missing: must still render
    out = tmp_path / "r.html"
    render_html(r, out)
    s = out.read_bytes().decode("utf-8")
    assert WARNING in s and s.index(WARNING) < s.index("<table")
    for tag in re.findall(r"<(?:script|link)\b[^>]*>", s):
        assert "http://" not in tag and "https://" not in tag
    assert "<script" not in s and "<link" not in s


def test_print_summary_without_baselines(tmp_path, capsys):
    db = _db(tmp_path)
    r = aggregate(db, T0, T0 + DAY, TZ, RISK)  # empty db: no division by zero anywhere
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
    assert b["last_close"] == pytest.approx(100.0 + 23 * 0.1)  # mark for positions still open at the end
    r = aggregate(db, start, end, TZ, RISK)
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
    r = aggregate(db, T0, T0 + DAY, TZ, RISK)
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
    rj = aggregate(db, T0, T0 + DAY, TZ, RISK).rejections
    assert rj["total"] == 2 and rj["by_reason"] == {"?": 1, "size_below_min": 1}
    assert rj["by_symbol"]["BTCUSDT"] == {"?": 1, "size_below_min": 1}


def test_downtime_is_the_union_of_heartbeat_gaps_and_reconnects(tmp_path):
    db = _db(tmp_path)
    s = 1000
    for t in (0, 60, 120, 600, 660, 2400):  # 120 -> 600 and 660 -> 2400 are heartbeat gaps
        db.log_event("heartbeat", None, None, T0 + t * s)
    for sym, a, b in [("BTCUSDT", 300, 700), ("ETHUSDT", 310, 690), ("SOLUSDT", 2000, 2100),  # overlapping
                      ("BTCUSDT", -100, 10)]:  # started before the window: only its part inside counts
        db.log_event("reconnect", sym, {"gap_start_ms": T0 + a * s, "gap_end_ms": T0 + b * s}, T0 + b * s)
    o = aggregate(db, T0, T0 + DAY, TZ, RISK).ops
    # [0,10] + [120,700] + [660,2400] -> [0,10] + [120,2400]
    assert o["downtime_ms"] == (10 + 2280) * s and o["downtime_count"] == 2


def test_daily_pnl_against_the_floor(tmp_path):
    db = _db(tmp_path)
    for i, p in enumerate([0.7, 0.2, 0.1, -0.5]):  # peak 1.0 locks floor 1, then P falls to 0.5: breached
        _trade(db, T0 + i * H, p)
    _trade(db, T0 + DAY, -0.3)
    r = aggregate(db, T0 - 7 * H, T0 + 2 * DAY, TZ, RISK)
    d1, d2 = r.trading["daily"]
    assert (str(d1["day"]), d1["n"], d1["peak"], d1["floor"]) == ("2023-11-14", 4, 1.0, 1.0)
    assert d1["net"] == pytest.approx(0.5) and d1["min_margin"] == pytest.approx(-0.5)
    assert d1["reached"] and d1["breached"]
    assert (str(d2["day"]), d2["floor"], d2["reached"], d2["breached"]) == ("2023-11-15", -1.0, False, False)
    assert d2["min_margin"] == pytest.approx(0.7)


def test_daily_floor_reached_without_breach(tmp_path):
    db = _db(tmp_path)
    _trade(db, T0, -0.995)  # budget used up (P - floor = 0.005) but still above the floor
    d = aggregate(db, T0, T0 + DAY, TZ, RISK).trading["daily"][0]
    assert d["reached"] and not d["breached"]


def test_open_positions_marked_at_last_close(tmp_path, capsys):
    db = _db(tmp_path)
    db.upsert_position(Position(0, "BTCUSDT", "long", 1.0, 100.0, 95, 110, T0 + 5, T0 + DAY, fees=0.05,
                                funding=-0.01))
    db.upsert_position(Position(0, "ETHUSDT", "short", 2.0, 50.0, 55, 40, T0 + 5, T0 + DAY))
    r = aggregate(db, T0, T0 + DAY, TZ, RISK)
    r.baselines = {"BTCUSDT": {"buy_hold": 0.03, "last_close": 103.0, "always_long": {
        "tp": 0, "sl": 0, "none": 0, "incomplete": 0, "skipped": 0, "n": 0, "tp_rate": None, "tp_ci": (0, 0)}}}
    print_summary(r)
    out = capsys.readouterr().out
    assert "chưa chốt" in out
    assert "BTCUSDT | long | 1.0 | 100.0 | 103.0 | 2.9400" in out  # 3 - 0.05 fees - 0.01 funding
    assert "ETHUSDT | short | 2.0 | 50.0 | n/a | n/a" in out  # no candle for it
