import math
import uuid
from decimal import Decimal, ROUND_FLOOR

from cdbot.config import Config, PaperCfg
from cdbot.models import Decision, OrderIntent, Position, Quote, RiskVerdict, SymbolFilters
from cdbot.risk.ledger import DayLedger

_TOL = 1e-9  # relative slack so values exactly on a boundary pass despite float noise


def _per_unit(entry: float, sl: float, fees: PaperCfg) -> float:
    rate = fees.taker_fee + fees.slippage
    return abs(entry - sl) + entry * rate + sl * rate


def worst_case(qty: float, entry: float, sl: float, fees: PaperCfg) -> float:
    return qty * _per_unit(entry, sl, fees)


def floor_to_step(x: float, step: float) -> float:
    s = Decimal(str(step))
    return float((Decimal(str(x)) / s).to_integral_value(ROUND_FLOOR) * s)


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _no(reason: str) -> RiskVerdict:
    return RiskVerdict(False, reason)


def evaluate(decision: Decision, *, symbol: str, quote: Quote, atr_1h: float, filters: SymbolFilters,
             open_positions: list[Position], ledger: DayLedger, balance: float, killed: bool, stale: bool,
             cfg: Config, debate_id: int) -> RiskVerdict:
    r, fees = cfg.risk, cfg.paper
    if decision.action == "flat":
        return _no("flat")
    if killed:
        return _no("killed")
    if stale:
        return _no("stale")
    px = (_num(atr_1h), _num(quote.bid), _num(quote.ask), _num(balance))
    if None in px or px[0] <= 0 or px[1] <= 0 or px[2] <= 0:
        return _no("bad_market_data")
    if len(open_positions) >= r.max_positions:
        return _no("max_positions")
    if any(p.symbol == symbol for p in open_positions):
        return _no("symbol_has_position")

    sl, tp = _num(decision.stop_loss), _num(decision.take_profit)
    conf, hours = _num(decision.confidence), _num(decision.horizon_hours)
    if (decision.action not in ("long", "short") or sl is None or tp is None or conf is None or hours is None
            or not 0 <= conf <= 1 or not 1 <= hours <= 24):
        return _no("bad_decision")

    side = decision.action
    entry = quote.ask * (1 + fees.slippage) if side == "long" else quote.bid * (1 - fees.slippage)
    if not (sl < entry < tp if side == "long" else tp < entry < sl):
        return _no("bad_sl_side")

    dist = abs(entry - sl)
    if dist < r.sl_atr_min * atr_1h * (1 - _TOL):
        return _no("sl_too_tight")
    if dist > r.sl_atr_max * atr_1h * (1 + _TOL):
        return _no("sl_too_wide")
    if abs(tp - entry) / dist < r.min_rr * (1 - _TOL):
        return _no("rr_too_low")
    if conf < r.min_confidence * (1 - _TOL):
        return _no("low_confidence")
    # edge in R after fees: p*(RR - cost_r) - (1-p)*(1 + cost_r), cost_r = fees on entry+SL+TP legs / SL distance
    rate = fees.taker_fee + fees.slippage
    cost_r = (entry + sl + tp) * rate / dist
    if conf * (abs(tp - entry) / dist - cost_r) - (1 - conf) * (1 + cost_r) < r.min_edge_r - _TOL:
        return _no("low_edge")

    # accrued funding paid is already lost if the position stops out; funding received is not counted as budget
    available = ledger.budget() - sum(worst_case(p.qty, p.entry_price, p.stop_loss, fees) - min(0.0, p.funding)
                                      for p in open_positions)
    if not available > 0:  # `not >` so NaN fails closed
        return _no("no_budget")
    qty = floor_to_step(min(r.risk_per_trade, available) / _per_unit(entry, sl, fees), filters.step_size)
    if qty == 0 or qty * entry < filters.min_notional:
        return _no("size_below_min")

    free = balance - sum(p.entry_price * p.qty / r.max_leverage for p in open_positions)
    if not free > 0 or qty * entry / free > r.max_leverage:
        return _no("leverage_exceeded")

    intent = OrderIntent(uuid.uuid4().hex, symbol, side, qty, entry, sl, tp, int(hours),
                         worst_case(qty, entry, sl, fees), debate_id)
    return RiskVerdict(True, "ok", intent)
