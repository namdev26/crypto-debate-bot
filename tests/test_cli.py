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
