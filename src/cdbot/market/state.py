from collections import deque
from dataclasses import dataclass, field

from cdbot.models import Candle, Quote


@dataclass(frozen=True)
class CandleClosed:
    symbol: str
    interval: str
    candle: Candle


@dataclass(frozen=True)
class Trade:
    symbol: str
    price: float
    ts: int
    prev_tick_ms: int = field(default=0, compare=False)  # previous trade ts on this symbol; 0 = none yet


@dataclass(frozen=True)
class QuoteUpdate:
    symbol: str
    quote: Quote


@dataclass(frozen=True)
class Funding:
    symbol: str
    rate: float
    mark: float
    ts: int


@dataclass(frozen=True)
class Reconnected:
    symbol: str
    gap_start_ms: int
    gap_end_ms: int


Event = CandleClosed | Trade | QuoteUpdate | Funding | Reconnected


class MarketState:
    def __init__(self, symbol: str, maxlen: int = 600, timeframes: tuple[str, str] = ("1h", "4h")):
        self.symbol = symbol
        self.candles: dict[str, deque[Candle]] = {k: deque(maxlen=maxlen) for k in timeframes}  # base first
        self.quote: Quote | None = None
        self.last_trade: tuple[float, int] | None = None
        self.mark = 0.0
        self.funding_rate = 0.0
        self.next_funding_ms = 0
        self.last_tick_ms = 0

    def apply_message(self, msg: dict) -> list[Event]:
        d = msg["data"]
        e = d["e"]
        if e != "bookTicker":  # staleness tracks the market socket (trades drive SL/TP), not quotes
            self.last_tick_ms = d["T"] if e == "aggTrade" else d["E"]
        if e == "kline":
            k = d["k"]
            dq = self.candles[k["i"]]
            if not k["x"] or (dq and dq[-1].open_time >= k["t"]):
                return []
            c = Candle(k["t"], float(k["o"]), float(k["h"]), float(k["l"]), float(k["c"]), float(k["v"]), k["T"])
            dq.append(c)
            return [CandleClosed(self.symbol, k["i"], c)]
        if e == "bookTicker":
            self.quote = Quote(float(d["b"]), float(d["a"]), d["T"])
            return [QuoteUpdate(self.symbol, self.quote)]
        if e == "aggTrade":
            prev = self.last_trade[1] if self.last_trade else 0  # markPrice ticks must not hide a trade-only silence
            self.last_trade = (float(d["p"]), d["T"])
            return [Trade(self.symbol, *self.last_trade, prev)]
        if e == "markPriceUpdate":
            out: list[Event] = []
            self.mark = float(d["p"])
            # settlement uses the rate quoted before the crossing, so emit before overwriting it;
            # requiring T to advance makes it fire once even if Binance updates T a few ticks late
            if self.next_funding_ms and d["E"] >= self.next_funding_ms and d["T"] > self.next_funding_ms:
                out.append(Funding(self.symbol, self.funding_rate, self.mark, self.next_funding_ms))
            self.funding_rate = float(d["r"])
            self.next_funding_ms = d["T"]
            return out
        return []

    def merge_backfill(self, interval: str, candles: list[Candle]) -> None:
        dq = self.candles[interval]
        merged = {c.open_time: c for c in [*dq, *candles]}  # REST candles win on duplicate open_time
        self.candles[interval] = deque(sorted(merged.values(), key=lambda c: c.open_time), maxlen=dq.maxlen)

    def is_stale(self, now_ms: int, stale_s: int) -> bool:
        return now_ms - (self.last_trade[1] if self.last_trade else 0) > stale_s * 1000  # trades drive SL/TP

    def quote_stale(self, now_ms: int, stale_s: int) -> bool:
        return self.quote is None or now_ms - self.quote.ts > stale_s * 1000
