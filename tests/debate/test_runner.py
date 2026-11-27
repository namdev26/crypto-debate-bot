import asyncio
import json

import pytest

from cdbot.debate.runner import ClaudeRunner

SCHEMA = {"type": "object", "properties": {"x": {"type": "number"}}, "required": ["x"], "additionalProperties": False}


class FakeProc:
    def __init__(self, stdout=b"", stderr=b"", returncode=0, hang=False, kill_raises=False):
        # a hung process has no exit code until it is killed/waited, like asyncio.subprocess.Process
        self._out, self._err, self.returncode, self.hang = stdout, stderr, None if hang else returncode, hang
        self.kill_raises = kill_raises
        self.stdin_data = None
        self.killed = False
        self.waited = False

    async def communicate(self, data=None):
        self.stdin_data = data
        if self.hang:
            await asyncio.sleep(3600)
        return self._out, self._err

    def kill(self):
        if self.kill_raises:  # process exited between the returncode check and kill()
            raise ProcessLookupError
        self.killed = True

    async def wait(self):
        self.waited = True
        self.returncode = -9 if self.returncode is None else self.returncode
        return self.returncode


@pytest.fixture
def spawn(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls = []

    def install(proc):
        async def fake_exec(*argv, **kwargs):
            calls.append((argv, kwargs))
            return proc
        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        return calls
    return install


async def _run(runner, timeout_s=5):
    return await runner.run("SYS", "USER PROMPT", SCHEMA, "opus", "sonnet", "medium", timeout_s)


async def test_runner_argv(spawn, tmp_path):
    proc = FakeProc(stdout=json.dumps({"is_error": False, "structured_output": {"x": 1}}).encode())
    calls = spawn(proc)
    await _run(ClaudeRunner())
    argv, kwargs = calls[0]
    assert list(argv[1:]) == [
        "-p", "--setting-sources", "project", "--strict-mcp-config", "--disable-slash-commands",
        "--tools", "", "--no-session-persistence", "--output-format", "json",
        "--json-schema", json.dumps(SCHEMA), "--system-prompt", "SYS",
        "--model", "opus", "--fallback-model", "sonnet", "--effort", "medium",
    ]
    assert "--bare" not in argv
    assert kwargs["cwd"] == "data/claude_cwd"
    assert (tmp_path / "data" / "claude_cwd").is_dir()
    assert proc.stdin_data == b"USER PROMPT"  # prompt goes via stdin, not argv
    assert "USER PROMPT" not in argv


async def test_runner_parses_structured_output(spawn):
    out = {"is_error": False, "structured_output": {"x": 2.5}, "total_cost_usd": 0.01, "duration_ms": 5000}
    spawn(FakeProc(stdout=json.dumps(out).encode()))
    r = await _run(ClaudeRunner())
    assert r.ok and r.error is None
    assert r.data == {"x": 2.5}
    assert r.usage_usd == 0.01 and r.duration_ms == 5000 and r.model == "opus"


@pytest.mark.parametrize("proc", [
    FakeProc(stdout=b"", stderr=b"boom", returncode=1),
    FakeProc(stdout=json.dumps({"is_error": True, "result": "Claude usage limit reached",
                                "total_cost_usd": 0}).encode(), returncode=1),
    FakeProc(stdout=b"not json at all", returncode=0),
], ids=["exit_code_1", "is_error_usage_limit", "non_json"])
async def test_runner_failure_modes(spawn, proc):
    spawn(proc)
    r = await _run(ClaudeRunner())
    assert r.ok is False and r.data is None and r.error


async def test_runner_is_error_reports_result_text(spawn):
    spawn(FakeProc(stdout=json.dumps({"is_error": True, "result": "Claude usage limit reached"}).encode()))
    r = await _run(ClaudeRunner())
    assert not r.ok and "usage limit" in r.error


async def test_runner_timeout_kills_process(spawn):
    proc = FakeProc(hang=True)
    spawn(proc)
    r = await _run(ClaudeRunner(), timeout_s=0.1)
    assert r.ok is False and "timeout" in r.error
    assert proc.killed and proc.waited


async def test_runner_timeout_tolerates_process_already_gone(spawn):
    proc = FakeProc(hang=True, kill_raises=True)
    spawn(proc)
    r = await _run(ClaudeRunner(), timeout_s=0.1)
    assert r.ok is False and "timeout" in r.error and proc.waited


async def test_runner_cancelled_kills_child(spawn):
    proc = FakeProc(hang=True)
    spawn(proc)
    task = asyncio.create_task(_run(ClaudeRunner(), timeout_s=60))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert proc.killed and proc.waited


async def test_runner_missing_exe(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    r = await _run(ClaudeRunner(exe="definitely-not-a-real-claude-exe"))
    assert r.ok is False and r.error


def test_exe_falls_back_to_local_bin_when_not_on_path(monkeypatch, tmp_path):
    exe = tmp_path / ".local" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setattr("cdbot.debate.runner.shutil.which", lambda name: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert ClaudeRunner().exe == str(exe)
    exe.unlink()
    assert ClaudeRunner().exe == "claude"
