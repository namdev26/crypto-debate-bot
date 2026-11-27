"""Local read-only dashboard: one self-contained page + JSON API over the bot's SQLite file. Binds 127.0.0.1 only."""
import asyncio
import json
import os
import re
import sqlite3
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cdbot.config import Config
from cdbot.market.rest import BinanceRest
from cdbot.risk.ledger import DayLedger, day_bounds
from cdbot.stats.report import aggregate
from cdbot.storage.db import DB
from cdbot.web import translate
from cdbot.web.reality import reality

PAGE = Path(__file__).with_name("page.html")
_ALIVE_S = 120  # heartbeat every 60 s; same threshold as the report's downtime gaps
_FEED_LIMIT = 200
_CLOSED_LIMIT = 50
_ROLE_KEYS = ("role", "model", "output", "error", "attempts", "duration_ms")  # "input" repeats features_text


def _load(s):
    try:
        return json.loads(s) if s else None
    except (TypeError, ValueError):
        return None


def _now():
    return int(time.time() * 1000)


def _agg(db, cfg, now):
    return aggregate(db, 0, now + 1, cfg.tz, cfg.risk)


def summary(db: DB, cfg: Config, now: int) -> dict:
    closed = db.closed_positions_between(0, 2**62)
    net = sum(p.pnl or 0.0 for p in closed)
    ledger = DayLedger(cfg.risk, cfg.tz)
    ledger.rebuild(db, now)
    start, end = day_bounds(now, cfg.tz)
    r = _agg(db, cfg, now)
    t, acc = r.trading, r.prediction["accuracy"]["horizon"]
    hb = db.last_heartbeat_ms()
    age = None if hb is None else max(0, (now - hb) // 1000)
    return {
        "now_ms": now, "tz": cfg.tz, "initial_balance": cfg.paper.initial_balance,
        "balance": cfg.paper.initial_balance + net, "net_pnl": net,
        "today": {"pnl": ledger.P, "peak": ledger.peak, "floor": ledger.floor, "budget": ledger.budget()},
        "win": {"n": t["n"], "wins": t["wins"], "rate": t["win_rate"], "ci": t["win_ci"]},
        "accuracy": acc,
        "debates_today": {
            "total": db.count_debates_between(start, end),
            "failed": db.conn.execute("SELECT COUNT(*) FROM debates WHERE ts>=? AND ts<? AND status!='ok'",
                                      (start, end)).fetchone()[0]},
        "heartbeat": {"last_ms": hb, "age_s": age, "alive": age is not None and age < _ALIVE_S},
        "open_positions": len(db.open_positions()),
        "max_positions": cfg.risk.max_positions,
    }


def _risk(row):
    return None if row is None else {"ok": bool(row["ok"]), "reason": row["reason"]}


def _score(row):
    return None if row is None else {k: row[k] for k in ("dir_1h", "dir_4h", "dir_h", "first_touch")}


def debates(db: DB, limit: int = _FEED_LIMIT) -> list[dict]:
    out = []
    for d in db.conn.execute("SELECT id, ts, symbol, trigger, status, error, decision_json FROM debates "
                             "ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall():
        dec = _load(d["decision_json"]) or {}
        rc = db.conn.execute("SELECT ok, reason FROM risk_checks WHERE debate_id=? ORDER BY id DESC LIMIT 1",
                             (d["id"],)).fetchone()
        pos = db.conn.execute("SELECT status, pnl, close_reason FROM positions WHERE debate_id=? ORDER BY id LIMIT 1",
                              (d["id"],)).fetchone()
        sc = db.conn.execute("SELECT * FROM scores WHERE debate_id=?", (d["id"],)).fetchone()
        out.append({"id": d["id"], "ts": d["ts"], "symbol": d["symbol"], "trigger": d["trigger"],
                    "status": d["status"], "error": d["error"], "action": dec.get("action"),
                    "confidence": dec.get("confidence"), "risk": _risk(rc),
                    "position": dict(pos) if pos else None, "score": _score(sc)})
    return out


def debate(db: DB, debate_id: int) -> dict | None:
    d = db.conn.execute("SELECT * FROM debates WHERE id=?", (debate_id,)).fetchone()
    if d is None:
        return None
    rc = db.conn.execute("SELECT * FROM risk_checks WHERE debate_id=? ORDER BY id DESC LIMIT 1",
                         (debate_id,)).fetchone()
    transcript = _load(d["transcript_json"])
    return {
        **{k: d[k] for k in ("id", "ts", "symbol", "trigger", "status", "error", "duration_ms", "usage_usd",
                             "decision_price", "atr_1h", "features_text")},
        "decision": _load(d["decision_json"]),
        "transcript": [{k: t.get(k) for k in _ROLE_KEYS} for t in transcript if isinstance(t, dict)]
        if isinstance(transcript, list) else [],
        "risk": None if rc is None else {**_risk(rc), "intent": _load(rc["intent_json"]), "ts": rc["ts"]},
        "positions": [dict(p) for p in db.conn.execute("SELECT * FROM positions WHERE debate_id=? ORDER BY id",
                                                        (debate_id,))],
        "score": _score(db.conn.execute("SELECT * FROM scores WHERE debate_id=?", (debate_id,)).fetchone()),
    }


def stats(db: DB, cfg: Config, now: int) -> dict:
    r = _agg(db, cfg, now)
    cum, equity = 0.0, []
    for p in db.closed_positions_between(0, 2**62):
        cum += p.pnl or 0.0
        equity.append({"ts": p.closed_at, "pnl": p.pnl, "cum": cum, "symbol": p.symbol})
    mix = defaultdict(lambda: {"long": 0, "short": 0, "flat": 0})
    for d in db.conn.execute("SELECT symbol, decision_json FROM debates WHERE status='ok' ORDER BY symbol"):
        a = (_load(d["decision_json"]) or {}).get("action")
        if a in ("long", "short", "flat"):
            mix[d["symbol"]][a] += 1
    p = r.prediction
    return {
        "equity": equity,
        "daily": [{**d, "day": str(d["day"])} for d in r.trading["daily"]],
        "accuracy": p["accuracy"], "accuracy_by_action": p["accuracy_by_action"],
        "calibration": [{"lo": lo, "hi": hi, "n": n, "conf": c, "hit": a} for lo, hi, n, c, a in p["calibration"]],
        "brier": p["brier"], "scored": p["scored"], "pending": p["pending"], "unscorable": p["unscorable"],
        "decision_mix": dict(mix), "rejections": r.rejections["by_reason"],
    }


def positions(db: DB) -> dict:
    return {"open": [dict(r) for r in db.conn.execute("SELECT * FROM positions WHERE status='open' ORDER BY id")],
            "closed": [dict(r) for r in db.conn.execute(
                "SELECT * FROM positions WHERE status!='open' ORDER BY closed_at DESC, id DESC LIMIT ?",
                (_CLOSED_LIMIT,))]}


class _Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # on Windows SO_REUSEADDR would let a second server share the port


def make_server(db_path, cfg: Config, port: int = 8787, runner=None, rest_factory=BinanceRest,
                cache_path=None) -> ThreadingHTTPServer:
    """runner: a ClaudeRunner-like object for translation (None: translation off). The cache file is the web's
    own DB (candles, translations), next to the bot's DB by default; the bot's DB is only ever opened read-only."""
    db_path = Path(db_path)
    cache_path = Path(cache_path) if cache_path else db_path.with_name("web_cache.sqlite")
    translator = translate.Translator(runner, cfg.debate.fallback_model) if runner else None

    def _reality(d, now):
        async def go():
            rest = rest_factory()
            try:
                return await reality(d, d["decision"], cache, rest, now)
            finally:
                await rest.aclose()
        cache = _open_cache()
        try:
            return asyncio.run(go())
        finally:
            cache.close()

    def _translation(d, now):
        if translator is None:
            return {"status": "failed", "error": "chức năng dịch chưa bật"}
        cache = _open_cache()
        try:
            return translator.translate(d, cache)
        finally:
            cache.close()

    def _open_cache():
        c = DB(cache_path)
        c.init()
        c.conn.execute(translate.DDL)
        return c

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet: one line per 15 s refresh is noise
            pass

        def _send(self, code, body: bytes, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8")

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/":
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            routes = {"/api/summary": lambda db, now: summary(db, cfg, now), "/api/debates": lambda db, now: debates(db),
                      "/api/stats": lambda db, now: stats(db, cfg, now), "/api/positions": lambda db, now: positions(db)}
            m = re.fullmatch(r"/api/debates/(\d+)(?:/(reality|translation))?", path)
            fn = routes.get(path) or (m and (lambda db, now: debate(db, int(m.group(1)))))
            if not fn:
                return self._json(404, {"error": "not found"})
            try:
                db = DB(db_path, readonly=True)
            except sqlite3.Error as e:
                return self._json(503, {"error": f"không mở được DB: {e}"})
            now = _now()
            try:
                out = fn(db, now)
            except sqlite3.Error as e:  # e.g. a fresh file before the bot created the schema
                return self._json(503, {"error": f"lỗi đọc DB: {e}"})
            finally:
                db.close()  # before any slow network / claude call
            if m and m.group(2) and out is not None:
                try:
                    out = (_reality if m.group(2) == "reality" else _translation)(out, now)
                except sqlite3.Error as e:
                    return self._json(503, {"error": f"lỗi cache web: {e}"})
            return self._json(200, out) if out is not None else self._json(404, {"error": "not found"})

    return _Server(("127.0.0.1", port), Handler)


def serve(db_path, cfg: Config, port: int = 8787, runner=None) -> None:
    srv = make_server(db_path, cfg, port, runner=runner)
    print(f"cdbot dashboard: http://127.0.0.1:{srv.server_address[1]}/  (Ctrl+C để dừng)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
