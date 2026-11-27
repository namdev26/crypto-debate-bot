import asyncio
import dataclasses
import json
from contextlib import suppress
from pathlib import Path

import pytest

from cdbot.app import App
from cdbot.broker.paper import PaperBroker
from cdbot.config import load_config
from cdbot.debate.runner import FakeClaudeRunner
from cdbot.market.state import Reconnected
from cdbot.models import Candle, Position, SymbolFilters
from cdbot.storage.db import DB

ROOT = Path(__file__).resolve().parents[1]
# pinned to the fixtures' symbols so the live config's symbol list can change freely
CFG = dataclasses.replace(load_config(ROOT / "config.yaml"), symbols=["BTCUSDT", "ETHUSDT", "SOLUSDT"])
H, H4 = 3_600_000, 14_400_000
T1H = 1_795_784_400_000  # open of the 1h candle in ws_messages.json
T4H = 1_795_780_800_000  # open of the 4h candle in ws_messages.json
CLOSE = T4H + H4  # a 4h boundary: 1h and 4h candles close together
BASE = {"BTCUSDT": 61527.0, "ETHUSDT": 3000.0, "SOLUSDT": 150.0}
TICK = {"BTCUSDT": 0.1, "ETHUSDT": 0.01, "SOLUSDT": 0.01}
FILTERS = {"BTCUSDT": SymbolFilters("BTCUSDT", 50.0, 0.001, 0.1),
           "ETHUSDT": SymbolFilters("ETHUSDT", 20.0, 0.001, 0.01),
           "SOLUSDT": SymbolFilters("SOLUSDT", 5.0, 0.01, 0.01)}
FIXTURE = json.loads((ROOT / "tests/fixtures/ws_messages.json").read_text())
SLIP, TAKER, MAKER = CFG.paper.slippage, CFG.paper.taker_fee, CFG.paper.maker_fee


def _history(base, step_ms, last_open, n, slope):
    """Gentle uptrend with alternating noise: RSI ~50, no EMA cross, ATR(1h) ~0.14% of price."""
    out, prev = [], base * (1 - slope * n)
    for k in range(n):
        c = base * (1 - slope * (n - k)) + (1 if k % 2 else -1) * base * 0.0004
        out.append(Candle(last_open - (n - 1 - k) * step_ms, prev, max(prev, c) + base * 0.0003,
                          min(prev, c) - base * 0.0003, c, 8000.0 * step_ms / H, last_open - (n - 2 - k) * step_ms - 1))
        prev = c
    return out


def kline(sym, iv, open_ms, close):
    ln = H if iv == "1h" else H4
    return {"data": {"e": "kline", "E": open_ms + ln, "s": sym, "k": {
        "t": open_ms, "T": open_ms + ln - 1, "i": iv, "x": True, "o": str(close), "c": str(close),
        "h": str(close * 1.0003), "l": str(close * 0.9997), "v": str(8000.0 * ln / H)}}}


def book(sym, ts):
    return {"data": {"e": "bookTicker", "s": sym, "b": str(BASE[sym]), "a": str(BASE[sym] + TICK[sym]),
                     "T": ts, "E": ts}}


def trade(sym, price, ts):
    return {"data": {"e": "aggTrade", "s": sym, "p": str(price), "T": ts}}


def mark(sym, ts):
    return {"data": {"e": "markPriceUpdate", "s": sym, "E": ts, "p": str(BASE[sym]), "r": "0.0001", "T": CLOSE + 4 * H}}


def four_hour_close(sym):
    return [book(sym, CLOSE + 1000), trade(sym, BASE[sym], CLOSE + 1000), kline(sym, "1h", CLOSE - H, BASE[sym]), kline(sym, "4h", T4H, BASE[sym])]


def entry(sym):
    return (BASE[sym] + TICK[sym]) * (1 + SLIP)


def judge(action, sl=None, tp=None):
    return {"action": action, "confidence": 0.9, "stop_loss": sl, "take_profit": tp, "horizon_hours": 6,
            "key_reasons": ["test"], "invalidation": "test"}


