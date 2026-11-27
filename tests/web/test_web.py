import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import cdbot.cli as cli
from cdbot.config import load_config
from cdbot.debate.orchestrator import ROLE_ORDER
from cdbot.models import Position
from cdbot.storage.db import DB
from cdbot.web.server import make_server

ROOT = Path(__file__).resolve().parents[2]
CFG = load_config(str(ROOT / "config.yaml"))
H = 3_600_000
EVIL = "<script>alert(1)</script> giá sẽ tăng"


def _out(role):
    if role == "risk":
        return {"stop_loss_long": 95.0, "take_profit_long": 110.0, "stop_loss_short": 105.0,
                "take_profit_short": 90.0, "notes": "ATR vừa phải"}
    if role == "judge":
        return {"action": "long", "confidence": 0.7, "stop_loss": 95.0, "take_profit": 110.0, "horizon_hours": 4,
                "key_reasons": ["RSI hồi", "volume tăng"], "invalidation": "đóng dưới 94"}
    return {"stance": "short" if "bear" in role else "long", "confidence": 0.6,
            "argument": EVIL if role == "bull" else f"{role} nói"}


def _seed(path, now):
    db = DB(path)
    db.init()
    transcript = [{"role": r, "model": "opus", "input": "PROMPT", "output": _out(r), "error": None, "attempts": 1,
                   "duration_ms": 10, "usage_usd": 0.0} for r in ROLE_ORDER]
    dec = _out("judge")
    ok = db.insert_debate("BTCUSDT", now - 5000, "4h", "FEATURES BTC", transcript, dec, "ok", None, 900, 0.0,
                          100.0, 2.0)
    db.insert_risk_check(ok, True, "ok", {"qty": 0.5, "worst_case": 0.4, "side": "long"}, now - 5000)
    db.upsert_position(Position(0, "BTCUSDT", "long", 0.5, 100.1, 95.0, 110.0, now - 5000, now + 4 * H, 0.05, 0.0,
                                "closed", 101.2, now - 2000, "tp", 0.5, ok))
    db.save_score(ok, True, False, True, "tp", now - 1000)
    rej = db.insert_debate("ETHUSDT", now - 4000, "1h:rsi=28", "FEATURES ETH", transcript,
                           {**dec, "action": "short", "confidence": 0.55}, "ok", None, 800, 0.0, 50.0, 1.0)
    db.insert_risk_check(rej, False, "rr_too_low", None, now - 4000)
    fail = db.insert_debate("SOLUSDT", now - 3000, "1h:volume=2.5x", "FEATURES SOL", transcript[:2], None,
                            "failed", "bear_rebuttal failed after 2 attempts: timeout", 700, 0.0, 20.0, 0.5)
    opn = db.insert_debate("ETHUSDT", now - 1500, "4h", "F", transcript, dec, "ok", None, 800, 0.0, 50.0, 1.0)
    db.insert_risk_check(opn, True, "ok", {"qty": 1.0, "worst_case": 0.3}, now - 1500)
    db.upsert_position(Position(0, "ETHUSDT", "long", 1.0, 50.0, 49.0, 52.0, now - 1500, now + 4 * H, 0.02, 0.0,
                                "open", None, None, None, None, opn))
    db.log_event("heartbeat", None, None, now - 5000)
    db.close()
    return {"ok": ok, "rej": rej, "fail": fail, "open": opn}


