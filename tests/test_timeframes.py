import pytest
import yaml

from cdbot.config import load_config, tf_ms
from cdbot.debate.prompts import SYSTEM_PROMPTS, system_prompts
from cdbot.market.state import MarketState
from cdbot.market.stream import KINDS, _all_kinds


def test_tf_ms():
    assert (tf_ms("15m"), tf_ms("1h"), tf_ms("4h")) == (900_000, 3_600_000, 14_400_000)


def test_default_prompts_unchanged_and_15m_substituted():
    assert "intraday 1h/4h" in SYSTEM_PROMPTS["bull"] and "ATR14(1h)" in SYSTEM_PROMPTS["judge"]
    p = system_prompts("15m", "1h")
    assert "intraday 15m/1h" in p["bull"] and "ATR14(15m)" in p["judge"] and "<BASE>" not in "".join(p.values())


def test_state_and_stream_kinds_follow_timeframes():
    assert list(MarketState("X", timeframes=("15m", "1h")).candles) == ["15m", "1h"]
    assert KINDS == ("kline_1h", "kline_4h", "bookTicker", "aggTrade", "markPrice@1s")
    assert _all_kinds(("15m", "1h"))[:2] == ("kline_15m", "kline_1h")


@pytest.mark.parametrize("tfs", [["1h", "15m"], ["15m"], ["15m", "50m"]])
def test_bad_timeframes_rejected(tmp_path, tfs):
    d = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    d["market"]["timeframes"] = tfs
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(d), encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(tmp_path / "c.yaml")


def test_15m_config_loads(tmp_path):
    d = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    d["market"]["timeframes"] = ["15m", "1h"]
    (tmp_path / "c.yaml").write_text(yaml.safe_dump(d), encoding="utf-8")
    assert load_config(tmp_path / "c.yaml").market.timeframes == ("15m", "1h")