def responses(*judges):
    r = {role: {"stance": "flat", "confidence": 0.5, "argument": role}
         for role in ("bull", "bear", "bull_rebuttal", "bear_rebuttal", "contrarian")}
    r["risk"] = {"stop_loss_long": 1.0, "take_profit_long": 2.0, "stop_loss_short": 2.0, "take_profit_short": 1.0,
                 "notes": "n"}
    r["judge"] = list(judges)
    return r


LONG_BTC = judge("long", entry("BTCUSDT") - 80, entry("BTCUSDT") + 200)


class FakeRest:
    def __init__(self):
        self.k1m: dict[str, list[Candle]] = {}
        self.range_calls = []
        self.oi_calls = 0

    async def exchange_filters(self, symbols):
        return {s: FILTERS[s] for s in symbols}

    async def open_interest(self, symbol):
        self.oi_calls += 1
        return 1000.0

    async def depth(self, symbol, limit=5):
        return [(1.0, 2.0)], [(1.0, 1.0)]

    async def premium_index(self, symbol):
        return BASE[symbol], 0.0001, CLOSE + 4 * H

    async def klines_range(self, symbol, interval, start_ms, end_ms):
        self.range_calls.append((symbol, interval, start_ms, end_ms))
        return [c for c in self.k1m.get(symbol, []) if start_ms <= c.open_time <= end_ms] if interval == "1m" else []


class FakeStream:
    """Backfills synthetic history, then replays raw ws messages (dicts) or ready events from `feed`."""

    def __init__(self, feed, states, on_event):
        self.feed, self.states, self.on_event = feed, states, on_event

    async def run(self):
        for s, st in self.states.items():
            st.merge_backfill("1h", _history(BASE[s], H, T1H - H, 300, 0.00002))
            st.merge_backfill("4h", _history(BASE[s], H4, T4H - H4, 150, 0.00008))
        while True:
            item = await self.feed.get()
            events = self.states[item["data"]["s"]].apply_message(item) if isinstance(item, dict) else [item]
            for ev in events:
                await self.on_event(ev)
            self.feed.task_done()


class Clock:
    def __init__(self, t=CLOSE + 2000):
        self.t = t

    def __call__(self):
        return self.t


def make_app(tmp_path, runner, db=None, clock=None, rest=None):
    db = db or _db(tmp_path)
    feed = asyncio.Queue()
    app = App(CFG, db, rest or FakeRest(), runner,
              stream_factory=lambda symbols, states, rest, on_event, cfg: FakeStream(feed, states, on_event),
              now_ms=clock or Clock(), root=tmp_path)
    return app, feed


def _db(tmp_path):
    db = DB(tmp_path / "t.sqlite")
    db.init()
    return db


async def push(app, feed, *items):
    for it in items:
        feed.put_nowait(it)
    await asyncio.wait_for(feed.join(), 5)
    await asyncio.wait_for(app.queue.join(), 5)


async def stop(task):
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


def rows(db, sql, *args):
    return db.conn.execute(sql, args).fetchall()


def events(db, kind):
    return [json.loads(r["detail"]) if r["detail"] else None
            for r in rows(db, "SELECT detail FROM events WHERE kind=?", kind)]


async def test_pipeline_opens_and_closes_paper_trade(tmp_path):
    clock = Clock(1_795_787_555_005)  # fixture time, so its 1h close is fresh
    runner = FakeClaudeRunner(responses(LONG_BTC))
    app, feed = make_app(tmp_path, runner, clock=clock)
    task = asyncio.create_task(app.run())
    await push(app, feed, *FIXTURE)
    assert app.rest.oi_calls == 1  # the plain 1h close was evaluated: no setup, so no debate
    assert runner.calls == [] and events(app.db, "stale") == []

    clock.t = CLOSE + 2000
    await push(app, feed, *four_hour_close("BTCUSDT"))
    d = rows(app.db, "SELECT * FROM debates")
    assert [(r["trigger"], r["status"]) for r in d] == [("4h", "ok")]  # 1h+4h together -> one "4h" debate
    assert d[0]["decision_price"] == pytest.approx(BASE["BTCUSDT"] + 0.05)
    assert [c["role"] for c in runner.calls].count("judge") == 1
    rc = rows(app.db, "SELECT * FROM risk_checks")
    assert [(r["debate_id"], r["ok"], r["reason"]) for r in rc] == [(d[0]["id"], 1, "ok")]
    [p] = app.db.open_positions()
    assert p.symbol == "BTCUSDT" and p.debate_id == d[0]["id"] and p.opened_at == CLOSE + 1000

    await push(app, feed, trade("BTCUSDT", LONG_BTC["take_profit"] + 10, CLOSE + 5000))
    await stop(task)
    assert app.db.open_positions() == []
    [c] = app.db.closed_positions_between(0, 2**62)
    assert c.close_reason == "tp" and c.pnl > 0 and c.closed_at == CLOSE + 5000
    assert app.ledger.P == pytest.approx(c.pnl) and app.ledger.P > 0
    assert app.broker.balance() == pytest.approx(CFG.paper.initial_balance + c.pnl)


