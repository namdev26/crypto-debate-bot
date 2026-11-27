"""Report: DB-only aggregation (sync), candle baselines (async, separate), terminal summary and self-contained HTML."""
import html
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from cdbot.config import RiskCfg
from cdbot.features import atr
from cdbot.risk.ledger import day_floor
from cdbot.stats.scoring import H, brier, calibration, first_touch, wilson

WARNING = "Mẫu nhỏ: xem khoảng tin cậy 95% trước khi kết luận."
_H4, _DAY, _1M_PER_DAY = 4 * H, 24 * H, 1440
_HB_GAP_MS = 120_000  # heartbeat every 60 s: a longer silence means the process was down or stalled
_FLOOR_REACHED = 0.01  # P - floor at or below this: the day's loss budget is used up


@dataclass
class Report:
    start_ms: int
    end_ms: int
    tz: str
    trading: dict
    prediction: dict
    rejections: dict
    ops: dict
    baselines: dict | None = None  # filled by the caller from `baselines()`; renderers cope with None


def _json(s):
    try:
        v = json.loads(s) if s else None
    except (TypeError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def _local_day(ts_ms, tz):
    return datetime.fromtimestamp(ts_ms / 1000, ZoneInfo(tz)).date()


def _group_stats(items) -> dict:
    n = len(items)
    pnls = [i["pnl"] for i in items]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p < 0]
    rs = [i["r"] for i in items if i["r"] is not None]
    slips = [i["slip_bps"] for i in items if i["slip_bps"] is not None]
    cum = peak = dd = 0.0
    for p in pnls:  # items arrive ordered by closed_at
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    fees, funding = sum(i["fees"] for i in items), sum(i["funding"] for i in items)
    net = sum(pnls)
    return {
        "n": n, "wins": len(wins), "win_rate": len(wins) / n if n else None, "win_ci": wilson(len(wins), n),
        "avg_win": sum(wins) / len(wins) if wins else None, "avg_loss": sum(losses) / len(losses) if losses else None,
        "expectancy_usd": net / n if n else None, "expectancy_r": sum(rs) / len(rs) if rs else None, "n_r": len(rs),
        "profit_factor": sum(wins) / -sum(losses) if losses else None,  # None: no losing trade (undefined)
        "net_pnl": net, "fees": fees, "funding": funding, "gross_pnl": net + fees - funding,  # pnl is net of both
        "max_drawdown": dd, "avg_slippage_bps": sum(slips) / len(slips) if slips else None, "n_slip": len(slips),
    }


def _by(items, key) -> dict:
    g = defaultdict(list)
    for i in items:
        g[i[key]].append(i)
    return {k: _group_stats(v) for k, v in sorted(g.items())}


def _daily(closed, tz, risk: RiskCfg) -> list[dict]:
    """Replay each local day's closes against the day floor, as the live DayLedger does."""
    days = defaultdict(list)
    for p in closed:  # ordered by closed_at
        days[_local_day(p.closed_at, tz)].append(p.pnl)
    out = []
    for day, pnls in sorted(days.items()):
        P = peak = 0.0
        margin = P - day_floor(peak, risk)
        for pnl in pnls:
            P = round(P + pnl, 8)
            peak = max(peak, P)
            margin = min(margin, P - day_floor(peak, risk))
        floor = day_floor(peak, risk)
        out.append({"day": day, "n": len(pnls), "net": P, "peak": peak, "floor": floor, "min_margin": margin,
                    "reached": margin <= _FLOOR_REACHED, "breached": margin < -1e-9})
    return out


