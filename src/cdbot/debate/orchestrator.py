import time
from dataclasses import dataclass

from cdbot.config import DebateCfg
from cdbot.debate.prompts import SYSTEM_PROMPTS
from cdbot.debate.schemas import DEBATER_SCHEMA, DECISION_SCHEMA, RISK_SCHEMA
from cdbot.models import Decision

ROLE_ORDER = ["bull", "bear", "bull_rebuttal", "bear_rebuttal", "contrarian", "risk", "judge"]
_SCHEMAS = {"risk": RISK_SCHEMA, "judge": DECISION_SCHEMA}


@dataclass(frozen=True)
class DebateResult:
    status: str  # "ok" | "failed"
    decision: Decision | None
    transcript: list[dict]
    duration_ms: int
    usage_usd: float
    error: str | None


def _roles(rounds: int) -> list[str]:
    return ["bull", "bear"] + ["bull_rebuttal", "bear_rebuttal"] * rounds + ["contrarian", "risk", "judge"]


def _line(role: str, d: dict) -> str:
    if role == "risk":
        return (f"RISK: long SL={d['stop_loss_long']} TP={d['take_profit_long']}; "
                f"short SL={d['stop_loss_short']} TP={d['take_profit_short']}; notes: {d['notes']}")
    return f"{role.upper()}: {d['argument']} (stance={d['stance']}, confidence={d['confidence']})"


def build_user_prompt(features_text: str, transcript: list[dict]) -> str:
    parts = [f"MARKET FEATURES:\n{features_text}"]
    lines = [_line(t["role"], t["output"]) for t in transcript]
    if lines:
        parts.append("DEBATE SO FAR:\n" + "\n\n".join(lines))
    return "\n\n".join(parts)


async def run_debate(features_text: str, runner, cfg: DebateCfg, prompts: dict[str, str] = SYSTEM_PROMPTS) -> DebateResult:
    t0 = time.monotonic()
    transcript: list[dict] = []
    usage = 0.0

    def done(status, decision=None, error=None) -> DebateResult:
        return DebateResult(status, decision, transcript, int((time.monotonic() - t0) * 1000), usage, error)

    for role in _roles(cfg.rounds):
        prompt = build_user_prompt(features_text, transcript)
        model = cfg.role_models.get(role, cfg.model)
        for attempt in range(1, cfg.retries + 2):
            r = await runner.run(prompts[role], prompt, _SCHEMAS.get(role, DEBATER_SCHEMA), model,
                                 cfg.fallback_model, cfg.effort, cfg.timeout_s)
            usage += r.usage_usd
            if r.ok:
                break
        entry = {"role": role, "model": r.model, "input": prompt, "output": r.data, "error": r.error,
                 "attempts": attempt, "duration_ms": r.duration_ms, "usage_usd": r.usage_usd}
        transcript.append(entry)
        if not r.ok:
            return done("failed", error=f"{role} failed after {attempt} attempts: {r.error}")

    try:
        decision = Decision(**{**r.data, "key_reasons": list(r.data["key_reasons"])})
    except (TypeError, KeyError) as e:
        return done("failed", error=f"judge output does not map to Decision: {e}")
    return done("ok", decision)