async def test_flat_decision_recorded_no_position(tmp_path):
    app, feed = make_app(tmp_path, FakeClaudeRunner(responses(judge("flat"))))
    task = asyncio.create_task(app.run())
    await push(app, feed, *four_hour_close("BTCUSDT"))
    await stop(task)
    [d] = rows(app.db, "SELECT * FROM debates")
    assert d["status"] == "ok" and json.loads(d["decision_json"])["action"] == "flat"
    assert [(r["ok"], r["reason"]) for r in rows(app.db, "SELECT * FROM risk_checks")] == [(0, "flat")]
    assert app.db.open_positions() == []


class BoomRunner:
    async def run(self, *args, **kwargs):
        raise RuntimeError("claude exploded")


async def test_pipeline_survives_claude_failure(tmp_path):
    db = _db(tmp_path)
    held = Position(0, "ETHUSDT", "long", 0.05, 3000.0, 2990.0, 3020.0, CLOSE - H, CLOSE + 5 * H)
    db.upsert_position(held)
    app, feed = make_app(tmp_path, BoomRunner(), db=db)
    task = asyncio.create_task(app.run())
    await push(app, feed, *four_hour_close("BTCUSDT"))
    [d] = rows(db, "SELECT * FROM debates")
    assert d["status"] == "failed" and "claude exploded" in d["error"]
    assert d["decision_price"] is not None and d["atr_1h"] is not None
    assert events(db, "debate_failed")[0]["debate_id"] == d["id"]
    assert rows(db, "SELECT * FROM risk_checks") == []

    await push(app, feed, trade("ETHUSDT", 2985.0, CLOSE + 5000))  # through the stop
    await stop(task)
    [c] = db.closed_positions_between(0, 2**62)
    assert c.id == held.id and c.close_reason == "sl"
    assert app.ledger.P == pytest.approx(c.pnl) and c.pnl < 0


async def test_restart_restores_positions_and_ledger(tmp_path):
    e, qty = entry("BTCUSDT"), 0.002
    tp = (3 + qty * e * (1 + TAKER)) / (qty * (1 - MAKER))  # closes at exactly +3 after fees
    e_eth = entry("ETHUSDT")
    runner = FakeClaudeRunner(responses(judge("long", e - 80, tp), judge("long", e_eth - 4, e_eth + 10)))
    app, feed = make_app(tmp_path, runner)
    task = asyncio.create_task(app.run())
    await push(app, feed, *four_hour_close("BTCUSDT"))
    assert app.db.open_positions()[0].qty == qty
    await push(app, feed, trade("BTCUSDT", tp + 1, CLOSE + 5000))
    await push(app, feed, *four_hour_close("ETHUSDT"))
    await stop(task)
    app.db.close()

    app2, _ = make_app(tmp_path, FakeClaudeRunner(responses()), db=DB(tmp_path / "t.sqlite"), clock=Clock(CLOSE + 9000))
    await app2.start()
    assert [p.symbol for p in app2.broker.open_positions()] == ["ETHUSDT"]
    assert app2.ledger.peak == pytest.approx(3) and app2.ledger.P == pytest.approx(3)
    assert app2.ledger.floor == 1
    assert app2.broker.balance() == pytest.approx(CFG.paper.initial_balance + 3)