def _trading(db, start_ms, end_ms, tz, risk: RiskCfg) -> dict:
    items = []
    closed = db.closed_positions_between(start_ms, end_ms)
    for p in closed:
        d = db.conn.execute("SELECT trigger, decision_price FROM debates WHERE id=?", (p.debate_id,)).fetchone()
        rc = db.conn.execute("SELECT intent_json FROM risk_checks WHERE debate_id=? AND ok=1 ORDER BY id LIMIT 1",
                             (p.debate_id,)).fetchone()
        wc = (_json(rc["intent_json"]) or {}).get("worst_case") if rc else None
        dp = d["decision_price"] if d else None
        slip = None
        if dp:  # positive = worse for the trader
            slip = (p.entry_price - dp) / dp * 1e4 * (1 if p.side == "long" else -1)
        trig = (d["trigger"] or "?").split(":")[0] if d else "?"
        items.append({"pnl": p.pnl, "fees": p.fees, "funding": p.funding, "side": p.side, "symbol": p.symbol,
                      "trigger": trig, "slip_bps": slip, "r": p.pnl / wc if wc and wc > 0 else None})
    floor_days = {_local_day(r["ts"], tz) for r in db.conn.execute(
        "SELECT ts FROM risk_checks WHERE reason='no_budget' AND ts>=? AND ts<?", (start_ms, end_ms))}
    open_at_end = [dict(r) for r in db.conn.execute(
        "SELECT symbol, side, qty, entry_price, fees, funding FROM positions "
        "WHERE opened_at<? AND (closed_at IS NULL OR closed_at>=?) ORDER BY id", (end_ms, end_ms))]
    return {**_group_stats(items), "floor_days": len(floor_days), "open_at_end": len(open_at_end),
            "open_positions": open_at_end, "daily": _daily(closed, tz, risk), "by_symbol": _by(items, "symbol"),
            "by_side": _by(items, "side"), "by_trigger": _by(items, "trigger")}


def _prediction(db, start_ms, end_ms) -> dict:
    rows = db.conn.execute(
        "SELECT d.decision_json, s.* FROM scores s JOIN debates d ON d.id=s.debate_id "
        "WHERE d.ts>=? AND d.ts<? AND d.status='ok'", (start_ms, end_ms)).fetchall()
    ok = [r for r in rows if r["first_touch"] != "unscorable"]  # unscorable never enters a denominator
    def acc_of(rs):
        out = {}
        for name, col in (("1h", "dir_1h"), ("4h", "dir_4h"), ("horizon", "dir_h")):
            v = [r[col] for r in rs if r[col] is not None]
            out[name] = {"n": len(v), "k": sum(v), "rate": sum(v) / len(v) if v else None, "ci": wilson(sum(v), len(v))}
        return out

    by_action = {a: acc_of([r for r in ok if (_json(r["decision_json"]) or {}).get("action") == a])
                 for a in ("long", "short", "flat")}
    pending = db.conn.execute(
        "SELECT COUNT(*) FROM debates d WHERE d.ts>=? AND d.ts<? AND d.status='ok' "
        "AND NOT EXISTS(SELECT 1 FROM scores s WHERE s.debate_id=d.id)", (start_ms, end_ms)).fetchone()[0]
    touch = {t: 0 for t in ("tp", "sl", "none")}
    probs, outs = [], []
    for r in ok:
        if r["first_touch"] in touch:
            touch[r["first_touch"]] += 1
            conf = (_json(r["decision_json"]) or {}).get("confidence")
            if isinstance(conf, (int, float)):
                probs.append(float(conf))
                outs.append(1 if r["first_touch"] == "tp" else 0)
    nt = sum(touch.values())
    return {"scored": len(ok), "unscorable": len(rows) - len(ok), "pending": pending,
            "accuracy": acc_of(ok), "accuracy_by_action": by_action, "first_touch": touch,
            "tp_rate": touch["tp"] / nt if nt else None, "tp_ci": wilson(touch["tp"], nt),
            "calibration": calibration(probs, outs), "brier": brier(probs, outs), "n_calibrated": len(probs)}


def _rejections(db, start_ms, end_ms) -> dict:
    by_reason, by_symbol = defaultdict(int), defaultdict(lambda: defaultdict(int))
    for r in db.conn.execute(
            "SELECT c.reason, d.symbol FROM risk_checks c LEFT JOIN debates d ON d.id=c.debate_id "
            "WHERE c.ok=0 AND COALESCE(c.reason,'?')!='flat' AND c.ts>=? AND c.ts<?", (start_ms, end_ms)):
        reason = r["reason"] or "?"  # "flat" is a decision to stay out, not a rejection
        by_reason[reason] += 1
        by_symbol[r["symbol"] or "?"][reason] += 1
    return {"total": sum(by_reason.values()), "by_reason": dict(sorted(by_reason.items())),
            "by_symbol": {s: dict(sorted(v.items())) for s, v in sorted(by_symbol.items())}}


