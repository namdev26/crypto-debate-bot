import math
from dataclasses import dataclass
from decimal import Decimal

import pandas as pd

from cdbot.config import tf_ms
from cdbot.market.state import MarketState


def ema(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + gain / loss)  # loss == 0 -> inf -> exactly 100


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def macd(close: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    line = ema(close, 12) - ema(close, 26)
    signal = ema(line, 9)
    return line, signal, line - signal


@dataclass(frozen=True)
class TfFeatures:
    ema20: float | None
    ema50: float | None
    ema200: float | None
    rsi14: float | None
    macd: float | None
    macd_signal: float | None
    atr14: float | None
    vol_ratio: float | None
    swing_high: float | None
    swing_low: float | None
    close: float  # latest closed candle close; the trigger compares this, not the live quote


@dataclass(frozen=True)
class Features:
    symbol: str
    ts: int
    price: float
    tf: dict[str, TfFeatures]
    change_24h: float | None
    funding_rate: float
    next_funding_ms: int
    open_interest: float
    oi_change_pct: float | None
    book_imbalance: float
    spread_bps: float | None


def _last(s: pd.Series) -> float | None:
    v = float(s.iloc[-1])
    return None if math.isnan(v) else v


def _tf_features(candles, swing_lookback: int) -> TfFeatures:
    df = pd.DataFrame(candles, columns=["open_time", "open", "high", "low", "close", "volume", "close_time"])
    prev = df.iloc[-1 - swing_lookback : -1]  # previous N closed candles, excluding the latest
    vols = df["volume"].iloc[-21:-1]
    m, s, _ = macd(df["close"])
    return TfFeatures(
        ema20=_last(ema(df["close"], 20)),
        ema50=_last(ema(df["close"], 50)),
        ema200=_last(ema(df["close"], 200)) if len(df) >= 200 else None,
        rsi14=_last(rsi(df["close"])),
        macd=_last(m),
        macd_signal=_last(s),
        atr14=_last(atr(df)),
        vol_ratio=float(df["volume"].iloc[-1] / vols.mean()) if len(vols) and vols.mean() > 0 else None,
        swing_high=float(prev["high"].max()) if len(prev) else None,
        swing_low=float(prev["low"].min()) if len(prev) else None,
        close=float(df["close"].iloc[-1]),
    )


async def build_features(state: MarketState, rest, prev_open_interest: float | None = None,
                         swing_lookback: int = 20) -> Features:
    base = next(iter(state.candles))
    c1h = list(state.candles[base])  # base timeframe; read fresh: merge_backfill may replace the deque
    tf = {k: _tf_features(list(state.candles[k]), swing_lookback) for k in state.candles}
    per_day = 86_400_000 // tf_ms(base)
    q = state.quote
    price = (q.bid + q.ask) / 2 if q else c1h[-1].close
    oi = await rest.open_interest(state.symbol)
    bids, asks = await rest.depth(state.symbol, 5)
    bq, aq = sum(x[1] for x in bids), sum(x[1] for x in asks)
    funding, next_ms = state.funding_rate, state.next_funding_ms
    if not next_ms:  # stream hasn't delivered markPrice yet
        _, funding, next_ms = await rest.premium_index(state.symbol)
    return Features(
        symbol=state.symbol,
        ts=q.ts if q else c1h[-1].close_time,
        price=price,
        tf=tf,
        change_24h=(price / c1h[-per_day - 1].close - 1) * 100 if len(c1h) > per_day else None,
        funding_rate=funding,
        next_funding_ms=next_ms,
        open_interest=oi,
        oi_change_pct=(oi / prev_open_interest - 1) * 100 if prev_open_interest else None,
        book_imbalance=(bq - aq) / (bq + aq) if bq + aq else 0.0,
        spread_bps=(q.ask - q.bid) / price * 10000 if q else None,
    )


def _fmt(v: float | None, tick: float | None = None, nd: int = 4) -> str:
    if v is None:
        return "n/a"
    if tick:
        dec = max(0, -Decimal(str(tick)).as_tuple().exponent)
        return f"{round(v / tick) * tick:.{dec}f}"
    return f"{v:.{nd}f}"


def render_features(f: Features, tick_size: float | None = None) -> str:
    p = lambda v: _fmt(v, tick_size)  # noqa: E731
    lines = [
        f"symbol: {f.symbol}",
        f"price: {p(f.price)}",
        f"change_24h: {_fmt(f.change_24h, nd=2)}%",
        f"funding: rate={f.funding_rate * 100:.4f}% next_ms={f.next_funding_ms}",
        f"open_interest: {_fmt(f.open_interest, nd=2)} change={_fmt(f.oi_change_pct, nd=2)}%",
        f"book_imbalance(top5): {_fmt(f.book_imbalance, nd=3)}",
        f"spread_bps: {_fmt(f.spread_bps, nd=2)}",
    ]
    for k, t in f.tf.items():
        lines += [
            f"[{k}] ema20={p(t.ema20)} ema50={p(t.ema50)} ema200={p(t.ema200)}",
            f"[{k}] rsi14={_fmt(t.rsi14, nd=1)} macd={_fmt(t.macd)} signal={_fmt(t.macd_signal)} atr14={p(t.atr14)}",
            f"[{k}] vol_ratio={_fmt(t.vol_ratio, nd=2)} swing_high={p(t.swing_high)} swing_low={p(t.swing_low)} close={p(t.close)}",
        ]
    return "\n".join(lines)
