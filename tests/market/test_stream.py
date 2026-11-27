import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from cdbot.config import MarketCfg
from cdbot.market.state import MarketState, Reconnected, Trade
from cdbot.market.stream import MarketStream
from cdbot.models import Candle

CFG = MarketCfg(stale_s=60, reconnect_hours=23, backfill_limit=500)
STREAMS = "streams=btcusdt@kline_1h/btcusdt@kline_4h/btcusdt@bookTicker/btcusdt@aggTrade/btcusdt@markPrice@1s"


def _trade(ts):
    return json.dumps({"stream": "btcusdt@aggTrade", "data": {"e": "aggTrade", "s": "BTCUSDT", "p": "100.0", "T": ts}})


class FakeRest:
    def __init__(self):
        self.calls = []

    async def klines(self, symbol, interval, limit=500, start_ms=None, end_ms=None):
        self.calls.append((symbol, interval, limit))
        return [Candle(0, 1.0, 2.0, 0.5, 1.5, 10.0, 3_599_999)]


class Recorder:
    def __init__(self):
        self.events = []
        self.sleeps = []
        self.raise_on = {}  # trade ts -> exception the handler raises after recording

    async def on_event(self, ev):
        self.events.append(ev)
        if isinstance(ev, Trade) and ev.ts in self.raise_on:
            raise self.raise_on[ev.ts]

    async def sleep(self, s):
        self.sleeps.append(s)


async def _until(pred, timeout=5):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def _run_against(handler, cfg=CFG, now_ms=lambda: 5000, rec=None):
    rest, rec = FakeRest(), rec or Recorder()
    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ms = MarketStream(["BTCUSDT"], {"BTCUSDT": MarketState("BTCUSDT")}, rest, rec.on_event, cfg,
                      url=f"ws://127.0.0.1:{port}/stream", now_ms=now_ms, sleep=rec.sleep)
    task = asyncio.create_task(ms.run())
    return task, server, rest, rec


async def _stop(task, server):
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    server.close()
    await server.wait_closed()


async def test_stream_reconnect_backfills_and_emits_gap():
    paths = []

    async def handler(ws):
        paths.append(ws.request.path)
        if len(paths) == 1:
            await ws.send(_trade(1000))
            await ws.close()  # drop mid-stream
        else:
            await ws.send(_trade(9000))
            await ws.wait_closed()

    task, server, rest, rec = await _run_against(handler)
    try:
        await _until(lambda: any(isinstance(e, Trade) and e.ts == 9000 for e in rec.events))
    finally:
        await _stop(task, server)
    assert paths[0] == "/stream?" + STREAMS
    expected_bf = [("BTCUSDT", "1h", 500), ("BTCUSDT", "4h", 500)]
    assert rest.calls == expected_bf * 2  # before first connect + after the reconnect
    assert [e for e in rec.events if isinstance(e, Reconnected)] == [Reconnected("BTCUSDT", 1000, 5000)]
    # Reconnected comes after the pre-drop trade and before any post-reconnect message
    assert [type(e).__name__ for e in rec.events] == ["Trade", "Reconnected", "Trade"]
    assert rec.sleeps == [1]


async def test_stream_proactive_reconnect_without_backoff():
    conns = []

    async def handler(ws):
        conns.append(1)
        await ws.wait_closed()

    task, server, rest, rec = await _run_against(handler, cfg=MarketCfg(60, 0.2 / 3600, 500))
    try:
        await _until(lambda: any(isinstance(e, Reconnected) for e in rec.events))
    finally:
        await _stop(task, server)
    assert len(conns) >= 2
    assert rec.sleeps == []
    assert len(rest.calls) >= 4


async def test_stream_backoff_doubles_to_60():
    rec = Recorder()

    class Stop(BaseException):
        pass

    async def sleep(s):
        rec.sleeps.append(s)
        if len(rec.sleeps) == 8:
            raise Stop

    def refuse(url):
        raise OSError("refused")

    ms = MarketStream(["BTCUSDT"], {"BTCUSDT": MarketState("BTCUSDT")}, FakeRest(), rec.on_event, CFG,
                      url="ws://unused", connect=refuse, sleep=sleep)
    with pytest.raises(BaseExceptionGroup) as ei:  # run() uses a TaskGroup
        await ms.run()
    assert ei.group_contains(Stop)
    assert rec.sleeps == [1, 2, 4, 8, 16, 32, 60, 60]