def _ops(db, start_ms, end_ms) -> dict:
    ds = db.conn.execute("SELECT status, duration_ms, usage_usd FROM debates WHERE ts>=? AND ts<?",
                         (start_ms, end_ms)).fetchall()
    durs = [d["duration_ms"] for d in ds if d["duration_ms"] is not None]
    gaps = []
    hb = [r[0] for r in db.conn.execute("SELECT ts FROM events WHERE kind='heartbeat' AND ts>=? AND ts<? ORDER BY ts",
                                        (start_ms, end_ms))]
    gaps += [(a, b) for a, b in zip(hb, hb[1:]) if b - a > _HB_GAP_MS]
    for e in db.conn.execute("SELECT detail FROM events WHERE kind='reconnect' AND ts>=? AND ts<?", (start_ms, end_ms)):
        d = _json(e["detail"]) or {}
        try:
            gaps.append((max(int(d["gap_start_ms"]), start_ms), min(int(d["gap_end_ms"]), end_ms)))
        except (KeyError, TypeError, ValueError):
            pass
    merged = []  # union: per-symbol reconnects and heartbeat gaps of one outage overlap
    for a, b in sorted(g for g in gaps if g[1] > g[0]):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    down = sum(b - a for a, b in merged)
    return {"debates_ok": sum(d["status"] == "ok" for d in ds), "debates_failed": sum(d["status"] != "ok" for d in ds),
            "avg_duration_ms": sum(durs) / len(durs) if durs else None,
            "usage_usd": sum(d["usage_usd"] or 0.0 for d in ds), "downtime_ms": down, "downtime_count": len(merged)}


def aggregate(db, start_ms, end_ms, tz, risk: RiskCfg) -> Report:
    return Report(start_ms, end_ms, tz, _trading(db, start_ms, end_ms, tz, risk), _prediction(db, start_ms, end_ms),
                  _rejections(db, start_ms, end_ms), _ops(db, start_ms, end_ms))


