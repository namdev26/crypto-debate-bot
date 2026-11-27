from dataclasses import dataclass, field
import yaml


@dataclass(frozen=True)
class PaperCfg:
    initial_balance: float
    taker_fee: float
    maker_fee: float
    slippage: float


@dataclass(frozen=True)
class RiskCfg:
    loss_floor: float
    lock_threshold: float
    lock_ratio: float
    lock_step: float
    safety_factor: float
    risk_per_trade: float
    sl_atr_min: float
    sl_atr_max: float
    min_rr: float
    max_positions: int
    max_leverage: float
    min_confidence: float
    min_edge_r: float


@dataclass(frozen=True)
class TriggerCfg:
    rsi_low: float
    rsi_high: float
    vol_mult: float
    swing_lookback: int
    max_debates_per_day: int
    scheduled: bool = True  # debate every close of the higher timeframe, signal or not


@dataclass(frozen=True)
class DebateCfg:
    model: str
    fallback_model: str
    effort: str
    rounds: int
    timeout_s: int
    retries: int
    role_models: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MarketCfg:
    stale_s: int
    reconnect_hours: int
    backfill_limit: int
    timeframes: tuple[str, str] = ("1h", "4h")  # (base, higher): triggers and SL sizing use base


def tf_ms(interval: str) -> int:
    return int(interval[:-1]) * {"m": 60_000, "h": 3_600_000}[interval[-1]]


@dataclass(frozen=True)
class Config:
    symbols: list[str]
    paper: PaperCfg
    risk: RiskCfg
    trigger: TriggerCfg
    debate: DebateCfg
    market: MarketCfg
    tz: str
    db_path: str
    mode: str


def load_config(path: str = "config.yaml") -> Config:
    with open(path, encoding="utf-8") as f:
        d = yaml.safe_load(f)
    if d["mode"] not in ("paper", "live"):
        raise ValueError(f"mode must be 'paper' or 'live', got {d['mode']!r}")
    r = d["risk"]
    if r["max_positions"] * r["risk_per_trade"] > -r["loss_floor"] * r["safety_factor"] + 1e-9:
        raise ValueError("risk: max_positions x risk_per_trade must not exceed -loss_floor x safety_factor")
    if not 0 < r["min_confidence"] < 1:
        raise ValueError("risk: min_confidence must be in (0, 1)")
    if r["min_edge_r"] < 0:
        raise ValueError("risk: min_edge_r must be >= 0")
    m = dict(d["market"])
    if "timeframes" in m:
        tfs = m["timeframes"] = tuple(m["timeframes"])
        if len(tfs) != 2 or tf_ms(tfs[1]) <= tf_ms(tfs[0]) or tf_ms(tfs[1]) % tf_ms(tfs[0]):
            raise ValueError("market: timeframes must be [base, higher] with higher a multiple of base")
    return Config(
        symbols=list(d["symbols"]),
        paper=PaperCfg(**d["paper"]),
        risk=RiskCfg(**d["risk"]),
        trigger=TriggerCfg(**d["trigger"]),
        debate=DebateCfg(**d["debate"]),
        market=MarketCfg(**m),
        tz=d["tz"],
        db_path=d["db_path"],
        mode=d["mode"],
    )