async def test_one_socket_failing_cancels_the_other():
    started, cancelled = asyncio.Event(), asyncio.Event()

    class HangingWS:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    class Broken:
        async def __aenter__(self):
            await started.wait()
            raise RuntimeError("boom")

        async def __aexit__(self, *exc):
            return False

    def connect(url):
        return HangingWS() if "/public/" in url else Broken()

    ms = MarketStream(["BTCUSDT"], {"BTCUSDT": MarketState("BTCUSDT")}, FakeRest(), Recorder().on_event, CFG,
                      connect=connect)  # no url: default two-socket mode
    with pytest.raises(ExceptionGroup) as ei:
        await asyncio.wait_for(ms.run(), 5)
    assert ei.group_contains(RuntimeError)
    assert cancelled.is_set()


async def _single_connection(frames):
    conns = []

    async def handler(ws):
        conns.append(1)
        for f in frames:
            await ws.send(f)
        await ws.wait_closed()

    return conns, handler


@pytest.mark.parametrize("exc", [OSError("handler"), TimeoutError("handler")])
async def test_on_event_errors_do_not_reconnect(exc):
    rec = Recorder()
    rec.raise_on = {1000: exc}
    conns, handler = await _single_connection([_trade(1000), _trade(2000)])
    task, server, rest, rec = await _run_against(handler, rec=rec)
    try:
        await _until(lambda: any(isinstance(e, Trade) and e.ts == 2000 for e in rec.events))
    finally:
        await _stop(task, server)
    assert [e.ts for e in rec.events] == [1000, 2000]  # no Reconnected
    assert (len(conns), len(rest.calls), rec.sleeps) == (1, 2, [])


async def test_bad_frames_are_skipped():
    conns, handler = await _single_connection(["not json", json.dumps({"unexpected": 1}), _trade(3000)])
    task, server, rest, rec = await _run_against(handler)
    try:
        await _until(lambda: rec.events)
    finally:
        await _stop(task, server)
    assert rec.events == [Trade("BTCUSDT", 100.0, 3000)]
    assert (len(conns), len(rest.calls), rec.sleeps) == (1, 2, [])


async def test_accept_then_close_grows_backoff():
    async def handler(ws):
        await ws.close()

    task, server, rest, rec = await _run_against(handler)
    try:
        await _until(lambda: len(rec.sleeps) >= 4)
    finally:
        await _stop(task, server)
    assert rec.sleeps[:4] == [1, 2, 4, 8]


@pytest.mark.live
async def test_live_default_endpoints_deliver_quotes_and_trades():
    import httpx

    from cdbot.market.rest import BinanceRest

    st, rec = MarketState("BTCUSDT"), Recorder()
    async with httpx.AsyncClient(timeout=10) as client:
        ms = MarketStream(["BTCUSDT"], {"BTCUSDT": st}, BinanceRest(client=client), rec.on_event, CFG)
        task = asyncio.create_task(ms.run())
        try:
            await _until(lambda: st.quote and st.last_trade and st.next_funding_ms, timeout=20)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert len(st.candles["1h"]) >= 499 and len(st.candles["4h"]) >= 499  # open candle dropped by REST client


async def test_per_message_errors_are_rate_limited(caplog):
    clock, rec = [0], Recorder()
    rec.raise_on = {t: ValueError("handler bug") for t in (1, 2, 3, 4)}
    ms = MarketStream(["BTCUSDT"], {"BTCUSDT": MarketState("BTCUSDT")}, FakeRest(), rec.on_event, CFG,
                      url="ws://unused", now_ms=lambda: clock[0])
    for t in (1, 2, 3):
        clock[0] = t * 1000
        await ms._handle(_trade(t))
    await ms._handle("not json")  # a different error type is logged on its own
    clock[0] = 61_000
    await ms._handle(_trade(4))
    logged = [r.getMessage() for r in caplog.records if r.exc_info]
    assert len(rec.events) == 4 and len(logged) == 3
    assert "suppressed" not in logged[0] and "2 similar suppressed" in logged[2]
