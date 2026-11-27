from cdbot.config import TriggerCfg
from cdbot.features import Features, TfFeatures
from cdbot.trigger import should_debate

CFG = TriggerCfg(rsi_low=30, rsi_high=70, vol_mult=2.0, swing_lookback=20, max_debates_per_day=40)


def _tf(**kw):
    d = dict(ema20=100.0, ema50=99.0, ema200=90.0, rsi14=50.0, macd=0.0, macd_signal=0.0, atr14=2.0,
             vol_ratio=1.0, swing_high=110.0, swing_low=90.0, close=100.0)
    return TfFeatures(**{**d, **kw})


def _f(price=100.0, **kw):
    return Features("BTCUSDT", 0, price, {"1h": _tf(**kw), "4h": _tf()}, 0.0, 0.0001, 0, 1.0, None, 0.0, 1.0)


def _go(f, interval="1h", prev=None, pos=False, n=0, stale=False):
    return should_debate("BTCUSDT", interval, f, prev, CFG, pos, n, stale)


def test_4h_always():
    assert _go(_f(), "4h") == "4h"


def test_1h_no_setup_none():
    assert _go(_f(), prev=_tf()) is None


def test_1h_rsi_extreme():
    assert _go(_f(rsi14=72)).startswith("1h:rsi")
    assert _go(_f(rsi14=28)).startswith("1h:rsi")


def test_1h_volume_spike():
    assert _go(_f(vol_ratio=2.1)).startswith("1h:vol")


def test_1h_ema_cross():
    assert _go(_f(ema20=98.0, ema50=99.0), prev=_tf(ema20=100.0, ema50=99.0)).startswith("1h:ema")
    assert _go(_f(ema20=98.0, ema50=99.0), prev=_tf(ema20=98.5, ema50=99.0)) is None
    # previous diff exactly 0, then moves off it
    assert _go(_f(ema20=100.0, ema50=99.0), prev=_tf(ema20=99.0, ema50=99.0)).startswith("1h:ema")
    assert _go(_f(ema20=98.0, ema50=99.0), prev=_tf(ema20=99.0, ema50=99.0)).startswith("1h:ema")


def test_1h_swing_break():
    assert _go(_f(close=111.0)).startswith("1h:swing")
    assert _go(_f(close=89.0)).startswith("1h:swing")


def test_swing_uses_closed_close_not_live_price():
    assert _go(_f(price=111.0, close=105.0)) is None  # wicked quote, closed candle did not break
    assert _go(_f(price=89.0, close=105.0)) is None
    assert _go(_f(price=100.0, close=111.0)).startswith("1h:swing")  # close broke, quote drifted back


def test_blocked_when_position_or_cap_or_stale():
    f = _f(rsi14=72)
    assert _go(f, pos=True) is None
    assert _go(f, n=40) is None
    assert _go(f, stale=True) is None
    assert _go(_f(), "4h", pos=True) is None


def test_15m_base_with_unscheduled_1h():
    cfg = TriggerCfg(rsi_low=30, rsi_high=70, vol_mult=2.0, swing_lookback=20, max_debates_per_day=40, scheduled=False)
    f = Features("BTCUSDT", 0, 100.0, {"15m": _tf(rsi14=25), "1h": _tf()}, 0.0, 0.0001, 0, 1.0, None, 0.0, 1.0)
    assert should_debate("BTCUSDT", "1h", f, None, cfg, False, 0, False) == "15m:rsi=25"  # signals still checked
    quiet = Features("BTCUSDT", 0, 100.0, {"15m": _tf(), "1h": _tf()}, 0.0, 0.0001, 0, 1.0, None, 0.0, 1.0)
    assert should_debate("BTCUSDT", "1h", quiet, _tf(), cfg, False, 0, False) is None  # no scheduled debate
