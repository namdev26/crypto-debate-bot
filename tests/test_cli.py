from pathlib import Path

import pytest

import cdbot.cli as cli

ROOT = Path(__file__).resolve().parents[1]


class FakeRest:
    async def klines_range(self, symbol, interval, start_ms, end_ms):
        return []

    async def aclose(self):
        pass


def test_manual_report_never_takes_the_daily_report_name(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text((ROOT / "config.yaml").read_text(encoding="utf-8").replace("data/cdbot.sqlite", "t.sqlite"),
                   encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "BinanceRest", FakeRest)
    cli.main(["--config", str(cfg), "report", "--from", "2026-11-26", "--to", "2026-11-26"])
    assert [p.name for p in (tmp_path / "reports").iterdir()] == ["report-2026-11-26_2026-11-26-manual.html"]


def _hb_db(tmp_path, age_s):
    import time
    from cdbot.storage.db import DB
    db = DB(tmp_path / "hb.sqlite")
    db.init()
    if age_s is not None:
        db.log_event("heartbeat", None, None, int((time.time() - age_s) * 1000))
    db.close()
    return str(tmp_path / "hb.sqlite")


def test_heartbeat_age(tmp_path, capsys):
    cli.main(["heartbeat-age", "--db", _hb_db(tmp_path, 200)])
    assert abs(int(capsys.readouterr().out) - 200) <= 2


def test_heartbeat_age_none_exits_1(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["heartbeat-age", "--db", _hb_db(tmp_path, None)])
    assert e.value.code == 1 and capsys.readouterr().out.strip() == "none"


def test_run_writes_and_removes_pidfile(tmp_path, monkeypatch):
    import os
    seen = {}

    async def fake_run(cfg):
        seen["pid"] = (tmp_path / "data" / "bot.pid").read_text()

    cli.main(["--config", _run_env(tmp_path, monkeypatch, fake_run), "run"])
    assert seen["pid"] == str(os.getpid()) and not (tmp_path / "data" / "bot.pid").exists()


def _run_env(tmp_path, monkeypatch, fake_run):
    cfg = tmp_path / "config.yaml"
    cfg.write_text((ROOT / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "PIDFILE", tmp_path / "data" / "bot.pid")
    monkeypatch.setattr(cli, "LOCKFILE", tmp_path / "data" / "bot.lock")
    monkeypatch.setattr(cli, "_run", fake_run)
    monkeypatch.setattr(cli, "_setup_logging", lambda: None)
    monkeypatch.setattr(cli.keepawake, "enable", lambda: None)
    return str(cfg)


def test_second_bot_exits_3_without_touching_the_db(tmp_path, monkeypatch, capsys):
    ran = []

    async def fake_run(cfg):
        ran.append(1)

    cfg = _run_env(tmp_path, monkeypatch, fake_run)
    held = cli._acquire_lock(tmp_path / "data" / "bot.lock")  # the first bot
    assert held is not None and cli._acquire_lock(tmp_path / "data" / "bot.lock") is None
    try:
        with pytest.raises(SystemExit) as e:
            cli.main(["--config", cfg, "run"])
    finally:
        held.close()
    assert e.value.code == 3 and ran == [] and "already running" in capsys.readouterr().out
    assert not (tmp_path / "data" / "cdbot.sqlite").exists() and not (tmp_path / "data" / "bot.pid").exists()
    cli.main(["--config", cfg, "run"])  # lock released: runs
    assert ran == [1]


def test_pidfile_of_another_process_is_left_alone(tmp_path, monkeypatch):
    async def fake_run(cfg):
        (tmp_path / "data" / "bot.pid").write_text("999999")  # e.g. a bot started by the watchdog meanwhile

    cli.main(["--config", _run_env(tmp_path, monkeypatch, fake_run), "run"])
    assert (tmp_path / "data" / "bot.pid").read_text() == "999999"


def test_heartbeat_age_missing_db_prints_none_without_creating_it(tmp_path, capsys):
    missing = tmp_path / "nope" / "x.sqlite"
    with pytest.raises(SystemExit) as e:
        cli.main(["heartbeat-age", "--db", str(missing)])
    assert e.value.code == 1 and capsys.readouterr().out.strip() == "none" and not missing.parent.exists()
