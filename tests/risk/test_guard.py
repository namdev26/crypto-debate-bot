import pytest

from cdbot.config import Config, DebateCfg, MarketCfg, PaperCfg, RiskCfg, TriggerCfg
from cdbot.models import Decision, Position, Quote, SymbolFilters
from cdbot.risk.guard import evaluate, floor_to_step, worst_case
from cdbot.risk.ledger import DayLedger

TZ = "Asia/Ho_Chi_Minh"
T = 1_795_000_000_000
RISK = RiskCfg(loss_floor=-1.0, lock_threshold=1.0, lock_ratio=0.10, lock_step=1.0, safety_factor=0.85,
               risk_per_trade=0.40, sl_atr_min=0.3, sl_atr_max=3.0, min_rr=1.2, max_positions=2, max_leverage=3)
PAPER = PaperCfg(initial_balance=100.0, taker_fee=0.0005, maker_fee=0.0002, slippage=0.0002)
CFG = Config(symbols=["ETHUSDT", "BTCUSDT"], paper=PAPER, risk=RISK,
             trigger=TriggerCfg(30, 70, 2.0, 20, 6), debate=DebateCfg("m", "f", "high", 2, 60, 1),
             market=MarketCfg(30, 20, 500), tz=TZ, db_path=":memory:", mode="paper")
ETH = SymbolFilters("ETHUSDT", 20.0, 0.001, 0.01)
BTC = SymbolFilters("BTCUSDT", 50.0, 0.001, 0.1)


def q_for_entry(entry, side="long"):
    if side == "long":
        return Quote(bid=entry, ask=entry / 1.0002, ts=T)
    return Quote(bid=entry / 0.9998, ask=entry, ts=T)


def dec(action="long", sl=2970, tp=3045, conf=0.7, hours=6):
    return Decision(action, conf, sl, tp, hours, ["r"], "inv")


@pytest.fixture
def ledger():
    led = DayLedger(RISK, TZ)
    led.rollover_if_needed(T)
    return led


def run(ledger, decision=None, quote=None, atr=40, filters=ETH, symbol="ETHUSDT", opens=(), balance=100.0,
        killed=False, stale=False):
    return evaluate(decision or dec(), symbol=symbol, quote=quote or q_for_entry(3000.0), atr_1h=atr,
                    filters=filters, open_positions=list(opens), ledger=ledger, balance=balance,
                    killed=killed, stale=stale, cfg=CFG, debate_id=7)


def pos(symbol="BTCUSDT", qty=0.011, entry=3000.0, sl=2970.0):
    return Position(1, symbol, "long", qty, entry, sl, 3045.0, 0, 1)


def test_floor_to_step():
    assert floor_to_step(0.011703, 0.001) == 0.011
    assert floor_to_step(0.011, 0.001) == 0.011


def test_eth_long_sized(ledger):
    v = run(ledger)
    assert v.ok and v.reason == "ok"
    i = v.intent
    assert i.qty == pytest.approx(0.011) and i.entry_est == pytest.approx(3000.0)
    assert i.worst_case == pytest.approx(0.011 * (30 + 3000 * 0.0007 + 2970 * 0.0007))
    assert i.worst_case == pytest.approx(0.375969)
    assert (i.symbol, i.side, i.stop_loss, i.take_profit, i.horizon_hours, i.debate_id) == \
        ("ETHUSDT", "long", 2970.0, 3045.0, 6, 7)
    assert isinstance(i.stop_loss, float) and isinstance(i.take_profit, float)
    assert len(i.intent_id) == 32 and run(ledger).intent.intent_id != i.intent_id


def test_btc_wide_sl_below_min(ledger):
    v = run(ledger, dec(sl=61000, tp=62300), q_for_entry(61500.0), atr=450, filters=BTC, symbol="BTCUSDT")
    assert v.reason == "size_below_min"


def test_budget_limits_risk(ledger):
    ledger.on_close(-0.6, T)
    assert run(ledger).intent.qty == pytest.approx(0.009)


def test_open_positions_consume_budget(ledger):
    p = pos()
    assert worst_case(p.qty, p.entry_price, p.stop_loss, PAPER) == pytest.approx(0.375969)
    v = run(ledger, opens=[p])  # 0.85 - 0.376 = 0.474 > 0.40
    assert v.ok and v.intent.qty == pytest.approx(0.011)


def test_open_positions_shrink_budget(ledger):
    ledger.on_close(-0.2, T)  # budget 0.68 - 0.376 = 0.304 -> floor(0.304/34.179) = 0.008
    assert run(ledger, opens=[pos()]).intent.qty == pytest.approx(0.008)