async def test_kill_file_blocks_entries(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "KILL").touch()
    app, feed = make_app(tmp_path, FakeClaudeRunner(responses(LONG_BTC)))
    task = asyncio.create_task(app.run())
    await push(app, feed, *four_hour_close("BTCUSDT"))
    await stop(task)
    assert app.killed
    assert [(r["ok"], r["reason"]) for r in rows(app.db, "SELECT * FROM risk_checks")] == [(0, "killed")]
    assert app.db.open_positions() == []


async def test_daily_debate_cap(tmp_path):
    db = _db(tmp_path)
    for i in range(CFG.trigger.max_debates_per_day):
        db.insert_debate("ETHUSDT", CLOSE - i * 60_000, "4h", "f", [], None, "failed", "x", 1, 0.0, None, None)
    runner = FakeClaudeRunner(responses(LONG_BTC))
    app, feed = make_app(tmp_path, runner, db=db)
    task = asyncio.create_task(app.run())
    await push(app, feed, *four_hour_close("BTCUSDT"))
    await stop(task)
    assert runner.calls == []
    assert rows(db, "SELECT COUNT(*) n FROM debates")[0]["n"] == CFG.trigger.max_debates_per_day
    assert events(db, "debate_cap")


async def test_reconnect_triggers_gap_reconcile(tmp_path):
    db = _db(tmp_path)
    held = Position(0, "BTCUSDT", "long", 0.002, 61500.0, 61400.0, 62000.0, CLOSE - 2 * H, CLOSE + 5 * H)
    db.upsert_position(held)
    db.log_event("heartbeat", None, None, CLOSE + 1000)  # no downtime before this start
    rest = FakeRest()
    t = CLOSE - 30 * 60_000
    rest.k1m["BTCUSDT"] = [Candle(t, 61500.0, 61520.0, 61350.0, 61380.0, 10.0, t + 59_999)]
    app, feed = make_app(tmp_path, FakeClaudeRunner(responses()), db=db, rest=rest)
    task = asyncio.create_task(app.run())
    gap_start = CLOSE - 3_600_000 + 12_345
    await push(app, feed, Reconnected("BTCUSDT", gap_start, CLOSE))
    await stop(task)
    assert events(db, "reconnect")[-1] == {"gap_start_ms": gap_start, "gap_end_ms": CLOSE}
    assert ("BTCUSDT", "1m", gap_start - 12_345, CLOSE) in rest.range_calls  # from the start of the gap's minute
    [c] = db.closed_positions_between(0, 2**62)
    assert c.id == held.id and c.close_reason == "sl" and c.closed_at == t + 59_999
    assert app.ledger.P == pytest.approx(c.pnl)


async def test_startup_reconciles_downtime(tmp_path):
    db = _db(tmp_path)
    held = Position(0, "BTCUSDT", "long", 0.002, 61500.0, 61400.0, 62000.0, CLOSE - 3 * H, CLOSE + 5 * H)
    db.upsert_position(held)
    last_hb = CLOSE - H + 12_345
    db.log_event("heartbeat", None, None, last_hb)  # the previous process died after this
    rest = FakeRest()
    t = CLOSE - 30 * 60_000
    rest.k1m["BTCUSDT"] = [Candle(t, 61500.0, 61520.0, 61350.0, 61380.0, 10.0, t + 59_999)]
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), db=db, rest=rest)
    await app.start()
    assert [c[:2] for c in rest.range_calls] == [("BTCUSDT", "1m")]  # only symbols holding a position
    assert rest.range_calls[0][2:] == (last_hb - 12_345, CLOSE + 2000)
    assert events(db, "reconnect") == [{"gap_start_ms": last_hb, "gap_end_ms": CLOSE + 2000}]
    assert app.broker.open_positions() == []
    [c] = db.closed_positions_between(0, 2**62)
    assert c.id == held.id and c.close_reason == "sl" and c.exit_price == pytest.approx(61400 * (1 - SLIP))
    assert app.ledger.P == pytest.approx(c.pnl)


async def test_startup_reconcile_starts_at_open_when_no_heartbeat(tmp_path):
    db = _db(tmp_path)
    db.upsert_position(Position(0, "ETHUSDT", "long", 0.05, 3000.0, 2990.0, 3020.0, CLOSE - H, CLOSE + 5 * H))
    rest = FakeRest()
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), db=db, rest=rest)
    await app.start()
    assert rest.range_calls == [("ETHUSDT", "1m", CLOSE - H, CLOSE + 2000)]
    assert len(app.broker.open_positions()) == 1