@pytest.fixture
def site(tmp_path):
    now = int(time.time() * 1000)
    path = tmp_path / "t.sqlite"
    ids = _seed(path, now)
    srv = make_server(path, CFG, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield {"base": base, "ids": ids, "path": path, "srv": srv}
    srv.shutdown()
    srv.server_close()


def _get(site, url):
    with urllib.request.urlopen(site["base"] + url, timeout=5) as r:
        body = r.read()
        return r.status, r.headers.get("Content-Type"), body


def _json(site, url):
    status, ctype, body = _get(site, url)
    assert status == 200 and ctype.startswith("application/json")
    return json.loads(body)


def test_binds_loopback_only(site):
    assert site["srv"].server_address[0] == "127.0.0.1"


def test_summary(site):
    s = _json(site, "/api/summary")
    assert s["balance"] == pytest.approx(100.5) and s["net_pnl"] == pytest.approx(0.5)
    assert s["today"]["pnl"] == pytest.approx(0.5) and s["today"]["floor"] == -1.0
    assert s["today"]["budget"] == pytest.approx((0.5 + 1.0) * 0.85)
    assert s["win"]["n"] == 1 and s["win"]["wins"] == 1 and len(s["win"]["ci"]) == 2
    assert s["accuracy"]["n"] == 1 and s["accuracy"]["k"] == 1
    assert s["debates_today"] == {"total": 4, "failed": 1}
    assert s["heartbeat"]["alive"] is True and 0 <= s["heartbeat"]["age_s"] < 60
    assert s["open_positions"] == 1 and s["tz"] == CFG.tz


def test_debate_feed_newest_first_with_outcomes(site):
    ids = site["ids"]
    feed = _json(site, "/api/debates")
    assert [d["id"] for d in feed] == [ids["open"], ids["fail"], ids["rej"], ids["ok"]]
    by = {d["id"]: d for d in feed}
    ok = by[ids["ok"]]
    assert (ok["symbol"], ok["trigger"], ok["action"], ok["confidence"], ok["status"]) == \
        ("BTCUSDT", "4h", "long", 0.7, "ok")
    assert ok["risk"] == {"ok": True, "reason": "ok"}
    assert ok["position"]["pnl"] == 0.5 and ok["position"]["close_reason"] == "tp"
    assert ok["score"]["first_touch"] == "tp" and ok["score"]["dir_h"] == 1
    assert by[ids["rej"]]["risk"] == {"ok": False, "reason": "rr_too_low"} and by[ids["rej"]]["position"] is None
    f = by[ids["fail"]]
    assert f["status"] == "failed" and "timeout" in f["error"] and f["action"] is None and f["risk"] is None


def test_debate_detail(site):
    d = _json(site, f"/api/debates/{site['ids']['ok']}")
    assert [t["role"] for t in d["transcript"]] == ROLE_ORDER
    assert all("input" not in t for t in d["transcript"])  # the prompt repeats features_text: not shipped
    assert d["transcript"][0]["output"]["argument"] == EVIL  # returned as data, unescaped, rendered via textContent
    assert d["decision"]["key_reasons"] == ["RSI hồi", "volume tăng"]
    assert d["features_text"] == "FEATURES BTC"
    assert d["risk"]["ok"] is True and d["risk"]["intent"]["qty"] == 0.5 and d["risk"]["intent"]["worst_case"] == 0.4
    assert d["positions"][0]["close_reason"] == "tp" and d["positions"][0]["fees"] == 0.05
    assert d["score"]["first_touch"] == "tp"
    f = _json(site, f"/api/debates/{site['ids']['fail']}")
    assert f["status"] == "failed" and "timeout" in f["error"] and f["decision"] is None and f["risk"] is None


def test_unknown_debate_and_path_are_404(site):
    for url in ("/api/debates/999999", "/api/debates/abc", "/nope"):
        with pytest.raises(urllib.error.HTTPError) as e:
            _get(site, url)
        assert e.value.code == 404


def test_stats(site):
    s = _json(site, "/api/stats")
    assert [p["cum"] for p in s["equity"]] == [pytest.approx(0.5)]
    assert len(s["daily"]) == 1 and s["daily"][0]["net"] == pytest.approx(0.5) and s["daily"][0]["floor"] == -1.0
    assert s["accuracy"]["horizon"]["k"] == 1 and s["accuracy"]["4h"]["n"] == 1
    assert s["accuracy_by_action"]["long"]["1h"]["n"] == 1
    assert s["calibration"] == [{"lo": 0.7, "hi": 0.8, "n": 1, "conf": 0.7, "hit": 1.0}]
    assert s["decision_mix"] == {"BTCUSDT": {"long": 1, "short": 0, "flat": 0},
                                 "ETHUSDT": {"long": 1, "short": 1, "flat": 0}}
    assert s["rejections"] == {"rr_too_low": 1}


def test_positions(site):
    p = _json(site, "/api/positions")
    assert [x["symbol"] for x in p["open"]] == ["ETHUSDT"] and p["open"][0]["take_profit"] == 52.0
    assert [x["pnl"] for x in p["closed"]] == [0.5] and p["closed"][0]["close_reason"] == "tp"


def test_page_is_self_contained_and_never_injects_html(site):
    status, ctype, body = _get(site, "/")
    html = body.decode("utf-8")
    assert status == 200 and ctype.startswith("text/html")
    assert not re.search(r"<(script|link|img|iframe)[^>]*\s(src|href)\s*=\s*[\"']?(https?:)?//", html, re.I)
    assert "@import" not in html and "url(http" not in html
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in html
    assert "textContent" in html


def test_db_is_never_modified(site):
    path = site["path"]
    wal = Path(str(path) + "-wal")
    before, mtime = path.read_bytes(), path.stat().st_mtime_ns
    wal_before = wal.stat().st_size if wal.exists() else 0
    for url in ("/", "/api/summary", "/api/debates", f"/api/debates/{site['ids']['ok']}", "/api/stats",
                "/api/positions"):
        _get(site, url)
    assert path.read_bytes() == before and path.stat().st_mtime_ns == mtime
    assert (wal.stat().st_size if wal.exists() else 0) <= wal_before


def test_missing_db_is_503_not_created(tmp_path):
    srv = make_server(tmp_path / "missing.sqlite", CFG, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/summary", timeout=5)
        assert e.value.code == 503
    finally:
        srv.shutdown()
        srv.server_close()
    assert not (tmp_path / "missing.sqlite").exists()


def test_cli_web_serves_without_taking_the_bot_lock(tmp_path, monkeypatch):
    import cdbot.web.server as server
    seen = {}
    monkeypatch.setattr(cli, "LOCKFILE", tmp_path / "bot.lock")
    monkeypatch.setattr(server, "serve",
                        lambda db_path, cfg, port, runner: seen.update(db=db_path, port=port, cwd=runner.cwd))
    cli.main(["web", "--port", "9999", "--db", str(tmp_path / "x.sqlite")])
    assert seen == {"db": tmp_path / "x.sqlite", "port": 9999, "cwd": str(cli.ROOT / "data" / "claude_cwd")}
    assert not (tmp_path / "bot.lock").exists()