async def _always_long(rest, db, symbol, start_ms, end_ms, c1h) -> dict:
    out = {"tp": 0, "sl": 0, "none": 0, "incomplete": 0, "skipped": 0}
    df = pd.DataFrame([{"t": c.open_time, "high": c.high, "low": c.low, "close": c.close} for c in c1h],
                      columns=["t", "high", "low", "close"])
    a, idx = atr(df, 14), {t: i for i, t in enumerate(df["t"])}
    for b in range(-(-start_ms // _H4) * _H4, end_ms, _H4):  # 4h boundaries; entry = the 1h close at b
        i = idx.get(b - H)
        if i is None or i < 14:  # ATR still warming up / candle missing
            out["skipped"] += 1
            continue
        entry, x = float(df["close"][i]), float(a[i])
        cs = db.get_1m(symbol, b, b + _DAY)
        if len(cs) < _1M_PER_DAY:
            db.cache_1m(symbol, await rest.klines_range(symbol, "1m", b, b + _DAY))
            cs = db.get_1m(symbol, b, b + _DAY)
        if len(cs) < _1M_PER_DAY:  # classify by maturity, never by outcome: partial windows are all excluded
            out["incomplete"] += 1
        else:
            out[first_touch("long", entry - x, entry + 1.5 * x, cs)] += 1
    n = out["tp"] + out["sl"] + out["none"]
    return {**out, "n": n, "tp_rate": out["tp"] / n if n else None, "tp_ci": wilson(out["tp"], n)}


async def baselines(rest, db, symbols, start_ms, end_ms) -> dict:
    """Buy-and-hold and 'always long' (SL=entry-1xATR, TP=entry+1.5xATR, 24h, candle-based, no fees) per symbol."""
    out = {}
    for s in symbols:
        c1h = await rest.klines_range(s, "1h", start_ms - 100 * H, end_ms)  # warm-up for ATR14
        c1h = [c for c in c1h if c.open_time < end_ms]  # Binance endTime is inclusive on open time
        win = [c for c in c1h if c.open_time >= start_ms]
        out[s] = {"buy_hold": win[-1].close / win[0].open - 1 if win else None,
                  "last_close": win[-1].close if win else None,
                  "always_long": await _always_long(rest, db, s, start_ms, end_ms, c1h)}
    return out


# ---- rendering: one list of (title, header, rows) feeds both the terminal and the HTML ----

def _f(v, spec=".2f"):
    return "n/a" if v is None else format(v, spec)


def _rate(k, n, ci):
    return "n=0: n/a" if not n else f"{k}/{n} = {k / n:.1%} [{ci[0]:.1%}–{ci[1]:.1%}]"


def _group_rows(groups):
    return [[k, g["n"], _rate(g["wins"], g["n"], g["win_ci"]), _f(g["net_pnl"]), _f(g["expectancy_usd"]),
             _f(g["expectancy_r"], ".3f"), _f(g["profit_factor"])] for k, g in groups.items()]


def _open_rows(t, baselines):
    rows = []
    for p in t["open_positions"]:
        mark = ((baselines or {}).get(p["symbol"]) or {}).get("last_close")
        sign = 1 if p["side"] == "long" else -1
        upnl = None if mark is None else sign * p["qty"] * (mark - p["entry_price"]) + p["funding"] - p["fees"]
        rows.append([p["symbol"], p["side"], p["qty"], p["entry_price"], _f(mark, ""), _f(upnl, ".4f")])
    return rows


def _sections(r: Report) -> list[tuple[str, list[str], list[list]]]:
    t, p, o = r.trading, r.prediction, r.ops
    kv = ["Chỉ số", "Giá trị"]
    grp = ["Nhóm", "Số lệnh", "Tỉ lệ thắng [95% CI]", "PnL ròng", "Expectancy USD", "Expectancy R", "Profit factor"]
    s = [("Giao dịch", kv, [
        ["Số lệnh đã đóng", t["n"]], ["Tỉ lệ thắng [Wilson 95%]", _rate(t["wins"], t["n"], t["win_ci"])],
        ["Lãi trung bình (lệnh thắng)", _f(t["avg_win"])], ["Lỗ trung bình (lệnh thua)", _f(t["avg_loss"])],
        ["Expectancy (USD/lệnh)", _f(t["expectancy_usd"], ".4f")],
        ["Expectancy (R/lệnh)", f"{_f(t['expectancy_r'], '.3f')} (n={t['n_r']} lệnh có worst_case)"],
        ["Profit factor", _f(t["profit_factor"])], ["PnL gộp (trước phí và funding)", _f(t["gross_pnl"], ".4f")],
        ["Tổng phí", _f(t["fees"], ".4f")], ["Tổng funding (+ nhận / - trả)", _f(t["funding"], ".4f")],
        ["PnL ròng (sau phí và funding)", _f(t["net_pnl"], ".4f")], ["Max drawdown", _f(t["max_drawdown"], ".4f")],
        ["Số ngày có lệnh bị từ chối vì hết ngân sách (no_budget)", t["floor_days"]],
        ["Vị thế còn mở lúc kết thúc kỳ", t["open_at_end"]],
        ["Chênh lệch giá quyết định → giá khớp (bps, + là bất lợi)",
         f"{_f(t['avg_slippage_bps'])} (n={t['n_slip']})"]]),
        ("PnL theo ngày so với sàn ngày", ["Ngày", "Số lệnh", "PnL ròng", "Đỉnh", "Sàn cuối ngày",
                                           "P − sàn thấp nhất", "Chạm sàn (hết ngân sách)", "Thủng sàn"],
         [[str(d["day"]), d["n"], _f(d["net"], ".4f"), _f(d["peak"], ".4f"), _f(d["floor"]),
           _f(d["min_margin"], ".4f"), "có" if d["reached"] else "không", "CÓ" if d["breached"] else "không"]
          for d in t["daily"]]),
        ("Vị thế chưa chốt lúc kết thúc kỳ (định giá theo giá đóng nến 1h cuối, sau phí đã trả và funding)",
         ["Cặp", "Chiều", "Khối lượng", "Giá vào", "Giá đánh dấu", "PnL chưa chốt"], _open_rows(t, r.baselines)),
        ("Theo cặp", grp, _group_rows(t["by_symbol"])), ("Theo chiều", grp, _group_rows(t["by_side"])),
        ("Theo nguồn kích hoạt", grp, _group_rows(t["by_trigger"]))]
    s.append(("Độ chính xác dự đoán", ["Mốc", "Đúng hướng [95% CI]"],
              [[k, _rate(v["k"], v["n"], v["ci"])] for k, v in p["accuracy"].items()]
              + [["Đã chấm", p["scored"]], ["Không chấm được (loại khỏi mẫu số)", p["unscorable"]],
                 ["Chưa đến hạn chấm (ok, chưa có điểm)", p["pending"]]]))
    s.append(("Đúng hướng theo hành động", ["Hành động", "1h", "4h", "horizon"],
              [[a, *(_rate(v[k]["k"], v[k]["n"], v[k]["ci"]) for k in ("1h", "4h", "horizon"))]
               for a, v in p["accuracy_by_action"].items()]))
    ft = p["first_touch"]
    s.append(("SL/TP chạm trước (long/short)", ["Kết quả", "Số lượng"],
              [["tp", ft["tp"]], ["sl", ft["sl"]], ["none", ft["none"]],
               ["Tỉ lệ TP [95% CI]", _rate(ft["tp"], sum(ft.values()), p["tp_ci"])]]))
    s.append((f"Hiệu chỉnh độ tin cậy (Brier = {_f(p['brier'], '.4f')}, n={p['n_calibrated']})",
              ["Nhóm confidence", "n", "Confidence TB", "Tỉ lệ TP thực tế"],
              [[f"{lo:.1f}–{hi:.1f}", n, f"{c:.2f}", f"{a:.2f}"] for lo, hi, n, c, a in p["calibration"]]))
    rj = r.rejections
    s.append((f"Từ chối ({rj['total']})", ["Lý do", "Số lần"], [[k, v] for k, v in rj["by_reason"].items()]))
    s.append(("Từ chối theo cặp", ["Cặp", "Lý do: số lần"],
              [[k, ", ".join(f"{a}: {b}" for a, b in v.items())] for k, v in rj["by_symbol"].items()]))
    avg_s = None if o["avg_duration_ms"] is None else o["avg_duration_ms"] / 1000
    s.append(("Vận hành", kv, [
        ["Tranh luận ok / lỗi", f"{o['debates_ok']} / {o['debates_failed']}"],
        ["Thời gian trung bình (s)", _f(avg_s, ".1f")], ["Tổng usage (USD)", _f(o["usage_usd"], ".4f")],
        ["Tổng thời gian mất dữ liệu (phút)", f"{_f(o['downtime_ms'] / 60000, '.1f')} ({o['downtime_count']} lần)"]]))
    if r.baselines is None:
        s.append(("Mốc so sánh", kv, [["Trạng thái", "chưa tính (cần dữ liệu nến từ mạng)"]]))
    else:
        rows = []
        for sym, b in r.baselines.items():
            a = b["always_long"]
            rows.append([sym, "n/a" if b["buy_hold"] is None else f"{b['buy_hold']:+.2%}",
                         f"{a['tp']}/{a['sl']}/{a['none']} ({a['incomplete']})", _rate(a["tp"], a["n"], a["tp_ci"])])
        s.append(("Mốc so sánh (nến, không phí)",
                  ["Cặp", "Buy-and-hold", "Luôn long: tp/sl/none (chưa đủ 24h)", "Tỉ lệ TP [95% CI]"], rows))
    return s


def _title(r: Report) -> str:
    z = ZoneInfo(r.tz)

    def d(ms):
        return datetime.fromtimestamp(ms / 1000, z).strftime("%Y-%m-%d %H:%M")
    return f"Báo cáo cdbot {d(r.start_ms)} → {d(r.end_ms)} ({r.tz})"


def print_summary(r: Report) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # legacy Windows codepages must not crash the report
    print(f"{_title(r)}\n!! {WARNING}")
    for title, _head, rows in _sections(r):
        print(f"\n== {title} ==")
        for row in rows or [["(không có)"]]:
            print("  " + " | ".join(str(c) for c in row))


def render_html(r: Report, path) -> None:
    e = html.escape
    parts = [f'<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>{e(_title(r))}</title><style>'
             "body{font-family:sans-serif;margin:2em;max-width:60em}table{border-collapse:collapse;margin-bottom:1.5em}"
             "td,th{border:1px solid #bbb;padding:.3em .7em;text-align:left}th{background:#eee}"
             ".warn{background:#fff3cd;border:1px solid #e0a800;padding:.7em;font-weight:bold}"
             f'</style></head><body><h1>{e(_title(r))}</h1><p class="warn">{e(WARNING)}</p>']
    for title, head, rows in _sections(r):
        parts.append(f"<h2>{e(title)}</h2><table><tr>{''.join(f'<th>{e(h)}</th>' for h in head)}</tr>")
        parts += [f"<tr>{''.join(f'<td>{e(str(c))}</td>' for c in row)}</tr>" for row in rows]
        parts.append("</table>")
    parts.append("</body></html>")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(parts))
