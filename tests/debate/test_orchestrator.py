from cdbot.config import DebateCfg
from cdbot.debate.orchestrator import ROLE_ORDER, run_debate
from cdbot.debate.runner import FakeClaudeRunner
from cdbot.debate.schemas import DEBATER_SCHEMA, DECISION_SCHEMA, RISK_SCHEMA
from cdbot.models import Decision

CFG = DebateCfg(model="opus", fallback_model="sonnet", effort="medium", rounds=1, timeout_s=180, retries=1)
FEATURES = "symbol: BTCUSDT\nprice: 100000.0"
JUDGE = {"action": "long", "confidence": 0.58, "stop_loss": 99000.0, "take_profit": 102000.0,
         "horizon_hours": 6, "key_reasons": ["trend up", "funding neutral"], "invalidation": "close below 99000"}
RISK = {"stop_loss_long": 99000.0, "take_profit_long": 102000.0, "stop_loss_short": 101000.0,
        "take_profit_short": 98000.0, "notes": "funding in 2h"}


def _responses(**over):
    r = {role: {"stance": "flat", "confidence": 0.5, "argument": f"{role} argument text"}
         for role in ("bull", "bear", "bull_rebuttal", "bear_rebuttal", "contrarian")}
    r["risk"] = RISK
    r["judge"] = JUDGE
    r.update(over)
    return r


async def test_debate_order_and_transcript():
    runner = FakeClaudeRunner(_responses())
    res = await run_debate(FEATURES, runner, CFG)
    assert res.status == "ok" and res.error is None
    assert [c["role"] for c in runner.calls] == ROLE_ORDER
    assert [t["role"] for t in res.transcript] == ROLE_ORDER
    by_role = {c["role"]: c for c in runner.calls}
    assert "BULL: bull argument text" in by_role["bear"]["user_prompt"]
    assert FEATURES in by_role["bull"]["user_prompt"]
    judge_prompt = by_role["judge"]["user_prompt"]
    assert FEATURES in judge_prompt and "CONTRARIAN: contrarian argument text" in judge_prompt
    assert "99000" in judge_prompt and "98000" in judge_prompt  # risk SL/TP proposals reach the judge
    assert by_role["bull"]["schema"] is DEBATER_SCHEMA
    assert by_role["risk"]["schema"] is RISK_SCHEMA
    assert by_role["judge"]["schema"] is DECISION_SCHEMA


async def test_debate_rounds_zero_skips_rebuttals_and_role_models():
    cfg = DebateCfg(model="opus", fallback_model="sonnet", effort="medium", rounds=0, timeout_s=180,
                    retries=1, role_models={"contrarian": "sonnet"})
    runner = FakeClaudeRunner(_responses())
    await run_debate(FEATURES, runner, cfg)
    assert [c["role"] for c in runner.calls] == ["bull", "bear", "contrarian", "risk", "judge"]
    assert {c["role"]: c["model"] for c in runner.calls}["contrarian"] == "sonnet"
    assert {c["role"]: c["model"] for c in runner.calls}["judge"] == "opus"


async def test_debate_retry_once_then_ok():
    ok = {"stance": "short", "confidence": 0.6, "argument": "bear argument text"}
    runner = FakeClaudeRunner(_responses(bear=[RuntimeError("timeout after 180s"), ok]))
    res = await run_debate(FEATURES, runner, CFG)
    assert res.status == "ok"
    assert [c["role"] for c in runner.calls].count("bear") == 2
    assert res.usage_usd > 0


async def test_debate_fails_after_retry():
    runner = FakeClaudeRunner(_responses(contrarian=RuntimeError("Claude usage limit reached")))
    res = await run_debate(FEATURES, runner, CFG)
    assert res.status == "failed" and res.decision is None
    assert "contrarian" in res.error and "usage limit" in res.error
    roles = [c["role"] for c in runner.calls]
    assert roles.count("contrarian") == 2 and "risk" not in roles and "judge" not in roles


async def test_judge_decision_mapped():
    res = await run_debate(FEATURES, FakeClaudeRunner(_responses()), CFG)
    assert res.decision == Decision(action="long", confidence=0.58, stop_loss=99000.0, take_profit=102000.0,
                                    horizon_hours=6, key_reasons=["trend up", "funding neutral"],
                                    invalidation="close below 99000")


async def test_judge_flat_null_levels():
    flat = dict(JUDGE, action="flat", stop_loss=None, take_profit=None)
    res = await run_debate(FEATURES, FakeClaudeRunner(_responses(judge=flat)), CFG)
    assert res.status == "ok" and res.decision.action == "flat" and res.decision.stop_loss is None


def test_prompts_required_phrases():
    from cdbot.debate.prompts import SYSTEM_PROMPTS
    assert set(SYSTEM_PROMPTS) == set(ROLE_ORDER)
    assert len(set(SYSTEM_PROMPTS.values())) == len(ROLE_ORDER)  # FakeClaudeRunner maps prompt -> role
    for role, sp in SYSTEM_PROMPTS.items():
        low = sp.lower()
        for phrase in ("intraday 1h/4h", "use only the data provided", "flat is a valid answer"):
            assert phrase in low, (role, phrase)
        assert 150 <= len(sp.split()) <= (360 if role == "judge" else 260), (role, len(sp.split()))
    judge = SYSTEM_PROMPTS["judge"]
    assert "probability TP is hit before SL within horizon_hours" in judge and "absolute prices" in judge


def test_judge_prompt_quality_guidance():
    from cdbot.debate.prompts import SYSTEM_PROMPTS
    judge = SYSTEM_PROMPTS["judge"]
    assert "several independent signals" in judge and "fewer, higher-probability" in judge
    assert "60%" in judge and "do not inflate" in judge
    assert "the probability TP is hit before SL within horizon_hours" in judge  # confidence definition kept
    assert "60%" not in SYSTEM_PROMPTS["bull"]  # other roles untouched
