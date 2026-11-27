from dataclasses import dataclass


@dataclass(frozen=True)
class Candle:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float
    ts: int


@dataclass(frozen=True)
class SymbolFilters:
    symbol: str
    min_notional: float
    step_size: float
    tick_size: float


@dataclass(frozen=True)
class Decision:
    action: str
    confidence: float
    stop_loss: float | None
    take_profit: float | None
    horizon_hours: int
    key_reasons: list[str]
    invalidation: str


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    symbol: str
    side: str
    qty: float
    entry_est: float
    stop_loss: float
    take_profit: float
    horizon_hours: int
    worst_case: float
    debate_id: int


@dataclass
class Position:
    id: int
    symbol: str
    side: str
    qty: float
    entry_price: float
    stop_loss: float
    take_profit: float
    opened_at: int
    expires_at: int
    fees: float = 0.0
    funding: float = 0.0
    status: str = "open"
    exit_price: float | None = None
    closed_at: int | None = None
    close_reason: str | None = None
    pnl: float | None = None
    debate_id: int | None = None


@dataclass(frozen=True)
class RiskVerdict:
    ok: bool
    reason: str
    intent: OrderIntent | None = None
