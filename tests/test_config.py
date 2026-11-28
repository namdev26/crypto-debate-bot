import pytest

from cdbot.config import load_config


def test_config_defaults():
    c = load_config("config.yaml")
    assert c.symbols == ["ZECUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "BNBUSDT"]
    assert c.paper.initial_balance == 100 and c.paper.taker_fee == 0.0005
    assert c.paper.maker_fee == 0.0002 and c.paper.slippage == 0.0002
    assert c.risk.safety_factor == 0.85 and c.risk.risk_per_trade == 0.40
    assert c.risk.loss_floor == -1.0 and c.risk.lock_ratio == 0.10
    assert c.risk.max_leverage == 3 and c.trigger.max_debates_per_day == 80
    assert c.debate.timeout_s == 180 and c.debate.model == "opus"
    assert c.tz == "Asia/Ho_Chi_Minh" and c.mode == "paper"


def test_config_rejects_open_risk_above_floor_budget(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(open("config.yaml", encoding="utf-8").read().replace("max_positions: 2", "max_positions: 3"),
                 encoding="utf-8")  # 3 x 0.40 = 1.2 > 1.0 x 0.85
    with pytest.raises(ValueError, match="max_positions"):
        load_config(p)


@pytest.mark.parametrize("old,new", [("min_confidence: 0.60", "min_confidence: 0"), ("min_confidence: 0.60", "min_confidence: 1"),
                                     ("min_edge_r: 0.15", "min_edge_r: -0.1")])
def test_config_rejects_bad_quality_gates(tmp_path, old, new):
    p = tmp_path / "c.yaml"
    p.write_text(open("config.yaml", encoding="utf-8").read().replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match="min_"):
        load_config(p)


def test_config_quality_gate_defaults():
    r = load_config("config.yaml").risk
    assert r.min_confidence == 0.60 and r.min_edge_r == 0.15
