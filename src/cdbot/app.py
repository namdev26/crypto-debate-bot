"""App: wires stream -> debate queue -> RiskGuard -> approver -> broker, plus timers. DB calls stay on the event loop."""
import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from cdbot.approval.base import AutoApprover
from cdbot.broker.paper import PaperBroker
from cdbot.config import Config, tf_ms
from cdbot.debate.orchestrator import DebateResult, run_debate
from cdbot.debate.prompts import system_prompts
from cdbot.features import build_features, render_features
from cdbot.market.state import CandleClosed, Funding, MarketState, Reconnected, Trade
from cdbot.market.stream import MarketStream
from cdbot.risk.guard import evaluate
from cdbot.risk.ledger import DayLedger, day_bounds
from cdbot.stats.report import aggregate, baselines, render_html
from cdbot.stats.scoring import score_pending
from cdbot.trigger import should_debate

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]  # repo root, so paths never depend on the working directory
MIN, H4 = 60_000, 14_400_000
STREAM_RESTART_S, STREAM_MAX_BACKOFF_S, STREAM_HEALTHY_MS = 5, 60, 60_000
DATA_STALL_S = 600  # no market tick on any symbol this long: stop beating so the watchdog restarts us
GAP_RETRIES = 10


async def write_report(db, rest, cfg: Config, start_ms: int, end_ms: int, path: Path):
    r = aggregate(db, start_ms, end_ms, cfg.tz, cfg.risk)
    try:
        r.baselines = await baselines(rest, db, cfg.symbols, start_ms, end_ms)
    except Exception:  # baselines need the network; the DB part of the report must still be written
        log.exception("baselines failed")
    path.parent.mkdir(parents=True, exist_ok=True)
    render_html(r, path)
    return r


