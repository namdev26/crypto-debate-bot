import copy
import json
from pathlib import Path

from cdbot.market.state import CandleClosed, Funding, MarketState, QuoteUpdate, Trade
from cdbot.models import Candle, Quote

MSGS = json.loads((Path(__file__).parent.parent / "fixtures" / "ws_messages.json").read_text())


def _first(stream_suffix, closed=None):
    for m in MSGS:
        if m["stream"].endswith(stream_suffix) and (closed is None or m["data"]["k"]["x"] == closed):
            return copy.deepcopy(m)
    raise LookupError(stream_suffix)


def _c(t, close=1.0):
    return Candle(t, 1.0, 2.0, 0.5, close, 10.0, t + 3_599_999)


def test_kline_closed_emits_event_once():
    st = MarketState("BTCUSDT")
    assert st.apply_message(_first("kline_1h", closed=False)) == []
    assert st.apply_message(_first("kline_4h", closed=False)) == []
    assert len(st.candles["1h"]) == 0
    closed = _first("kline_1h", closed=True)
    k = closed["data"]["k"]
    ev = st.apply_message(closed)
    expected = Candle(k["t"], float(k["o"]), float(k["h"]), float(k["l"]), float(k["c"]), float(k["v"]), k["T"])
    assert ev == [CandleClosed("BTCUSDT", "1h", expected)]
    assert st.apply_message(copy.deepcopy(closed)) == []
    assert list(st.candles["1h"]) == [expected]


def test_quote_and_trade_update_last_tick():
    st = MarketState("BTCUSDT")
    bt = _first("bookTicker")["data"]
    assert st.apply_message({"stream": "btcusdt@bookTicker", "data": bt}) == [
        QuoteUpdate("BTCUSDT", Quote(float(bt["b"]), float(bt["a"]), bt["T"]))
    ]
    assert st.quote == Quote(float(bt["b"]), float(bt["a"]), bt["T"])
    assert st.last_tick_ms == 0  # quotes come from the public socket and do not count as market ticks
    tr = _first("aggTrade")["data"]
    assert st.apply_message({"stream": "btcusdt@aggTrade", "data": tr}) == [Trade("BTCUSDT", float(tr["p"]), tr["T"])]
    assert st.last_trade == (float(tr["p"]), tr["T"])
    assert st.last_tick_ms == tr["T"]
    mp = _first("markPrice@1s")
    st.apply_message(mp)
    assert st.last_tick_ms == mp["data"]["E"]
    kl = _first("kline_1h", closed=False)
    kl["data"]["E"] = mp["data"]["E"] + 1000
    st.apply_message(kl)
    assert st.last_tick_ms == kl["data"]["E"]


def test_bookticker_alone_goes_stale():
    st = MarketState("BTCUSDT")
    base = _first("bookTicker")
    for i in range(62):  # one quote per second for 61s, no market-socket messages
        m = copy.deepcopy(base)
        m["data"]["T"] = m["data"]["E"] = i * 1000
        st.apply_message(m)
    assert st.is_stale(61_000, 60) is True
    assert st.quote_stale(61_000, 60) is False


def test_quote_stale():
    st = MarketState("BTCUSDT")
    assert st.quote_stale(0, 60) is True  # no quote yet
    m = _first("bookTicker")
    m["data"]["T"] = 1_000
    st.apply_message(m)
    assert st.quote_stale(61_000, 60) is False
    assert st.quote_stale(61_001, 60) is True


def test_stale_when_only_markprice_flows():
    st = MarketState("BTCUSDT")
    tr = _first("aggTrade")["data"]
    st.apply_message({"stream": "btcusdt@aggTrade", "data": tr})
    mp = _first("markPrice@1s")
    mp["data"]["E"] = tr["T"] + 61_000
    st.apply_message(mp)  # fresh generic tick, but the last trade is 61 s old
    assert st.is_stale(tr["T"] + 61_001, 60) is True
    assert st.is_stale(tr["T"] + 60_000, 60) is False


def test_trade_event_carries_previous_trade_ts_not_generic_tick():
    st = MarketState("BTCUSDT")
    tr = _first("aggTrade")
    t0 = tr["data"]["T"]
    assert st.apply_message(copy.deepcopy(tr))[0].prev_tick_ms == 0
    mp = _first("markPrice@1s")
    mp["data"]["E"] = t0 + 100_000
    st.apply_message(mp)
    tr["data"]["T"] = t0 + 101_000
    assert st.apply_message(tr)[0].prev_tick_ms == t0


def test_stale_after_60s():
    st = MarketState("BTCUSDT")
    st.last_trade = (1.0, 0)
    assert st.is_stale(60_001, 60) is True
    assert st.is_stale(59_000, 60) is False


def test_funding_event_when_crossing_next_funding():
    st = MarketState("BTCUSDT")
    m = _first("markPrice@1s")
    d = m["data"]
    nxt = d["T"]
    assert st.apply_message(m) == []  # first message only seeds state
    assert (st.mark, st.funding_rate, st.next_funding_ms) == (float(d["p"]), float(d["r"]), nxt)
    before = copy.deepcopy(m)
    before["data"]["E"] = nxt - 1
    assert st.apply_message(before) == []
    lagging = copy.deepcopy(m)
    lagging["data"]["E"] = nxt + 10  # crossed, but Binance has not rolled T yet
    assert st.apply_message(lagging) == []
    after = copy.deepcopy(m)
    after["data"].update(E=nxt + 500, T=nxt + 8 * 3_600_000, r="0.00020000", p="100.5")
    assert st.apply_message(after) == [Funding("BTCUSDT", float(d["r"]), 100.5, nxt)]
    assert (st.funding_rate, st.next_funding_ms) == (0.0002, nxt + 8 * 3_600_000)
    again = copy.deepcopy(after)
    again["data"]["E"] = nxt + 1500
    assert st.apply_message(again) == []


def test_merge_backfill_dedup_sorted():
    st = MarketState("BTCUSDT", maxlen=3)
    st.candles["1h"].extend([_c(0), _c(3_600_000)])
    st.merge_backfill("1h", [_c(7_200_000), _c(3_600_000, close=9.0), _c(10_800_000)])
    assert [c.open_time for c in st.candles["1h"]] == [3_600_000, 7_200_000, 10_800_000]
    assert st.candles["1h"][0].close == 9.0  # backfill (REST) wins on duplicates
    assert st.candles["1h"].maxlen == 3
