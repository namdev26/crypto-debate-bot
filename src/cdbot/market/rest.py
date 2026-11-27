import asyncio
import time
from collections.abc import Awaitable, Callable

import httpx

from cdbot.models import Candle, SymbolFilters

MAX_RETRIES = 3


class BinanceRest:
    def __init__(
        self,
        base_url: str = "https://fapi.binance.com",
        client: httpx.AsyncClient | None = None,
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=10)
        self._base = base_url
        self._now_ms = now_ms
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params):
        params = {k: v for k, v in params.items() if v is not None}
        for attempt in range(MAX_RETRIES + 1):
            r = await self._client.get(self._base + path, params=params)
            if r.status_code not in (429, 418) or attempt == MAX_RETRIES:
                r.raise_for_status()
                return r.json()
            await self._sleep(float(r.headers.get("Retry-After", 1)))

    async def _klines_raw(self, symbol, interval, limit, start_ms, end_ms):
        return await self._get(
            "/fapi/v1/klines", symbol=symbol, interval=interval, limit=limit, startTime=start_ms, endTime=end_ms
        )

    def _closed(self, raw) -> list[Candle]:
        now = self._now_ms()
        return [Candle(k[0], float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]), k[6]) for k in raw if k[6] < now]

    async def klines(self, symbol, interval, limit=500, start_ms=None, end_ms=None) -> list[Candle]:
        return self._closed(await self._klines_raw(symbol, interval, limit, start_ms, end_ms))

    async def klines_range(self, symbol, interval, start_ms, end_ms) -> list[Candle]:
        out: list[Candle] = []
        while True:
            raw = await self._klines_raw(symbol, interval, 1500, start_ms, end_ms)
            out += self._closed(raw)
            if len(raw) < 1500:
                return out
            start_ms = raw[-1][0] + 1

    async def exchange_filters(self, symbols) -> dict[str, SymbolFilters]:
        info = await self._get("/fapi/v1/exchangeInfo")
        out = {}
        for s in info["symbols"]:
            if s["symbol"] in symbols:
                f = {x["filterType"]: x for x in s["filters"]}
                out[s["symbol"]] = SymbolFilters(
                    s["symbol"],
                    float(f["MIN_NOTIONAL"]["notional"]),
                    float(f["LOT_SIZE"]["stepSize"]),
                    float(f["PRICE_FILTER"]["tickSize"]),
                )
        return out

    async def open_interest(self, symbol) -> float:
        return float((await self._get("/fapi/v1/openInterest", symbol=symbol))["openInterest"])

    async def depth(self, symbol, limit=5):
        d = await self._get("/fapi/v1/depth", symbol=symbol, limit=limit)
        return [(float(p), float(q)) for p, q in d["bids"]], [(float(p), float(q)) for p, q in d["asks"]]

    async def premium_index(self, symbol) -> tuple[float, float, int]:
        d = await self._get("/fapi/v1/premiumIndex", symbol=symbol)
        return float(d["markPrice"]), float(d["lastFundingRate"]), int(d["nextFundingTime"])
