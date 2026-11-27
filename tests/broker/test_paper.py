import pytest

from cdbot.approval.base import AutoApprover
from cdbot.broker.paper import PaperBroker
from cdbot.config import PaperCfg
from cdbot.models import Candle, OrderIntent, Quote

H = 3_600_000
T0 = 1_000_000_000
CFG = PaperCfg(initial_balance=100.0, taker_fee=0.0005, maker_fee=0.0002, slippage=0.0002)


def _intent(side="long", sl=2970.0, tp=3045.0, horizon=4):
    return OrderIntent("i1", "ETHUSDT", side, 0.011, 3000.0, sl, tp, horizon, 0.4, 7)


def _candle(o, h, l, t=T0 + 60_000):
    return Candle(t, o, h, l, o, 1.0, t + 59_999)


async def _open(side="long", **kw):
    b = PaperBroker(CFG, 100.0)
    p = await b.open(_intent(side, **kw), Quote(2999.0, 3000.0, T0), T0)
    return b, p


async def test_open_long_and_short():
    b, p = await _open()
    assert p.id == 0 and p.debate_id == 7 and p.opened_at == T0 and p.expires_at == T0 + 4 * H
    assert p.entry_price == pytest.approx(3000.6)
    assert p.fees == pytest.approx(0.011 * 3000.6 * 0.0005)
    _, s = await _open("short", sl=3030.0, tp=2955.0)
    assert s.entry_price == pytest.approx(2999.0 * 0.9998)


async def test_long_sl_fill():
    b, p = await _open()
    assert await b.on_trade("ETHUSDT", 2970.1, T0 + 1) == []
    closed = await b.on_trade("ETHUSDT", 2969.5, T0 + 2)
    assert closed == [p] and p.status == "closed" and p.closed_at == T0 + 2
    assert p.exit_price == pytest.approx(2969.5 * 0.9998)
    assert round(p.pnl, 5) == -0.38147 and p.close_reason == "sl"
    assert await b.on_trade("ETHUSDT", 2000.0, T0 + 3) == []  # already closed


async def test_sl_fill_gaps_through_to_trade_price_not_sl():
    b, p = await _open()
    await b.on_trade("ETHUSDT", 2950.0, T0 + 2)
    assert p.exit_price == pytest.approx(2950.0 * 0.9998)


async def test_tp_requires_trade_through():
    b, p = await _open()
    assert await b.on_trade("ETHUSDT", 3045.0, T0 + 1) == []
    assert p.status == "open"
    closed = await b.on_trade("ETHUSDT", 3045.1, T0 + 2)
    assert closed == [p] and p.exit_price == 3045.0
    assert round(p.pnl, 4) == 0.4652 and p.close_reason == "tp"


async def test_other_symbol_ignored():
    b, p = await _open()
    assert await b.on_trade("BTCUSDT", 1.0, T0 + 1) == []


async def test_short_sl_and_tp_mirror():
    b, p = await _open("short", sl=3030.0, tp=2955.0)
    assert await b.on_trade("ETHUSDT", 2955.0, T0 + 1) == []  # not strictly through
    await b.on_trade("ETHUSDT", 3031.0, T0 + 2)
    assert p.close_reason == "sl" and p.exit_price == pytest.approx(3031.0 * 1.0002)
    entry = 2999.0 * 0.9998
    fees = 0.011 * entry * 0.0005 + 0.011 * p.exit_price * 0.0005
    assert p.pnl == pytest.approx(0.011 * (entry - p.exit_price) - fees)

    b, p = await _open("short", sl=3030.0, tp=2955.0)
    await b.on_trade("ETHUSDT", 2954.9, T0 + 2)
    assert p.close_reason == "tp" and p.exit_price == 2955.0
    fees = 0.011 * entry * 0.0005 + 0.011 * 2955.0 * 0.0002
    assert p.pnl == pytest.approx(0.011 * (entry - 2955.0) - fees)