class App:
    def __init__(self, cfg: Config, db, rest, runner, broker=None, approver=None, stream_factory=MarketStream, *,
                 now_ms: Callable[[], int] = lambda: int(time.time() * 1000), root: Path = ROOT,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.cfg, self.db, self.rest, self.runner = cfg, db, rest, runner
        self.broker = broker  # None -> PaperBroker built in start(), seeded with realized P&L from the DB
        self.approver = approver or AutoApprover()
        self.stream_factory, self.now_ms, self.root, self._sleep = stream_factory, now_ms, Path(root), sleep
        self.states = {s: MarketState(s, timeframes=cfg.market.timeframes) for s in cfg.symbols}
        self.base, self.high = cfg.market.timeframes
        self.prompts = system_prompts(self.base, self.high)
        self.ledger = DayLedger(cfg.risk, cfg.tz)
        self.queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.filters = {}
        self.prev_1h, self.last_oi = {}, {}
        self._stalled, self._started_ms = False, 0
        self._gap_retries: list[tuple[Reconnected, int]] = []  # (gap, retries done so far)

    @property
    def killed(self) -> bool:
        return (self.root / "data" / "KILL").exists()

    async def start(self) -> None:
        self.filters = await self.rest.exchange_filters(self.cfg.symbols)
        missing = set(self.cfg.symbols) - set(self.filters)
        if missing:
            raise RuntimeError(f"symbols missing from exchangeInfo: {sorted(missing)}")
        self.db.init()
        now, last_hb = self.now_ms(), self.db.last_heartbeat_ms()
        self._started_ms = now  # stall clock for symbols that have not ticked yet
        self.ledger.rebuild(self.db, now)
        if self.broker is None:
            realized = sum(p.pnl or 0.0 for p in self.db.closed_positions_between(0, 2**62))
            self.broker = PaperBroker(self.cfg.paper, self.cfg.paper.initial_balance + realized)
        self.broker.load(self.db.open_positions())
        # a fresh stream reports no gap: cover the downtime since the previous process's last heartbeat
        for p in self.broker.open_positions():
            await self._reconcile(Reconnected(p.symbol, max(last_hb or 0, p.opened_at), now))
        self.db.log_event("start", None, {"balance": self.broker.balance(), "day_pnl": self.ledger.P,
                                          "open_positions": len(self.broker.open_positions())}, self.now_ms())

    async def run(self) -> None:
        await self.start()
        async with asyncio.TaskGroup() as tg:
            tg.create_task(self._run_stream())
            tg.create_task(self._debate_worker())
            tg.create_task(self._every(60, self._heartbeat))
            tg.create_task(self._every(10, self._time_stops))
            tg.create_task(self._every(60, self._minutely))
            tg.create_task(self._every(3600, self._score))

    # ---- market events (awaited inline on the socket reader: keep fast, never debate here) ----

    async def on_event(self, ev) -> None:
        if isinstance(ev, CandleClosed):
            self._on_candle(ev)
        elif isinstance(ev, Trade):
            if ev.prev_tick_ms and ev.ts - ev.prev_tick_ms > self.cfg.market.stale_s * 1000:
                # the socket stayed up but went silent: cover the silence before acting on this print
                await self._reconcile(Reconnected(ev.symbol, ev.prev_tick_ms, ev.ts))
            self._persist_closed(await self.broker.on_trade(ev.symbol, ev.price, ev.ts))
        elif isinstance(ev, Funding):
            await self.broker.on_funding(ev.symbol, ev.rate, ev.mark, ev.ts)
            for p in self.broker.open_positions():
                if p.symbol == ev.symbol:
                    self.db.upsert_position(p)
        elif isinstance(ev, Reconnected):
            await self._reconcile(ev)

    def _on_candle(self, ev: CandleClosed) -> None:
        t = ev.candle.close_time
        if (t + 1) % tf_ms(self.high):
            self.queue.put_nowait((ev.symbol, self.base))
            return
        # higher-timeframe boundary: enqueue once, on whichever close arrives second, so features see both
        c = self.states[ev.symbol].candles
        if all(c[i] and c[i][-1].close_time == t for i in (self.base, self.high)):
            self.queue.put_nowait((ev.symbol, self.high))

    async def _reconcile(self, ev: Reconnected, retries: int = 0) -> None:
        gap = {"gap_start_ms": ev.gap_start_ms, "gap_end_ms": ev.gap_end_ms}
        if not retries:  # a retry is the same outage, not another one
            self.db.log_event("reconnect", ev.symbol, gap, self.now_ms())
        try:  # include the minute the gap started in: its later trades were never seen
            candles = await self.rest.klines_range(ev.symbol, "1m", ev.gap_start_ms // MIN * MIN, ev.gap_end_ms)
            self._persist_closed(await self.broker.reconcile_gap(ev.symbol, candles))
        except Exception as e:
            log.exception("gap reconcile failed for %s", ev.symbol)
            self.db.log_event("gap_reconcile_error", ev.symbol, {"error": repr(e)}, self.now_ms())
            if retries < GAP_RETRIES:
                self._gap_retries.append((ev, retries + 1))
            else:
                self.db.log_event("gap_reconcile_gave_up", ev.symbol, gap, self.now_ms())

    def _persist_closed(self, closed) -> None:
        for p in closed:
            self.db.upsert_position(p)
            if p.closed_at >= self.ledger.day_start_ms:  # a gap close from before midnight belongs to yesterday
                self.ledger.on_close(p.pnl, p.closed_at)

    async def _run_stream(self) -> None:
        delay = STREAM_RESTART_S
        while True:
            started = self.now_ms()
            try:
                await self.stream_factory(self.cfg.symbols, self.states, self.rest, self.on_event, self.cfg.market).run()
                log.warning("market stream returned; restarting")
            except* Exception as eg:
                log.error("market stream crashed; restarting", exc_info=eg)
                self.db.log_event("stream_error", None, {"error": "; ".join(map(repr, eg.exceptions))}, self.now_ms())
            if self.now_ms() - started >= STREAM_HEALTHY_MS:
                delay = STREAM_RESTART_S
            await self._sleep(delay)
            delay = min(delay * 2, STREAM_MAX_BACKOFF_S)
            # shortcut: a fresh stream never reports a gap, so reconcile up to now here; the seconds until it
            # reconnects fall inside the still-open 1m candle and are not covered
            now = self.now_ms()
            for s, st in self.states.items():
                if st.last_tick_ms:
                    await self._reconcile(Reconnected(s, st.last_tick_ms, now))

    # ---- debates: one at a time ----

    async def _debate_worker(self) -> None:
        while True:
            symbol, interval = await self.queue.get()
            try:
                await self._debate(symbol, interval)
            except Exception as e:
                log.exception("debate pipeline failed for %s", symbol)
                self.db.log_event("pipeline_error", symbol, {"error": repr(e)}, self.now_ms())
            finally:
                self.queue.task_done()

    async def _debate(self, symbol: str, interval: str) -> None:
        cfg, db, st = self.cfg, self.db, self.states[symbol]
        try:
            f = await build_features(st, self.rest, prev_open_interest=self.last_oi.get(symbol),
                                     swing_lookback=cfg.trigger.swing_lookback)
        except Exception as e:
            log.exception("features failed for %s", symbol)
            db.log_event("features_error", symbol, {"error": repr(e)}, self.now_ms())
            return
        prev, self.prev_1h[symbol], self.last_oi[symbol] = self.prev_1h.get(symbol), f.tf[self.base], f.open_interest

        now = self.now_ms()
        n = db.count_debates_between(*day_bounds(now, cfg.tz))
        has_pos = any(p.symbol == symbol for p in self.broker.open_positions())
        stale = st.is_stale(now, cfg.market.stale_s)
        trigger = should_debate(symbol, interval, f, prev, cfg.trigger, has_pos, n, stale)
        if trigger is None:
            if stale:
                db.log_event("stale", symbol, {"interval": interval, "last_tick_ms": st.last_tick_ms}, now)
            elif n >= cfg.trigger.max_debates_per_day and should_debate(symbol, interval, f, prev, cfg.trigger,
                                                                        has_pos, 0, stale):
                db.log_event("debate_cap", symbol, {"interval": interval, "debates_today": n}, now)
            return

        text = render_features(f, tick_size=self.filters[symbol].tick_size)
        try:
            res = await run_debate(text, self.runner, cfg.debate, prompts=self.prompts)
        except Exception as e:
            log.exception("debate crashed for %s", symbol)
            res = DebateResult("failed", None, [], 0, 0.0, f"{type(e).__name__}: {e}")

        now, q = self.now_ms(), st.quote
        debate_id = db.insert_debate(
            symbol, now, trigger, text, res.transcript, dataclasses.asdict(res.decision) if res.decision else None,
            res.status, res.error, res.duration_ms, res.usage_usd, (q.bid + q.ask) / 2 if q else f.price,
            f.tf[self.base].atr14)
        if res.status != "ok":
            db.log_event("debate_failed", symbol, {"debate_id": debate_id, "error": res.error}, now)
            return

        self.ledger.rollover_if_needed(now)
        s = cfg.market.stale_s
        v = evaluate(res.decision, symbol=symbol, quote=q, atr_1h=f.tf[self.base].atr14, filters=self.filters[symbol],
                     open_positions=self.broker.open_positions(), ledger=self.ledger, balance=self.broker.balance(),
                     killed=self.killed, stale=st.is_stale(now, s) or st.quote_stale(now, s), cfg=cfg,
                     debate_id=debate_id)
        db.insert_risk_check(debate_id, v.ok, v.reason, dataclasses.asdict(v.intent) if v.intent else None, now)
        if not v.ok:
            return
        status = await self.approver.request(v.intent)
        if status != "approved":
            db.log_event("not_approved", symbol, {"debate_id": debate_id, "status": status}, self.now_ms())
            return
        db.upsert_position(await self.broker.open(v.intent, q, now_ms=q.ts))  # exchange clock, not local

    # ---- timers ----

    @staticmethod
    async def _every(period_s: float, fn) -> None:
        while True:
            try:
                await fn()
            except Exception:
                log.exception("%s failed", fn.__name__)
            await asyncio.sleep(period_s)

    async def _heartbeat(self) -> None:
        now = self.now_ms()
        last = {s: st.last_trade[1] if st.last_trade else 0 for s, st in self.states.items()}  # not markPrice ticks
        if all(now - max(t, self._started_ms) > DATA_STALL_S * 1000 for t in last.values()):
            if not self._stalled:
                self.db.log_event("data_stall", None, last, now)
            self._stalled = True
            return
        self._stalled = False
        self.db.log_event("heartbeat", None, None, now)

    async def _time_stops(self) -> None:
        now, s = self.now_ms(), self.cfg.market.stale_s
        quotes = {sym: st.quote for sym, st in self.states.items() if not st.quote_stale(now, s)}
        self._persist_closed(await self.broker.check_time_stops(now, quotes))

    async def _score(self) -> None:
        log.info("scoring: %s", await score_pending(self.db, self.rest, self.now_ms()))

    async def _minutely(self) -> None:
        pending, self._gap_retries = self._gap_retries, []
        for ev, retries in pending:
            await self._reconcile(ev, retries)
        now = self.now_ms()
        if self.ledger.rollover_if_needed(now):
            self.db.log_event("day_rollover", None, {"day_start_ms": self.ledger.day_start_ms}, now)
        # daily report for yesterday from 00:05 local; the file check makes restarts and missed runs safe
        today, _ = day_bounds(now, self.cfg.tz)
        if now >= today + 5 * MIN:
            start = day_bounds(today - 1, self.cfg.tz)[0]
            day = datetime.fromtimestamp(start / 1000, ZoneInfo(self.cfg.tz)).date()
            path = self.root / "reports" / f"report-{day}.html"
            if not path.exists():
                await write_report(self.db, self.rest, self.cfg, start, today, path)
                self.db.log_event("daily_report", None, {"path": str(path)}, now)
