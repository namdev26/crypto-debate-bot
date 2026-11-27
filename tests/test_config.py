from cdbot.config import load_config


def test_config_defaults():
    c = load_config("config.yaml")
    assert c.symbols == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert c.paper.initial_balance == 100 and c.paper.taker_fee == 0.0005
    assert c.paper.maker_fee == 0.0002 and c.paper.slippage == 0.0002
    assert c.risk.safety_factor == 0.85 and c.risk.risk_per_trade == 0.40
    assert c.risk.loss_floor == -1.0 and c.risk.lock_ratio == 0.10
    assert c.risk.max_leverage == 3 and c.trigger.max_debates_per_day == 40
    assert c.debate.timeout_s == 180 and c.debate.model == "opus"
    assert c.tz == "Asia/Ho_Chi_Minh" and c.mode == "paper"
