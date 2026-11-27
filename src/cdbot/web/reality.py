"""What the market did after a debate: 1m closes from Binance (cached in the web's own DB), scored like the bot scores."""
from cdbot.stats.scoring import H, MIN, _price_at, direction_correct, first_touch

_SPAN_MIN = 24 * H
_MAX_POINTS = 360


async def candles(cache, rest, symbol, start_ms, end_ms):
    """Closed 1m candles with open_time in [start, end - 1m]; only the missing tail is fetched."""
    first = -(-start_ms // MIN) * MIN
    stop = first + max(0, (end_ms - first) // MIN) * MIN  # exclusive: last whole minute before end
    have = cache.get_1m(symbol, first, stop)
    if stop > first and (not have or have[-1].open_time < stop - MIN):
        frm = have[-1].open_time + MIN if have else first
        cache.cache_1m(symbol, await rest.klines_range(symbol, "1m", frm, stop - 1))
        have = cache.get_1m(symbol, first, stop)
    return have


def _pct(a, b):
    return None if a is None or not b else (a / b - 1) * 100


def compute(d: dict, dec: dict, cs: list, now_ms: int) -> dict:
    ts, p0, atr, act = d["ts"], d["decision_price"], d["atr_1h"], dec.get("action")
    h = dec.get("horizon_hours") if type(dec.get("horizon_hours")) is int else 4
    sl, tp = dec.get("stop_loss"), dec.get("take_profit")
    last_t = cs[-1].open_time + MIN if cs else ts  # data covers [ts, last_t)
    horizons = []
    for key, x in (("1h", 1), ("4h", 4), ("horizon", h)):
        due = ts + x * H
        px = _price_at(cs, due) if last_t >= due else None  # matured: the candle closing at `due` is in
        scorable = px is not None and (atr or act != "flat")  # flat is judged against 0.5 x ATR
        horizons.append({"key": key, "hours": x, "due_ms": due, "matured": px is not None, "price": px,
                         "change_pct": _pct(px, p0), "correct": direction_correct(act, p0, px, atr) if scorable else None})
    win = [c for c in cs if c.open_time < ts + h * H]
    touch = None
    if act in ("long", "short") and win:
        touch = first_touch(act, sl, tp, win)
    hi = max((c.high for c in win), default=None)
    lo = min((c.low for c in win), default=None)
    up, down = _pct(hi, p0), (None if lo is None else -_pct(lo, p0))

    def to_atr(v):
        return None if v is None or not atr else v / 100 * p0 / atr
    fav, adv = {"long": (up, down), "short": (down, up)}.get(act, (None, None))
    step = max(1, -(-len(cs) // _MAX_POINTS))
    pts = cs[::step] + ([cs[-1]] if cs and (len(cs) - 1) % step else [])
    return {
        "symbol": d["symbol"], "ts": ts, "action": act, "price0": p0, "atr": atr, "stop_loss": sl, "take_profit": tp,
        "horizon_h": h, "now_ms": now_ms, "end_ms": min(now_ms, ts + max(_SPAN_MIN, h * H)),
        "price_now": cs[-1].close if cs else None, "change_now_pct": _pct(cs[-1].close if cs else None, p0),
        "horizons": horizons, "first_touch": touch, "touch_final": last_t >= ts + h * H,
        "band": [p0 - 0.5 * atr, p0 + 0.5 * atr] if act == "flat" and atr else None,
        "excursion": {"up_pct": up, "down_pct": down, "up_atr": to_atr(up), "down_atr": to_atr(down),
                      "mfe_pct": fav, "mae_pct": adv, "mfe_atr": to_atr(fav), "mae_atr": to_atr(adv),
                      "window_h": h},
        "series": [[c.open_time + MIN, c.close] for c in pts],
        "error": None,
    }


async def reality(d: dict, dec: dict | None, cache, rest, now_ms: int) -> dict:
    if d["status"] != "ok" or not dec or not d["decision_price"]:
        return {"error": "tranh luận lỗi hoặc không có quyết định: không có gì để so sánh"}
    h = dec.get("horizon_hours") if type(dec.get("horizon_hours")) is int else 4
    end = min(now_ms, d["ts"] + max(_SPAN_MIN, h * H))
    try:
        cs = await candles(cache, rest, d["symbol"], d["ts"], end)
    except Exception as e:  # network / HTTP error: the page says it could not get prices
        return {"error": f"không lấy được giá: {type(e).__name__}: {e}"}
    return compute(d, dec, cs, now_ms)
