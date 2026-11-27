"""SQLite persistence. All timestamps are UTC epoch ms; JSON columns are TEXT (callers pass Python objects)."""
import json
import sqlite3
import time
from dataclasses import astuple, fields
from pathlib import Path

from cdbot.models import Candle, Position

_SCHEMA = """
CREATE TABLE IF NOT EXISTS debates(
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, ts INTEGER, trigger TEXT, features_text TEXT,
  transcript_json TEXT, decision_json TEXT, status TEXT, error TEXT, duration_ms INTEGER,
  usage_usd REAL, decision_price REAL, atr_1h REAL);
CREATE INDEX IF NOT EXISTS ix_debates_ts ON debates(ts);
CREATE TABLE IF NOT EXISTS risk_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, debate_id INTEGER, ok INTEGER, reason TEXT, intent_json TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, side TEXT, qty REAL, entry_price REAL, stop_loss REAL,
  take_profit REAL, opened_at INTEGER, expires_at INTEGER, fees REAL, funding REAL, status TEXT,
  exit_price REAL, closed_at INTEGER, close_reason TEXT, pnl REAL, debate_id INTEGER);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT, symbol TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS scores(
  debate_id INTEGER PRIMARY KEY, dir_1h INTEGER, dir_4h INTEGER, dir_h INTEGER, first_touch TEXT, scored_at INTEGER);
CREATE TABLE IF NOT EXISTS candles_1m(
  symbol TEXT, open_time INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(symbol, open_time));
"""
_POS_COLS = [f.name for f in fields(Position)]  # includes id first
_NO_ID = _POS_COLS[1:]


def _js(v):
    return v if v is None or isinstance(v, str) else json.dumps(v)


def _bool(v):
    return None if v is None else int(bool(v))


class DB:
    def __init__(self, path, readonly: bool = False):
        path = Path(path)
        if readonly:  # for viewers of a live DB: never create the file, the folder or the schema
            self.conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row

    def init(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def _exec(self, sql, args=()):
        cur = self.conn.execute(sql, args)
        self.conn.commit()
        return cur

    def insert_debate(self, symbol, ts, trigger, features_text, transcript_json, decision_json, status,
                      error, duration_ms, usage_usd, decision_price, atr_1h) -> int:
        return self._exec(
            "INSERT INTO debates(symbol,ts,trigger,features_text,transcript_json,decision_json,status,error,"
            "duration_ms,usage_usd,decision_price,atr_1h) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (symbol, ts, _js(trigger), features_text, _js(transcript_json), _js(decision_json), status, error,
             duration_ms, usage_usd, decision_price, atr_1h)).lastrowid

    def insert_risk_check(self, debate_id, ok, reason, intent_json, ts) -> None:
        self._exec("INSERT INTO risk_checks(debate_id,ok,reason,intent_json,ts) VALUES(?,?,?,?,?)",
                   (debate_id, _bool(ok), reason, _js(intent_json), ts))

    def upsert_position(self, p: Position) -> int:
        if not p.id:
            p.id = self._exec(
                f"INSERT INTO positions({','.join(_NO_ID)}) VALUES({','.join('?' * len(_NO_ID))})",
                astuple(p)[1:]).lastrowid
        else:
            cur = self._exec(f"UPDATE positions SET {','.join(c + '=?' for c in _NO_ID)} WHERE id=?",
                             (*astuple(p)[1:], p.id))
            if cur.rowcount == 0:  # id set but no row: insert with that id rather than lose the data
                self._exec(f"INSERT INTO positions({','.join(_POS_COLS)}) VALUES({','.join('?' * len(_POS_COLS))})",
                           astuple(p))
        return p.id

    @staticmethod
    def _pos(r) -> Position:
        return Position(**{c: r[c] for c in _POS_COLS})

    def open_positions(self) -> list[Position]:
        return [self._pos(r) for r in self.conn.execute("SELECT * FROM positions WHERE status='open' ORDER BY id")]

    def closed_positions_between(self, start_ms, end_ms) -> list[Position]:
        rows = self.conn.execute("SELECT * FROM positions WHERE closed_at>=? AND closed_at<? ORDER BY closed_at, id",
                                 (start_ms, end_ms))
        return [self._pos(r) for r in rows]

    def log_event(self, kind, symbol, detail, ts: int | None = None) -> None:
        self._exec("INSERT INTO events(ts,kind,symbol,detail) VALUES(?,?,?,?)",
                   (ts if ts is not None else int(time.time() * 1000), kind, symbol, _js(detail)))

    def last_heartbeat_ms(self) -> int | None:
        return self.conn.execute("SELECT MAX(ts) FROM events WHERE kind='heartbeat'").fetchone()[0]

    def unscored_debates(self, now_ms) -> list[sqlite3.Row]:
        # now_ms unused: horizon maturity is decided by the caller.
        return self.conn.execute(
            "SELECT * FROM debates d WHERE status='ok' AND NOT EXISTS(SELECT 1 FROM scores s WHERE s.debate_id=d.id) "
            "ORDER BY id").fetchall()

    def save_score(self, debate_id, dir_1h, dir_4h, dir_h, first_touch, scored_at) -> None:
        self._exec("INSERT OR REPLACE INTO scores VALUES(?,?,?,?,?,?)",
                   (debate_id, _bool(dir_1h), _bool(dir_4h), _bool(dir_h), first_touch, scored_at))

    def count_debates_between(self, start_ms, end_ms) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM debates WHERE ts>=? AND ts<?", (start_ms, end_ms)).fetchone()[0]

    def cache_1m(self, symbol, candles) -> None:
        self.conn.executemany("INSERT OR REPLACE INTO candles_1m VALUES(?,?,?,?,?,?,?)",
                              [(symbol, c.open_time, c.open, c.high, c.low, c.close, c.volume) for c in candles])
        self.conn.commit()

    def get_1m(self, symbol, start_ms, end_ms) -> list[Candle]:
        rows = self.conn.execute("SELECT * FROM candles_1m WHERE symbol=? AND open_time>=? AND open_time<? "
                                 "ORDER BY open_time", (symbol, start_ms, end_ms))
        return [Candle(r["open_time"], r["o"], r["h"], r["l"], r["c"], r["v"], r["open_time"] + 59_999) for r in rows]
