"""Prediction scoring: direction hit-rate at +1h/+4h/+horizon and first-touch of SL/TP for every ok debate."""
import json
import logging
import math

log = logging.getLogger(__name__)
H = 3_600_000
MIN = 60_000
_BUCKETS = [(0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.0)]


def first_touch(side, sl, tp, candles_1m) -> str:
    long = side == "long"
    for c in candles_1m:
        if sl is not None and (c.low <= sl if long else c.high >= sl):  # SL first: same-candle both -> "sl"
            return "sl"
        if tp is not None and (c.high >= tp if long else c.low <= tp):
            return "tp"
    return "none"


def direction_correct(action, price0, price_h, atr) -> bool:
    d = price_h - price0
    if action == "flat":
        return abs(d) < 0.5 * atr
    return d > 0 if action == "long" else d < 0


def wilson(k, n, z=1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return mid - half, mid + half


def brier(probs, outcomes) -> float | None:
    if not probs:
        return None
    return sum((p - o) ** 2 for p, o in zip(probs, outcomes)) / len(probs)


def calibration(probs, outcomes) -> list[tuple[float, float, int, float, float]]:
    out = []
    for i, (lo, hi) in enumerate(_BUCKETS):
        last = i == len(_BUCKETS) - 1
        pts = [(p, o) for p, o in zip(probs, outcomes) if lo <= p < hi or (last and p == hi)]
        if pts:
            n = len(pts)
            out.append((lo, hi, n, sum(p for p, _ in pts) / n, sum(o for _, o in pts) / n))
    return out


def _price_at(candles, end_ms):
    prior = [c for c in candles if c.open_time < end_ms]
    return prior[-1].close if prior else None


def _horizon(dec):
    if not isinstance(dec, dict) or dec.get("action") not in ("long", "short", "flat"):
        return None
    h = dec.get("horizon_hours")
    return h if type(h) is int and 1 <= h <= 24 else None


async def score_pending(db, rest, now_ms) -> dict:
    """Score matured, unscored debates. Unscorable ones get a first_touch='unscorable' row so they stop retrying."""
    n = {"scored": 0, "unscorable": 0, "pending": 0}
    for d in db.unscored_debates(now_ms):
        try:
            try:
                dec = json.loads(d["decision_json"]) if d["decision_json"] else None
            except ValueError:
                dec = None
            h = _horizon(dec)
            if h is None or d["decision_price"] is None or d["atr_1h"] is None:
                db.save_score(d["id"], None, None, None, "unscorable", now_ms)
                n["unscorable"] += 1
                continue
            ts = d["ts"]
            span = max(4 * H, h * H)
            mature = ts + span + MIN
            if now_ms < mature:
                n["pending"] += 1
                continue
            first = -(-ts // MIN) * MIN  # first 1m candle with open_time >= ts
            need = (ts + span - first + MIN - 1) // MIN
            candles = db.get_1m(d["symbol"], ts, ts + span)
            if len(candles) < need:
                db.cache_1m(d["symbol"], await rest.klines_range(d["symbol"], "1m", ts, ts + span))
                candles = db.get_1m(d["symbol"], ts, ts + span)
            if len(candles) < need:
                if now_ms >= mature + 24 * H:  # gap never filled: give up, keep it visible in the stats
                    db.save_score(d["id"], None, None, None, "unscorable", now_ms)
                    n["unscorable"] += 1
                else:
                    n["pending"] += 1
                continue
            p0, atr, act = d["decision_price"], d["atr_1h"], dec["action"]
            res = [direction_correct(act, p0, _price_at(candles, ts + x * H), atr) for x in (1, 4, h)]
            touch = None if act == "flat" else first_touch(
                act, dec.get("stop_loss"), dec.get("take_profit"), [c for c in candles if c.open_time < ts + h * H])
            db.save_score(d["id"], *res, touch, now_ms)
            n["scored"] += 1
        except Exception:
            log.exception("scoring debate %s failed", d["id"])
            n["pending"] += 1
    return n