class GapFailBroker(PaperBroker):
    async def reconcile_gap(self, symbol, candles_1m):
        raise RuntimeError("reconcile bug")


async def test_stream_crash_backoff_and_survives_reconcile_error(tmp_path):
    clock, sleeps, runs = Clock(), [], []

    class Crashing:
        def __init__(self, states):
            self.states = states

        async def run(self):
            runs.append(1)
            self.states["BTCUSDT"].last_tick_ms = clock.t  # so the post-crash reconcile runs (and fails)
            if len(runs) == 4:
                clock.t += 61_000  # this run was healthy for over a minute: backoff resets
            if len(runs) == 5:
                await asyncio.Event().wait()
            async with asyncio.TaskGroup() as tg:
                tg.create_task(asyncio.sleep(0))
                raise ValueError("socket loop bug")

    async def fake_sleep(s):
        sleeps.append(s)

    db = _db(tmp_path)
    app = App(CFG, db, FakeRest(), FakeClaudeRunner(responses()), broker=GapFailBroker(CFG.paper, 100.0),
              stream_factory=lambda symbols, states, rest, on_event, cfg: Crashing(states), now_ms=clock,
              root=tmp_path, sleep=fake_sleep)
    task = asyncio.create_task(app.run())
    async with asyncio.timeout(5):
        while len(runs) < 5:
            await asyncio.sleep(0.01)
    assert not task.done()
    await stop(task)
    assert sleeps == [5, 10, 20, 5]
    assert "socket loop bug" in events(db, "stream_error")[0]["error"]
    assert len(events(db, "gap_reconcile_error")) == 4 and "reconcile bug" in events(db, "gap_reconcile_error")[0]["error"]


async def test_heartbeat_withheld_while_every_symbol_is_stalled(tmp_path):
    clock = Clock()
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), clock=clock)
    for st in app.states.values():
        st.last_trade = (1.0, clock.t - 601_000)
    await app._heartbeat()
    await app._heartbeat()
    assert events(app.db, "heartbeat") == [] and len(events(app.db, "data_stall")) == 1  # once per stall
    app.states["ETHUSDT"].last_trade = (1.0, clock.t - 1000)  # one symbol alive: the bot is healthy
    await app._heartbeat()
    assert len(events(app.db, "heartbeat")) == 1
    clock.t += 700_000
    await app._heartbeat()
    assert len(events(app.db, "heartbeat")) == 1 and len(events(app.db, "data_stall")) == 2  # a new stall


async def test_heartbeat_withheld_when_only_markprice_flows(tmp_path):
    clock = Clock()
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), clock=clock)
    clock.t += 601_000
    for sym, st in app.states.items():
        st.apply_message(mark(sym, clock.t))  # markPrice@1s keeps ticking, no aggTrade anywhere
    await app._heartbeat()
    assert events(app.db, "heartbeat") == [] and len(events(app.db, "data_stall")) == 1


