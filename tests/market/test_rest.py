import json
from pathlib import Path

import httpx
import pytest
import respx

from cdbot.market.rest import BinanceRest

FX = Path(__file__).parent.parent / "fixtures"
BASE = "https://fapi.binance.com"


def _load(name):
    return json.loads((FX / name).read_text())


def _kline(i):
    t = i * 3_600_000
    return [t, "1", "2", "0.5", "1.5", "10", t + 3_599_999, "0", 0, "0", "0", "0"]


@respx.mock
async def test_exchange_filters_parse():
    respx.get(f"{BASE}/fapi/v1/exchangeInfo").respond(json=_load("exchange_info.json"))
    f = await BinanceRest().exchange_filters(["BTCUSDT", "ETHUSDT"])
    assert (f["BTCUSDT"].min_notional, f["BTCUSDT"].step_size, f["BTCUSDT"].tick_size) == (50.0, 0.001, 0.1)
    assert (f["ETHUSDT"].min_notional, f["ETHUSDT"].step_size, f["ETHUSDT"].tick_size) == (20.0, 0.001, 0.01)
    assert "SOLUSDT" not in f


@respx.mock
async def test_klines_drops_open_candle():
    raw = _load("klines_1h.json")
    respx.get(f"{BASE}/fapi/v1/klines").respond(json=raw)
    c = await BinanceRest(now_ms=lambda: raw[-2][6] + 1).klines("BTCUSDT", "1h", 5)
    assert [x.open_time for x in c] == [r[0] for r in raw[:-1]]
    assert c[0].close == float(raw[0][4])


@respx.mock
async def test_klines_range_paginates():
    pages = [[_kline(i) for i in range(1500)], [_kline(i) for i in range(1500, 1510)]]
    route = respx.get(f"{BASE}/fapi/v1/klines").mock(side_effect=lambda r: httpx.Response(200, json=pages.pop(0)))
    end = 1510 * 3_600_000
    c = await BinanceRest(now_ms=lambda: end + 10**9).klines_range("BTCUSDT", "1h", 0, end)
    assert len(c) == 1510 and len({x.open_time for x in c}) == 1510
    assert route.call_count == 2
    assert route.calls[1].request.url.params["startTime"] == str(1499 * 3_600_000 + 1)


@respx.mock
async def test_small_endpoints():
    respx.get(f"{BASE}/fapi/v1/openInterest").respond(json={"openInterest": "123.5"})
    respx.get(f"{BASE}/fapi/v1/depth").respond(json={"bids": [["10", "1"]], "asks": [["11", "2"]]})
    respx.get(f"{BASE}/fapi/v1/premiumIndex").respond(
        json={"markPrice": "100.5", "lastFundingRate": "0.0001", "nextFundingTime": 1700000000000}
    )
    r = BinanceRest()
    assert await r.open_interest("BTCUSDT") == 123.5
    assert await r.depth("BTCUSDT") == ([(10.0, 1.0)], [(11.0, 2.0)])
    assert await r.premium_index("BTCUSDT") == (100.5, 0.0001, 1700000000000)


@respx.mock
async def test_retries_on_429_then_gives_up():
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    route = respx.get(f"{BASE}/fapi/v1/openInterest").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json={"openInterest": "1"})]
    )
    assert await BinanceRest(sleep=fake_sleep).open_interest("BTCUSDT") == 1.0
    assert sleeps == [2.0] and route.call_count == 2

    route.reset()
    route.mock(return_value=httpx.Response(418, headers={"Retry-After": "1"}))
    with pytest.raises(httpx.HTTPStatusError):
        await BinanceRest(sleep=fake_sleep).open_interest("BTCUSDT")
    assert route.call_count == 4  # first try + 3 retries


@pytest.mark.live
async def test_live_smoke():
    r = BinanceRest()
    f = await r.exchange_filters(["BTCUSDT"])
    assert f["BTCUSDT"].tick_size > 0
    assert len(await r.klines("BTCUSDT", "1h", 5)) >= 3
