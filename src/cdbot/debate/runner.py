import asyncio
import contextlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from cdbot.debate.prompts import SYSTEM_PROMPTS


@dataclass(frozen=True)
class RunResult:
    ok: bool
    data: dict | None
    error: str | None
    duration_ms: int
    usage_usd: float
    model: str  # requested model; the CLI does not reliably report which one answered


class ClaudeRunner:
    """One `claude -p` call per role, on the subscription (never --bare: it skips OAuth)."""

    def __init__(self, exe: str = "claude", cwd: str = "data/claude_cwd"):
        # the watchdog starts the bot via WMI, whose PATH lacks ~/.local/bin (where claude.exe lives)
        local = Path(os.environ.get("USERPROFILE") or Path.home()) / ".local" / "bin" / f"{exe}.exe"
        self.exe = shutil.which(exe) or (str(local) if local.is_file() else exe)
        self.cwd = cwd

    async def run(self, system_prompt: str, user_prompt: str, schema: dict, model: str,
                  fallback_model: str, effort: str, timeout_s: float) -> RunResult:
        os.makedirs(self.cwd, exist_ok=True)
        argv = [self.exe, "-p", "--setting-sources", "project", "--strict-mcp-config",
                "--disable-slash-commands", "--tools", "", "--no-session-persistence",
                "--output-format", "json", "--json-schema", json.dumps(schema),
                "--system-prompt", system_prompt, "--model", model,
                "--fallback-model", fallback_model, "--effort", effort]
        t0 = time.monotonic()

        def fail(error: str, usage: float = 0.0) -> RunResult:
            return RunResult(False, None, error, int((time.monotonic() - t0) * 1000), usage, model)

        try:
            # prompt goes via stdin: Windows caps a command line at ~32k chars
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=self.cwd)
        except OSError as e:
            return fail(f"spawn failed: {e}")
        try:
            out, err = await asyncio.wait_for(proc.communicate(user_prompt.encode("utf-8")), timeout_s)
        except TimeoutError:
            return fail(f"timeout after {timeout_s}s")
        finally:  # timeout or cancellation (shutdown): never leave `claude -p` running
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):  # it may exit on its own meanwhile
                    proc.kill()
                await proc.wait()

        try:
            res = json.loads(out)
        except ValueError:
            stderr = err.decode("utf-8", "replace").strip()[:500]
            if proc.returncode:
                return fail(f"exit code {proc.returncode}: {stderr}")
            return fail(f"invalid JSON on stdout: {out[:200]!r}")
        if not isinstance(res, dict):
            return fail(f"unexpected output: {out[:200]!r}")
        usage = float(res.get("total_cost_usd") or 0.0)
        if res.get("is_error"):
            return fail(f"claude error: {res.get('result') or res.get('subtype')}", usage)
        if proc.returncode:
            return fail(f"exit code {proc.returncode}", usage)
        data = res.get("structured_output")
        if not isinstance(data, dict):
            return fail(f"no structured_output; result={str(res.get('result'))[:200]!r}", usage)
        duration = int(res.get("duration_ms") or (time.monotonic() - t0) * 1000)
        return RunResult(True, data, None, duration, usage, model)


class FakeClaudeRunner:
    """Test double. responses[role] is a dict (ok), an Exception (failed call), or a list of those
    consumed one per call (the last one repeats)."""

    _ROLE_BY_PROMPT = {sp: role for role, sp in SYSTEM_PROMPTS.items()}

    def __init__(self, responses: dict[str, dict | Exception | list]):
        self.responses = {k: list(v) if isinstance(v, list) else [v] for k, v in responses.items()}
        self.calls: list[dict] = []

    async def run(self, system_prompt, user_prompt, schema, model, fallback_model, effort,
                  timeout_s) -> RunResult:
        role = self._ROLE_BY_PROMPT[system_prompt]
        self.calls.append({"role": role, "user_prompt": user_prompt, "schema": schema, "model": model})
        queue = self.responses[role]
        resp = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(resp, Exception):
            return RunResult(False, None, str(resp), 10, 0.01, model)
        return RunResult(True, resp, None, 10, 0.01, model)


FAKE_FEATURES = """\
symbol: BTCUSDT
price: 97250.0
change_24h: 1.85%
funding: rate=0.0100% next_ms=1764230400000
open_interest: 81234.50 change=2.10%
book_imbalance(top5): 0.124
spread_bps: 0.10
[1h] ema20=96980.0 ema50=96410.0 ema200=95120.0
[1h] rsi14=63.4 macd=118.2000 signal=95.6000 atr14=410.0
[1h] vol_ratio=1.45 swing_high=97600.0 swing_low=96100.0 close=97250.0
[4h] ema20=96300.0 ema50=95500.0 ema200=93800.0
[4h] rsi14=58.9 macd=260.1000 signal=231.4000 atr14=980.0
[4h] vol_ratio=1.10 swing_high=98400.0 swing_low=94200.0 close=97250.0"""


def _selftest() -> None:
    from cdbot.config import load_config
    from cdbot.debate.orchestrator import build_user_prompt
    from cdbot.debate.schemas import DEBATER_SCHEMA

    cfg = load_config().debate
    model = cfg.role_models.get("bull", cfg.model)
    r = asyncio.run(ClaudeRunner().run(SYSTEM_PROMPTS["bull"], build_user_prompt(FAKE_FEATURES, []),
                                       DEBATER_SCHEMA, model, cfg.fallback_model, cfg.effort, cfg.timeout_s))
    print(f"ok={r.ok} usage_usd={r.usage_usd:.4f} duration_ms={r.duration_ms} model={r.model} error={r.error}")
    print(json.dumps(r.data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    import sys
    if sys.argv[1:] != ["--selftest"]:
        sys.exit("usage: python -m cdbot.debate.runner --selftest")
    _selftest()