async def test_funding_long_pays_short_receives():
    b, p = await _open()
    await b.on_funding("ETHUSDT", 0.0001, 3000.0, T0 + 1)
    assert p.funding == pytest.approx(-0.0033)
    await b.on_funding("BTCUSDT", 0.0001, 3000.0, T0 + 1)  # other symbol
    assert p.funding == pytest.approx(-0.0033)
    b2 = PaperBroker(CFG, 100.0)
    s = await b2.open(_intent("short", sl=3030.0, tp=2955.0), Quote(2999.0, 3000.0, T0), T0)
    await b2.on_funding("ETHUSDT", 0.0001, 3000.0, T0 + 1)
    assert s.funding == pytest.approx(0.0033)


async def test_funding_included_in_pnl():
    b, p = await _open()
    await b.on_funding("ETHUSDT", 0.0001, 3000.0, T0 + 1)
    await b.on_trade("ETHUSDT", 3045.1, T0 + 2)
    assert round(p.pnl, 4) == round(0.4652 - 0.0033, 4)


async def test_funding_not_applied_to_closed_position():
    b, p = await _open()
    await b.on_trade("ETHUSDT", 3045.1, T0 + 2)
    await b.on_funding("ETHUSDT", 0.0001, 3000.0, T0 + 3)
    assert p.funding == 0.0


async def test_funding_not_applied_to_position_opened_after_settlement():
    b, p = await _open()  # opened at T0
    await b.on_funding("ETHUSDT", 0.0001, 3000.0, T0 - 1)  # settlement time before the open (late event)
    assert p.funding == 0.0
    await b.on_funding("ETHUSDT", 0.0001, 3000.0, T0)  # held at the settlement instant: pays
    assert p.funding == pytest.approx(-0.0033)


async def test_time_stop():
    b, p = await _open()
    q = {"ETHUSDT": Quote(3010.0, 3011.0, T0 + 4 * H)}
    assert await b.check_time_stops(T0 + 4 * H - 1, q) == []
    closed = await b.check_time_stops(T0 + 4 * H, q)
    assert closed == [p] and p.close_reason == "time" and p.closed_at == T0 + 4 * H
    assert p.exit_price == pytest.approx(3010.0 * 0.9998)
    fees = 0.011 * 3000.6 * 0.0005 + 0.011 * p.exit_price * 0.0005
    assert p.pnl == pytest.approx(0.011 * (p.exit_price - 3000.6) - fees)


async def test_time_stop_short_and_missing_quote():
    b, p = await _open("short", sl=3030.0, tp=2955.0)
    assert await b.check_time_stops(T0 + 5 * H, {}) == []  # no quote: stays open
    await b.check_time_stops(T0 + 5 * H, {"ETHUSDT": Quote(3010.0, 3011.0, T0)})
    assert p.exit_price == pytest.approx(3011.0 * 1.0002)


async def test_gap_reconcile_both_hit_is_sl():
    b, p = await _open()
    c = _candle(3000.0, 3050.0, 2960.0)
    closed = await b.reconcile_gap("ETHUSDT", [c])
    assert closed == [p] and p.close_reason == "sl"
    assert p.exit_price == pytest.approx(2970.0 * 0.9998) and p.closed_at == c.close_time


async def test_gap_reconcile_gap_open_past_sl():
    b, p = await _open()
    await b.reconcile_gap("ETHUSDT", [_candle(2950.0, 2990.0, 2940.0)])
    assert p.close_reason == "sl" and p.exit_price == pytest.approx(2950.0 * 0.9998)


async def test_gap_reconcile_tp_and_strictness_and_old_candles():
    b, p = await _open()
    assert await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3045.0, 2990.0)]) == []
    assert await b.reconcile_gap("ETHUSDT", [_candle(2900.0, 2900.0, 2900.0, t=T0 - 60_000)]) == []
    await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3045.1, 2990.0)])
    assert p.close_reason == "tp" and p.exit_price == 3045.0


