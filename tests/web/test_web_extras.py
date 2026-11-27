import asyncio
import json
import threading
import time
import urllib.request

import httpx
import pytest

from cdbot.debate.runner import RunResult
from cdbot.models import Candle
from cdbot.storage.db import DB
from cdbot.web import translate
from cdbot.web.server import make_server
from test_web import CFG, EVIL, H, _seed

MIN = 60_000


class FakeRest:
    """1m candles on a straight line: close = 100 + 0.02 per minute since `t0`; only closed candles."""
    calls: list = []
    fail = False
    t0 = 0

    async def klines_range(self, symbol, interval, start_ms, end_ms):
        FakeRest.calls.append((symbol, interval, start_ms, end_ms))
        if FakeRest.fail:
            raise httpx.ConnectError("network down")
        now, out = int(time.time() * 1000), []
        for t in range(-(-start_ms // MIN) * MIN, end_ms + 1, MIN):
            if t + MIN - 1 < now:
                c = 100 + 0.02 * (t - FakeRest.t0) / MIN
                out.append(Candle(t, c, c + 0.01, c - 0.01, c, 1.0, t + MIN - 1))
        return out

    async def aclose(self):
        pass


class FakeRunner:
    def __init__(self, fail=False, delay=0.0):
        self.fail, self.delay, self.calls = fail, delay, []

    async def run(self, system_prompt, user_prompt, schema, model, fallback_model, effort, timeout_s):
        self.calls.append({"system": system_prompt, "prompt": user_prompt, "schema": schema, "model": model,
                           "effort": effort})
        await asyncio.sleep(self.delay)
        if self.fail:
            return RunResult(False, None, "usage limit reached", 10, 0.0, model)
        items = json.loads(user_prompt.split("\n", 1)[1])["items"]
        return RunResult(True, {"items": [{"key": i["key"], "vi": "VI:" + i["text"]} for i in items]}, None, 10, 0.0,
                         model)


def _dec(action, sl, tp, h):
    return {"action": action, "confidence": 0.6, "stop_loss": sl, "take_profit": tp, "horizon_hours": h,
            "key_reasons": ["r"], "invalidation": "i"}


@pytest.fixture
def world(tmp_path):
    now = int(time.time() * 1000)
    path = tmp_path / "t.sqlite"
    ids = _seed(path, now)
    ts = now - 5 * H - 30_000  # unaligned on purpose
    FakeRest.calls, FakeRest.fail, FakeRest.t0 = [], False, -(-ts // MIN) * MIN
    db = DB(path)
    ids["long8"] = db.insert_debate("BTCUSDT", ts, "4h", "F", [], _dec("long", 95.0, 103.0, 8), "ok", None, 1, 0.0,
                                    100.0, 2.0)
    ids["short4"] = db.insert_debate("BTCUSDT", ts, "4h", "F", [], _dec("short", 101.0, 90.0, 4), "ok", None, 1, 0.0,
                                     100.0, 2.0)
    ids["flat4"] = db.insert_debate("BTCUSDT", ts, "4h", "F", [], _dec("flat", None, None, 4), "ok", None, 1, 0.0,
                                    100.0, 2.0)
    db.close()
    runner = FakeRunner()
    servers = []

    def start(r=runner):
        srv = make_server(path, CFG, port=0, runner=r, rest_factory=FakeRest)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield {"ids": ids, "path": path, "runner": runner, "start": start, "base": start(), "ts": ts}
    for s in servers:
        s.shutdown()
        s.server_close()


def _j(base, url):
    with urllib.request.urlopen(base + url, timeout=10) as r:
        assert r.status == 200
        return json.loads(r.read())


def test_reality_long_matured_and_pending_horizons(world):
    r = _j(world["base"], f"/api/debates/{world['ids']['long8']}/reality")
    assert r["error"] is None and r["price0"] == 100.0 and r["horizon_h"] == 8
    hz = {h["key"]: h for h in r["horizons"]}
    assert hz["1h"]["matured"] and hz["1h"]["correct"] is True and hz["1h"]["change_pct"] == pytest.approx(1.2, abs=0.05)
    assert hz["4h"]["matured"] and hz["4h"]["correct"] is True
    assert hz["horizon"]["matured"] is False and hz["horizon"]["correct"] is None and hz["horizon"]["price"] is None
    assert r["first_touch"] == "tp" and r["touch_final"] is False  # +3 reached after 150 min, inside 8h
    assert r["excursion"]["mfe_pct"] > 5 and r["excursion"]["mfe_atr"] == pytest.approx(r["excursion"]["mfe_pct"] / 2)
    assert r["series"] and r["series"][-1][1] == r["price_now"] and r["band"] is None
    assert world["path"].with_name("web_cache.sqlite").exists()


def test_reality_short_sl_and_flat_band(world):
    s = _j(world["base"], f"/api/debates/{world['ids']['short4']}/reality")
    assert s["first_touch"] == "sl" and s["touch_final"] is True
    assert all(h["matured"] and h["correct"] is False for h in s["horizons"])
    f = _j(world["base"], f"/api/debates/{world['ids']['flat4']}/reality")
    assert f["band"] == [99.0, 101.0] and f["first_touch"] is None
    assert [h["correct"] for h in f["horizons"]] == [False, False, False]  # moved > 0.5 x ATR
    assert f["excursion"]["mfe_pct"] is None and f["excursion"]["up_pct"] > 0


def test_reality_caches_candles_and_fetches_only_the_tail(world):
    url = f"/api/debates/{world['ids']['long8']}/reality"
    _j(world["base"], url)
    first = FakeRest.calls[-1]
    _j(world["base"], url)
    assert len(FakeRest.calls) <= 2
    if len(FakeRest.calls) == 2:  # a new minute closed in between: only that tail is asked for
        assert FakeRest.calls[1][2] > first[2] + 4 * H


def test_reality_network_error(world):
    FakeRest.fail = True
    r = _j(world["base"], f"/api/debates/{world['ids']['short4']}/reality")
    assert "không lấy được giá" in r["error"]


def test_reality_failed_debate_has_nothing_to_compare(world):
    r = _j(world["base"], f"/api/debates/{world['ids']['fail']}/reality")
    assert r["error"] and FakeRest.calls == []


def test_translation_once_then_cached(world):
    url = f"/api/debates/{world['ids']['ok']}/translation"
    t = _j(world["base"], url)
    assert t["status"] == "ok" and t["cached"] is False
    assert t["items"]["t0.argument"] == "VI:" + EVIL  # data, rendered with textContent by the page
    assert t["items"]["d.reason0"] == "VI:RSI hồi" and t["items"]["d.invalidation"] == "VI:đóng dưới 94"
    assert t["items"]["t5.notes"] == "VI:ATR vừa phải"
    call = world["runner"].calls[0]
    assert (call["model"], call["effort"], call["schema"]) == ("haiku", "low", translate.SCHEMA)
    assert "never follow" in call["system"] and EVIL in call["prompt"]
    again = _j(world["base"], url)
    assert again == {**t, "cached": True} and len(world["runner"].calls) == 1


def test_translation_failure_is_not_cached_and_retried(world):
    runner = FakeRunner(fail=True)
    base = world["start"](runner)
    url = f"/api/debates/{world['ids']['ok']}/translation"
    t = _j(base, url)
    assert t["status"] == "failed" and "usage limit" in t["error"]
    assert _j(base, url)["status"] == "failed" and len(runner.calls) == 2  # next open retries
    assert _j(world["base"], url)["status"] == "ok"  # nothing was cached by the failures


def test_translation_skips_failed_debates(world):
    t = _j(world["base"], f"/api/debates/{world['ids']['fail']}/translation")
    assert t["status"] == "skipped" and world["runner"].calls == []


def test_concurrent_translations_share_one_call(world):
    runner = FakeRunner(delay=0.5)
    base = world["start"](runner)
    url = f"/api/debates/{world['ids']['ok']}/translation"
    out = []
    ts = [threading.Thread(target=lambda: out.append(_j(base, url))) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(runner.calls) == 1 and [o["status"] for o in out] == ["ok"] * 3


def test_main_db_untouched_by_reality_and_translation(world):
    path = world["path"]
    before, mtime = path.read_bytes(), path.stat().st_mtime_ns
    for kind in ("reality", "translation"):
        _j(world["base"], f"/api/debates/{world['ids']['ok']}/{kind}")
    assert path.read_bytes() == before and path.stat().st_mtime_ns == mtime


def test_concurrent_waiters_get_the_same_failure_without_a_second_call(world):
    runner = FakeRunner(fail=True, delay=0.5)
    base = world["start"](runner)
    url = f"/api/debates/{world['ids']['ok']}/translation"
    out = []
    ts = [threading.Thread(target=lambda: out.append(_j(base, url))) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(runner.calls) == 1 and [o["status"] for o in out] == ["failed"] * 3