def test_accrued_funding_cost_consumes_budget(ledger):
    paid, received = pos(), pos()
    paid.funding, received.funding = -0.2, 5.0
    assert run(ledger, opens=[paid]).intent.qty == pytest.approx(0.008)  # 0.85 - 0.376 - 0.2 = 0.274
    assert run(ledger, opens=[received]).intent.qty == pytest.approx(0.011)  # funding received is not budget


def test_no_budget_when_exhausted(ledger):
    assert run(ledger, opens=[pos(qty=0.03)]).reason == "no_budget"  # open worst case 1.03 > 0.85
    ledger.on_close(-1.0, T)
    assert run(ledger).reason == "no_budget"


def test_tiny_budget_below_min(ledger):
    ledger.on_close(-0.95, T)
    assert run(ledger).reason == "size_below_min"


@pytest.mark.parametrize("kw,reason", [
    (dict(sl=3010), "bad_sl_side"),
    (dict(tp=2990), "bad_sl_side"),
    (dict(sl=None), "bad_decision"),
    (dict(tp=None), "bad_decision"),
    (dict(sl="abc"), "bad_decision"),
    (dict(hours=48), "bad_decision"),
    (dict(hours=0), "bad_decision"),
    (dict(conf=1.4), "bad_decision"),
    (dict(conf=-0.1), "bad_decision"),
    (dict(sl=2600, tp=3500), "sl_too_wide"),
])
def test_rejects_malformed_decisions(ledger, kw, reason):
    assert run(ledger, dec(**kw)).reason == reason


def test_flat_and_unknown_action(ledger):
    assert run(ledger, dec("flat")).reason == "flat"
    assert run(ledger, dec("hold")).reason == "bad_decision"


def test_sl_atr_bounds(ledger):
    assert run(ledger, dec(sl=3000 - 0.29 * 40, tp=3045)).reason == "sl_too_tight"
    assert run(ledger, dec(sl=3000 - 0.3 * 40, tp=3045)).reason != "sl_too_tight"
    assert run(ledger, dec(sl=3000 - 3.0 * 40, tp=3300)).reason != "sl_too_wide"


def test_rr_boundary(ledger):
    assert run(ledger, dec(sl=2970, tp=3000 + 30 * 1.19)).reason == "rr_too_low"
    assert run(ledger, dec(sl=2970, tp=3000 + 30 * 1.2)).ok


def test_short_mirror(ledger):
    q = q_for_entry(3000.0, "short")
    v = run(ledger, dec("short", sl=3030, tp=2955), q)
    assert v.ok and v.intent.side == "short" and v.intent.entry_est == pytest.approx(3000.0)
    assert v.intent.qty == pytest.approx(0.011)
    assert run(ledger, dec("short", sl=2970, tp=2955), q).reason == "bad_sl_side"
    assert run(ledger, dec("short", sl=3030, tp=3045), q).reason == "bad_sl_side"


def test_kill_and_stale(ledger):
    assert run(ledger, killed=True, stale=True).reason == "killed"
    assert run(ledger, stale=True).reason == "stale"
    assert run(ledger, dec("flat"), killed=True).reason == "flat"


def test_position_limits(ledger):
    assert run(ledger, opens=[pos("BTCUSDT"), pos("SOLUSDT")]).reason == "max_positions"
    assert run(ledger, opens=[pos("ETHUSDT")]).reason == "symbol_has_position"


def test_leverage_exceeded(ledger):
    assert run(ledger, balance=10.0).reason == "leverage_exceeded"  # notional 33 / 10 = 3.3 > 3
    assert run(ledger, balance=11.0).ok  # exactly 3.0
    assert run(ledger, balance=0.0).reason == "leverage_exceeded"
    # open margin 3000*0.011/3 = 11 eats the whole free balance
    assert run(ledger, opens=[pos()], balance=11.0).reason == "leverage_exceeded"


@pytest.mark.parametrize("kw", [
    dict(atr=None), dict(atr=float("nan")), dict(atr=0), dict(atr=float("inf")),
    dict(quote=Quote(0.0, 3000.0, T)), dict(quote=Quote(3000.0, float("inf"), T)),
    dict(quote=Quote(float("nan"), 3000.0, T)), dict(balance=float("nan")),
])
def test_bad_market_data(ledger, kw):
    assert run(ledger, **kw).reason == "bad_market_data"


def test_bad_market_data_order(ledger):
    assert run(ledger, atr=None, stale=True).reason == "stale"
    assert run(ledger, atr=None, opens=[pos("BTCUSDT"), pos("SOLUSDT")]).reason == "bad_market_data"


def test_nan_open_position_fails_closed(ledger):
    assert run(ledger, opens=[pos(entry=float("nan"))]).reason == "no_budget"
