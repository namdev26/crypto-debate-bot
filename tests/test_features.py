import pandas as pd
import pytest

from cdbot.features import atr, build_features, ema, macd, render_features, rsi
from cdbot.market.state import MarketState
from cdbot.models import Candle, Quote


class FakeRest:
    async def open_interest(self, symbol):
        return 1000.0

    async def depth(self, symbol, limit=5):
        return [(100.0, 3.0), (99.9, 1.0)], [(100.1, 1.0), (100.2, 1.0)]

    async def premium_index(self, symbol):
        return 100.0, 0.0001, 1_700_000_000_000


def _candles(n, step_ms, base=100.0):
    out = []
    for i in range(n):
        c = base + i * 0.5
        t = i * step_ms
        out.append(Candle(t, c, c + 2, c - 2, c + 0.1, 10.0 + i, t + step_ms - 1))
    return out


def _state(n1=250, n4=250):
    st = MarketState("BTCUSDT")
    st.candles["1h"].extend(_candles(n1, 3_600_000))
    st.candles["4h"].extend(_candles(n4, 14_400_000))
    st.quote = Quote(100.0, 100.2, 1_700_000_000_000)
    st.funding_rate = 0.0001
    st.next_funding_ms = 1_700_000_100_000
    return st


def test_ema_known():
    assert ema(pd.Series([1, 2, 3]), 3).tolist() == [1, 1.5, 2.25]


def test_rsi_monotonic_up_is_100():
    assert rsi(pd.Series(range(1, 31), dtype=float)).iloc[-1] == 100


def test_atr_constant_range():
    df = pd.DataFrame({"high": [110.0] * 30, "low": [100.0] * 30, "close": [105.0] * 30})
    assert atr(df).iloc[-1] == pytest.approx(10)


def test_macd_shapes():
    m, s, h = macd(pd.Series(range(50), dtype=float))
    assert len(m) == len(s) == len(h) == 50
    assert h.iloc[-1] == pytest.approx(m.iloc[-1] - s.iloc[-1])


async def test_features_values():
    st = _state()
    f = await build_features(st, FakeRest())
    t = f.tf["1h"]
    last, prev = list(st.candles["1h"])[-1], list(st.candles["1h"])[-21:-1]
    assert t.swing_high == max(c.high for c in prev)
    assert t.swing_low == min(c.low for c in prev)
    assert t.vol_ratio == pytest.approx(last.volume / (sum(c.volume for c in list(st.candles["1h"])[-21:-1]) / 20))
    assert t.close == last.close
    assert f.book_imbalance == pytest.approx((4 - 2) / 6)
    assert f.spread_bps == pytest.approx(0.2 / 100.1 * 10000)
    assert f.price == pytest.approx(100.1)
    assert f.change_24h == pytest.approx((100.1 / list(st.candles["1h"])[-25].close - 1) * 100)
    assert f.open_interest == 1000.0 and f.oi_change_pct is None
    assert (await build_features(st, FakeRest(), prev_open_interest=500.0)).oi_change_pct == pytest.approx(100.0)


async def test_features_ignore_open_candle():
    st = _state()
    before = await build_features(st, FakeRest())
    # an unclosed candle never reaches state.candles (apply_message drops it); state is unchanged
    st.apply_message({"data": {"e": "kline", "E": 1, "k": {"i": "1h", "x": False, "t": 10**13, "T": 10**13 + 1,
                                                          "o": "1", "h": "9999", "l": "0.1", "c": "5000", "v": "1"}}})
    assert await build_features(st, FakeRest()) == before


async def test_ema200_na_when_short():
    f = await build_features(_state(n1=100), FakeRest())
    assert f.tf["1h"].ema200 is None
    assert "n/a" in render_features(f)


async def test_render_is_deterministic():
    f = await build_features(_state(), FakeRest())
    a = render_features(f, tick_size=0.1)
    assert a == render_features(f, tick_size=0.1)
    assert all(s in a for s in ("1h", "4h", "funding"))
    assert "100.1" in a
