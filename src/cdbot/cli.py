import argparse
import asyncio
import logging
import logging.handlers
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from cdbot.app import ROOT, App, write_report
from cdbot.config import Config, load_config
from cdbot.debate.runner import ClaudeRunner
from cdbot.market.rest import BinanceRest
from cdbot.ops import keepawake
from cdbot.risk.ledger import day_bounds
from cdbot.stats.report import print_summary
from cdbot.storage.db import DB

KILL = ROOT / "data" / "KILL"
PIDFILE = ROOT / "data" / "bot.pid"  # read by scripts/watchdog.ps1
LOCKFILE = ROOT / "data" / "bot.lock"  # held for the life of `run`: one bot per DB


def _acquire_lock(path: Path):
    """Open file holding an exclusive non-blocking lock on `path`, or None if another process holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f  # the OS drops the lock when this process exits, however it exits


def _db(cfg: Config) -> DB:
    db = DB(ROOT / cfg.db_path)  # an absolute db_path stays as is
    db.init()
    return db


def _last_heartbeat_ms(path: Path) -> int | None:
    # read-only: never create the file or touch the schema of the live DB
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT MAX(ts) FROM events WHERE kind='heartbeat'").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _setup_logging() -> None:
    (ROOT / "data" / "logs").mkdir(parents=True, exist_ok=True)
    fh = logging.handlers.TimedRotatingFileHandler(ROOT / "data" / "logs" / "cdbot.log", when="midnight",
                                                   backupCount=30, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(), fh])
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per REST call is noise


async def _run(cfg: Config) -> None:
    db, rest = _db(cfg), BinanceRest()
    app = App(cfg, db, rest, ClaudeRunner(cwd=str(ROOT / "data" / "claude_cwd")))
    try:
        await app.run()
    finally:
        await rest.aclose()
        db.close()


def _day_ms(date: str, tz: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=ZoneInfo(tz)).timestamp() * 1000)


async def _report(cfg: Config, date_from: str | None, date_to: str | None) -> None:
    db, rest = _db(cfg), BinanceRest()
    try:
        z = ZoneInfo(cfg.tz)
        today = datetime.now(z).strftime("%Y-%m-%d")
        if date_from is None:  # default: since the bot first ran
            first = db.conn.execute("SELECT MIN(ts) FROM events").fetchone()[0]
            date_from = datetime.fromtimestamp(first / 1000, z).strftime("%Y-%m-%d") if first else today
        date_to = date_to or today
        start, end = _day_ms(date_from, cfg.tz), day_bounds(_day_ms(date_to, cfg.tz), cfg.tz)[1]
        # never report-YYYY-MM-DD.html: that name is the App's daily report, which skips existing files
        path = ROOT / "reports" / f"report-{date_from}_{date_to}-manual.html"
        print_summary(await write_report(db, rest, cfg, start, end, path))
        print(f"\nHTML: {path}")
    finally:
        await rest.aclose()
        db.close()


def main(argv: list[str] | None = None) -> None:
    if sys.stdout:  # None under pythonw
        sys.stdout.reconfigure(encoding="utf-8")  # report text is Vietnamese
    p = argparse.ArgumentParser(prog="cdbot")
    p.add_argument("--config", default=str(ROOT / "config.yaml"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("--mode", choices=["paper"], default="paper")
    rp = sub.add_parser("report")
    rp.add_argument("--from", dest="date_from")
    rp.add_argument("--to", dest="date_to")
    hp = sub.add_parser("heartbeat-age")
    hp.add_argument("--db")
    wp = sub.add_parser("web")
    wp.add_argument("--port", type=int, default=8787)
    wp.add_argument("--db")
    sub.add_parser("kill")
    sub.add_parser("unkill")
    a = p.parse_args(argv)

    if a.cmd == "kill":
        KILL.parent.mkdir(parents=True, exist_ok=True)
        KILL.touch()
        print(f"kill switch ON: {KILL}")
        return
    if a.cmd == "unkill":
        KILL.unlink(missing_ok=True)
        print("kill switch OFF")
        return
    cfg = load_config(a.config)
    if a.cmd == "heartbeat-age":
        last = _last_heartbeat_ms(Path(a.db) if a.db else ROOT / cfg.db_path)
        if last is None:
            print("none")
            sys.exit(1)
        print(int(time.time() - last / 1000))
        return
    if a.cmd == "web":  # read-only viewer: no bot lock, no DB.init()
        from cdbot.web import server
        server.serve(Path(a.db) if a.db else ROOT / cfg.db_path, cfg, a.port,
                     runner=ClaudeRunner(cwd=str(ROOT / "data" / "claude_cwd")))
        return
    if a.cmd == "report":
        asyncio.run(_report(cfg, a.date_from, a.date_to))
        return
    if cfg.mode != "paper":
        sys.exit("only paper mode is available in phase 1 (config.yaml mode must be 'paper')")
    lock = _acquire_lock(LOCKFILE)
    if lock is None:
        print(f"cdbot is already running (lock held: {LOCKFILE}); not starting a second bot")
        sys.exit(3)
    keepawake.enable()
    _setup_logging()
    PIDFILE.parent.mkdir(parents=True, exist_ok=True)
    pid = str(os.getpid())
    PIDFILE.write_text(pid)
    try:
        asyncio.run(_run(cfg))
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("stopped by user")
    finally:
        try:  # only our own pid: never delete the pid file of a bot started after us
            if PIDFILE.read_text().strip() == pid:
                PIDFILE.unlink()
        except OSError:
            pass
        lock.close()


if __name__ == "__main__":
    main()