async def test_trade_after_markprice_only_stretch_reconciles_from_previous_trade(tmp_path):
    rest = FakeRest()
    app, feed = make_app(tmp_path, FakeClaudeRunner(responses()), rest=rest)
    task = asyncio.create_task(app.run())
    t0 = CLOSE + 3000
    await push(app, feed, trade("BTCUSDT", 61500.0, t0))
    # trades stop but markPrice keeps the generic tick fresh for 120 s
    await push(app, feed, *(mark("BTCUSDT", t0 + k * 1000) for k in range(1, 121)))
    await push(app, feed, trade("BTCUSDT", 61500.0, t0 + 121_000))
    await stop(task)
    assert events(app.db, "reconnect") == [{"gap_start_ms": t0, "gap_end_ms": t0 + 121_000}]
    assert ("BTCUSDT", "1m", t0 // 60_000 * 60_000, t0 + 121_000) in rest.range_calls


async def test_trade_after_silent_gap_reconciles_before_processing(tmp_path):
    db = _db(tmp_path)
    held = Position(0, "BTCUSDT", "long", 0.002, 61500.0, 61400.0, 62000.0, CLOSE - 2 * H, CLOSE + 5 * H)
    db.upsert_position(held)
    db.log_event("heartbeat", None, None, CLOSE + 2000)  # no downtime before this start
    rest = FakeRest()
    m = CLOSE + 60_000  # inside the silent gap, after the startup reconcile window
    rest.k1m["BTCUSDT"] = [Candle(m, 61500.0, 61520.0, 61350.0, 61380.0, 10.0, m + 59_999)]
    app, feed = make_app(tmp_path, FakeClaudeRunner(responses()), db=db, rest=rest)
    task = asyncio.create_task(app.run())
    await push(app, feed, trade("BTCUSDT", 61500.0, CLOSE + 3000))
    assert events(db, "reconnect") == [{"gap_start_ms": CLOSE + 2000, "gap_end_ms": CLOSE + 2000}]  # startup
    # the socket stayed up but went silent for 127 s; this print is through TP, the gap held the SL first
    await push(app, feed, trade("BTCUSDT", 62100.0, CLOSE + 130_000))
    await stop(task)
    assert events(db, "reconnect")[-1] == {"gap_start_ms": CLOSE + 3000, "gap_end_ms": CLOSE + 130_000}
    assert ("BTCUSDT", "1m", CLOSE, CLOSE + 130_000) in rest.range_calls
    [c] = db.closed_positions_between(0, 2**62)
    assert c.close_reason == "sl" and c.closed_at == m + 59_999


class FlakyGapBroker(PaperBroker):
    def __init__(self, *a, fails):
        super().__init__(*a)
        self.fails = fails

    async def reconcile_gap(self, symbol, candles_1m):
        if self.fails:
            self.fails -= 1
            raise RuntimeError("klines glitch")
        return await super().reconcile_gap(symbol, candles_1m)


async def test_failed_gap_reconcile_is_retried_next_minute(tmp_path):
    db = _db(tmp_path)
    broker = FlakyGapBroker(CFG.paper, 100.0, fails=2)
    broker.load([Position(0, "BTCUSDT", "long", 0.002, 61500.0, 61400.0, 62000.0, CLOSE - 2 * H, CLOSE + 5 * H)])
    rest = FakeRest()
    rest.k1m["BTCUSDT"] = [Candle(CLOSE - H, 61500.0, 61520.0, 61350.0, 61380.0, 10.0, CLOSE - H + 59_999)]
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), db=db, rest=rest)
    app.broker = broker
    await app._reconcile(Reconnected("BTCUSDT", CLOSE - H, CLOSE))
    await app._minutely()  # retry 1 fails
    assert len(broker.open_positions()) == 1 and len(events(db, "gap_reconcile_error")) == 2
    await app._minutely()  # retry 2 succeeds
    await app._minutely()  # nothing left to retry
    assert broker.open_positions() == [] and len(events(db, "gap_reconcile_error")) == 2
    assert db.closed_positions_between(0, 2**62)[0].close_reason == "sl"
    assert len(events(db, "reconnect")) == 1  # a retry is not another outage


async def test_gap_reconcile_gives_up_after_ten_retries(tmp_path):
    db = _db(tmp_path)
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), db=db)
    app.broker = FlakyGapBroker(CFG.paper, 100.0, fails=99)
    await app._reconcile(Reconnected("BTCUSDT", CLOSE - H, CLOSE))
    for _ in range(12):
        await app._minutely()
    assert len(events(db, "gap_reconcile_error")) == 11  # first try + 10 retries
    assert events(db, "gap_reconcile_gave_up") == [{"gap_start_ms": CLOSE - H, "gap_end_ms": CLOSE}]


async def test_no_stall_before_the_first_tick_of_a_fresh_start(tmp_path):
    clock = Clock()
    app, _ = make_app(tmp_path, FakeClaudeRunner(responses()), clock=clock)
    await app.start()  # backfill and connect take a while: no tick yet is not a stall
    await app._heartbeat()
    assert len(events(app.db, "heartbeat")) == 1 and events(app.db, "data_stall") == []
    clock.t += 601_000  # but a stream that never delivers is
    await app._heartbeat()
    assert len(events(app.db, "heartbeat")) == 1 and len(events(app.db, "data_stall")) == 1