async def test_gap_reconcile_short_mirror():
    b, p = await _open("short", sl=3030.0, tp=2955.0)
    await b.reconcile_gap("ETHUSDT", [_candle(3040.0, 3050.0, 3035.0)])
    assert p.close_reason == "sl" and p.exit_price == pytest.approx(3040.0 * 1.0002)
    b, p = await _open("short", sl=3030.0, tp=2955.0)
    await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3035.0, 2940.0)])
    assert p.close_reason == "sl" and p.exit_price == pytest.approx(3030.0 * 1.0002)
    b, p = await _open("short", sl=3030.0, tp=2955.0)
    await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3010.0, 2954.0)])
    assert p.close_reason == "tp" and p.exit_price == 2955.0


async def test_gap_reconcile_entry_minute_checks_sl_only():
    # opened mid-candle: its high may print before the entry, so TP is ignored; its low may print after, so SL counts
    b, p = await _open()
    entry_minute = T0 - 30_000
    assert await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3050.0, 2990.0, t=entry_minute)]) == []
    closed = await b.reconcile_gap("ETHUSDT", [_candle(2960.0, 3000.0, 2960.0, t=entry_minute)])
    # open 2960 is below SL but printed before the entry: no gap-open fill, SL itself + slippage
    assert closed == [p] and p.close_reason == "sl" and p.exit_price == pytest.approx(2970.0 * 0.9998)
    assert p.closed_at == entry_minute + 59_999


async def test_gap_reconcile_entry_minute_short_sl():
    b, p = await _open("short", sl=3030.0, tp=2955.0)
    entry_minute = T0 - 1
    assert await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3020.0, 2900.0, t=entry_minute)]) == []  # TP ignored
    await b.reconcile_gap("ETHUSDT", [_candle(3000.0, 3031.0, 2990.0, t=entry_minute)])
    assert p.close_reason == "sl" and p.exit_price == pytest.approx(3030.0 * 1.0002)


async def test_gap_reconcile_closes_at_expiry():
    b, p = await _open()  # expires T0 + 4h
    quiet = _candle(3000.0, 3001.0, 2999.0, t=T0 + 4 * H - 60_000)
    after = _candle(3010.0, 3050.0, 2900.0, t=T0 + 4 * H)  # would hit SL and TP, but the position expired first
    closed = await b.reconcile_gap("ETHUSDT", [quiet, after])
    assert closed == [p] and p.close_reason == "time" and p.closed_at == p.expires_at
    assert p.exit_price == pytest.approx(3010.0 * 0.9998)
    fees = 0.011 * 3000.6 * 0.0005 + 0.011 * p.exit_price * 0.0005
    assert p.pnl == pytest.approx(0.011 * (p.exit_price - 3000.6) - fees)
    b, s = await _open("short", sl=3030.0, tp=2955.0)
    await b.reconcile_gap("ETHUSDT", [_candle(3010.0, 3011.0, 3009.0, t=T0 + 5 * H)])
    assert s.close_reason == "time" and s.exit_price == pytest.approx(3010.0 * 1.0002)


async def test_balance_tracks_pnl_and_load():
    b, p = await _open()
    assert b.balance() == 100.0
    await b.on_trade("ETHUSDT", 3045.1, T0 + 2)
    assert b.balance() == pytest.approx(100.0 + p.pnl)
    b2 = PaperBroker(CFG, 50.0)
    open_p = (await _open())[1]
    b2.load([open_p])
    assert b2.balance() == 50.0
    await b2.on_trade("ETHUSDT", 2969.5, T0 + 2)  # loaded position is tracked
    assert open_p.status == "closed" and b2.balance() == pytest.approx(50.0 + open_p.pnl)


async def test_auto_approver():
    assert await AutoApprover().request(_intent()) == "approved"
