import asyncio
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable

import httpx
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from cdbot.config import MarketCfg
from cdbot.market.rest import BinanceRest
from cdbot.market.state import Event, MarketState, Reconnected

log = logging.getLogger(__name__)

def _market_kinds(timeframes) -> tuple[str, ...]:
    return (*(f"kline_{t}" for t in timeframes), "aggTrade", "markPrice@1s")


def _all_kinds(timeframes) -> tuple[str, ...]:
    m = _market_kinds(timeframes)
    return (*m[:-2], "bookTicker", *m[-2:])


KINDS = _all_kinds(("1h", "4h"))


def _endpoints(timeframes):
    # Binance split USDT-M streams (verified live 2026-11-27): the legacy /stream path now delivers only
    # bookTicker, /public serves bookTicker, /market serves kline/aggTrade/markPrice. Hence two sockets.
    return (("wss://fstream.binance.com/public/stream", ("bookTicker",)),
            ("wss://fstream.binance.com/market/stream", _market_kinds(timeframes)))


ENDPOINTS = _endpoints(("1h", "4h"))
MAX_BACKOFF_S = 60
ERROR_LOG_EVERY_MS = 60_000  # a bug hit by every message must not flood the log


class MarketStream:
    def __init__(
        self,
        symbols: list[str],
        states: dict[str, MarketState],
        rest: BinanceRest,
        on_event: Callable[[Event], Awaitable],
        cfg: MarketCfg,
        url: str | None = None,
        connect=ws_connect,
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.symbols = symbols
        self.states = states
        self.rest = rest
        self.on_event = on_event
        self.cfg = cfg
        self._endpoints = ((url, _all_kinds(cfg.timeframes)),) if url else _endpoints(cfg.timeframes)
        self._connect = connect
        self._now_ms = now_ms
        self._sleep = sleep
        self._errors: dict[tuple, tuple[int, int]] = {}  # (where, error type) -> (last logged ms, suppressed)

    async def backfill(self) -> None:
        for s in self.symbols:
            for interval in self.cfg.timeframes:
                self.states[s].merge_backfill(interval, await self.rest.klines(s, interval, limit=self.cfg.backfill_limit))

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tg:  # one socket loop dying cancels the others
            for url, kinds in self._endpoints:
                tg.create_task(self._run_endpoint(url, kinds))

    def _log_error(self, msg: str, arg) -> None:
        """log.exception, at most once per (call site, error type) per minute; reports how many were skipped."""
        key, now = (msg, type(sys.exc_info()[1])), self._now_ms()
        last, skipped = self._errors.get(key, (None, 0))
        if last is not None and now - last < ERROR_LOG_EVERY_MS:
            self._errors[key] = (last, skipped + 1)
            return
        self._errors[key] = (now, 0)
        log.exception(msg + (f" ({skipped} similar suppressed)" if skipped else ""), arg)

    async def _emit(self, ev: Event) -> None:
        try:
            await self.on_event(ev)
        except Exception:  # a handler bug must not look like a socket failure
            self._log_error("on_event failed for %r", ev)

    async def _handle(self, raw) -> None:
        try:
            msg = json.loads(raw)
            events = self.states[msg["data"]["s"]].apply_message(msg)
        except Exception:
            self._log_error("skipping bad message: %.200r", raw)
            return
        for ev in events:
            await self._emit(ev)

    async def _run_endpoint(self, base: str, kinds: tuple[str, ...]) -> None:
        url = base + "?streams=" + "/".join(f"{s.lower()}@{k}" for s in self.symbols for k in kinds)
        owns_gap = "aggTrade" in kinds  # only the kline/trade socket backfills and reports gaps
        connected, gap_start, delay = False, None, 1
        while True:
            proactive = False
            try:
                if owns_gap and not connected:  # before the very first connect
                    await self.backfill()
                async with self._connect(url) as ws:
                    if owns_gap and connected:
                        await self.backfill()
                        gap_end = self._now_ms()
                        for s in self.symbols:
                            await self._emit(Reconnected(s, gap_start[s], gap_end))
                    connected, gap_start = True, None
                    try:
                        async with asyncio.timeout(self.cfg.reconnect_hours * 3600) as cm:
                            async for raw in ws:
                                delay = 1  # reset only once the connection proves it delivers data
                                await self._handle(raw)
                    except TimeoutError:
                        if not cm.expired():
                            raise
                        proactive = True
                        log.info("proactive reconnect after %sh: %s", self.cfg.reconnect_hours, base)
                if not proactive:
                    log.warning("stream closed by server: %s", base)
            except (OSError, WebSocketException, httpx.HTTPError) as e:
                log.warning("stream error on %s: %r", base, e)
            if owns_gap and connected and gap_start is None:  # keep the first value across failed retries
                gap_start = self._gap_start()
            if not proactive:
                await self._sleep(delay)
                delay = min(delay * 2, MAX_BACKOFF_S)

    def _gap_start(self) -> dict[str, int]:
        now = self._now_ms()
        return {s: self.states[s].last_tick_ms or now for s in self.symbols}
