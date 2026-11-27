# Crypto Debate Bot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bot đọc dữ liệu Binance USDT-M Futures realtime, cho nhiều vai Claude tranh luận (qua `claude -p` dùng gói Ultra) để ra Decision. RiskGuard bằng code cố định bảo đảm sàn ngày (−1 USD, có khoá lãi). Bot giao dịch giả lập trên giá thật trong 7 ngày và báo cáo lãi/lỗ cùng độ chính xác. LiveBroker và duyệt lệnh qua Telegram được viết sẵn nhưng tắt.

**Architecture:** Một tiến trình asyncio:

```
WS stream → MarketState → trigger khi đóng nến → features (văn bản)
  → debate (claude -p tuần tự) → RiskGuard → Approver → Broker → SQLite → stats/report
```

Mọi phần liên quan đến tiền là hàm thuần tuý, có test bằng số cụ thể.

**Tech Stack:** Python 3.11 (`py -3.11`), `httpx`, `websockets`, `pandas`, `pyyaml`, `tzdata`, `pytest`, `pytest-asyncio`, `respx`; SQLite (stdlib `sqlite3`); Claude Code CLI 2.1.328.

**Spec:** `docs/superpowers/specs/2026-11-27-crypto-debate-bot-design.md`

## Global Constraints

- Python 3.11. Venv tại `.venv`, tạo bằng `py -3.11 -m venv .venv`. Chạy test bằng `.venv/Scripts/python -m pytest`.
- Cặp `BTCUSDT, ETHUSDT, SOLUSDT`. USDT-M Futures, isolated, đòn bẩy tối đa `3`. Vốn giả lập `100` USDT.
- Ngày tính theo `Asia/Ho_Chi_Minh`, đổi ngày lúc 00:00. DB lưu mọi thời điểm theo UTC, dạng epoch ms.
- Phí taker `0.0005`, maker `0.0002`, trượt giá `0.0002`.
- Bộ lọc của sàn (`minNotional`, `stepSize`, `tickSize`) luôn đọc từ `exchangeInfo`, không hard-code.
- Sàn ngày:
  - `floor = -1.0` nếu `peak < 1.0`
  - ngược lại `floor = max(1.0, 1.0 * floor(0.10 * peak))`
  - `safety_factor = 0.85`, `risk_per_trade = 0.40`
- RiskGuard:
  - Khoảng cách SL nằm trong `[0.3, 3.0] × ATR14(1h)`, R:R `≥ 1.2`
  - Tối đa `2` vị thế mở, `1` vị thế mỗi cặp
- Trigger:
  - Nến 4h đóng: luôn tranh luận
  - Nến 1h đóng: chỉ khi có setup (RSI `<30` hoặc `>70`, volume `>2×` trung bình 20 nến, phá đỉnh/đáy 20 nến, EMA20 cắt EMA50)
  - Tối đa `40` lượt tranh luận mỗi ngày
- Debate:
  - Thứ tự vai: bull, bear, bull_rebuttal, bear_rebuttal, contrarian, risk, judge. Số vòng phản bác `1`.
  - Timeout `180`s mỗi vai, thử lại `1` lần
  - Model `opus`, fallback `sonnet`, effort `medium`
- Dữ liệu được coi là cũ nếu quá `60`s không có tick. Kết nối WebSocket lại chủ động sau `23`h.
- Lệnh `claude -p` **bắt buộc** có các flag sau (đã kiểm tra là dùng được gói Ultra và không nạp hook/plugin):
  ```
  --setting-sources project --strict-mcp-config --disable-slash-commands --tools ""
  --no-session-persistence --output-format json
  ```
  cùng với `--json-schema`, `--system-prompt`, `--model`, `--fallback-model`, `--effort`.
  - Chạy trong thư mục trống `data/claude_cwd/`.
  - **Không dùng `--bare`**, vì nó bỏ qua OAuth và lời gọi sẽ báo "Not logged in".
- Heartbeat mỗi `60`s. Watchdog chạy mỗi `5` phút và khởi động lại bot nếu heartbeat cũ hơn `3` phút.
- Không ghi API key hoặc secret vào log. Không commit file `.env`.

## Review Focus

1. **Khởi động lại khi đang có vị thế mở.** Mong đợi:
   - Vị thế được nạp lại và SL/TP vẫn hoạt động.
   - `P` và `peak` của hôm nay được **tính lại từ DB**, không về 0. Nếu về 0, sàn sẽ bị nới ra.
   - Test nằm ở Task 7 (`test_ledger_rebuilt_from_db`) và Task 12 (`test_restart_restores_positions_and_ledger`).
2. **Mất WebSocket trong khi có vị thế.** Khi kết nối lại, dùng nến 1 phút để xét SL/TP trong khoảng bị mất. Nếu cả hai cùng bị chạm thì tính SL. Nếu nến mở gap qua SL thì khớp ở giá open. Test ở Task 9 (`test_gap_reconcile_*`).
3. **Claude trả Decision lỗi**: SL sai phía, thiếu TP, horizon > 24, confidence ngoài [0,1], giá vô lý. Mong đợi: bị từ chối với lý do rõ ràng, vẫn lưu lại, bot không crash. Test ở Task 8 (`test_rejects_malformed_decisions`).
4. **Vị thế mở qua nửa đêm giờ Việt Nam (17:00 UTC).** Mong đợi: `P`, `peak` và sàn được đặt lại, worst-case của vị thế còn mở tính vào ngày mới, PnL ghi vào ngày đóng lệnh. Test ở Task 7 (`test_midnight_rollover_vn`).
5. **Claude CLI lỗi kéo dài** (hết lượt, `is_error`, exit ≠ 0, timeout). Mong đợi: lượt tranh luận có `status=failed`, có ghi event, stream và quản lý vị thế vẫn chạy, báo cáo đếm số lỗi. Test ở Task 6 (`test_runner_failure_modes`) và Task 12 (`test_pipeline_survives_claude_failure`).

---

## File Structure

```
crypto-debate-bot/
  pyproject.toml            deps + pytest config (asyncio_mode=auto, marker "live")
  config.yaml               toàn bộ tham số ở Global Constraints
  src/cdbot/
    config.py               load YAML → dataclass Config
    models.py               dataclass dùng chung (Candle, Quote, SymbolFilters, Decision, OrderIntent, Position, RiskVerdict)
    market/rest.py          BinanceRest: klines, exchange_info, open_interest, depth, premium_index
    market/state.py         MarketState: nến đã đóng, quote, last trade, mark/funding, stale
    market/stream.py        MarketStream: combined WS, reconnect, backfill, callbacks
    features.py             chỉ báo + build_features + render_features
    trigger.py              should_debate
    storage/db.py           schema SQLite + hàm đọc/ghi
    debate/schemas.py       JSON schema cho từng vai
    debate/prompts.py       system prompt cho từng vai
    debate/runner.py        ClaudeRunner (subprocess) + FakeClaudeRunner
    debate/orchestrator.py  run_debate
    risk/ledger.py          day_floor, DayLedger
    risk/guard.py           evaluate (kiểm tra + tính khối lượng)
    broker/base.py          Broker Protocol
    broker/paper.py         PaperBroker
    broker/live.py          LiveBroker (GĐ2)
    approval/base.py        Approver Protocol + AutoApprover
    approval/telegram.py    TelegramApprover (GĐ2)
    stats/scoring.py        first_touch, direction_correct, wilson, brier, calibration
    stats/report.py         aggregate, baselines, render_html, print_summary
    app.py                  App: nối các thành phần, timers, kill switch
    cli.py                  bot run|report|kill|unkill
    ops/keepawake.py        SetThreadExecutionState
  scripts/watchdog.ps1      kiểm tra heartbeat và khởi động lại
  scripts/install_watchdog.ps1  đăng ký Task Scheduler
  tests/…                   mirror theo module; tests/fixtures/*.json
```

---

## GIAI ĐOẠN 1

### Task 1: Scaffold, config, models

**Files:**
- Create: `pyproject.toml`, `config.yaml`, `.gitignore` (gồm `.venv/ data/ reports/ .env`), `src/cdbot/__init__.py`, `src/cdbot/config.py`, `src/cdbot/models.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `load_config(path: str = "config.yaml") -> Config`. `Config` có các mục con:
    - `symbols: list[str]`
    - `paper: PaperCfg(initial_balance, taker_fee, maker_fee, slippage)`
    - `risk: RiskCfg(loss_floor, lock_threshold, lock_ratio, lock_step, safety_factor, risk_per_trade, sl_atr_min, sl_atr_max, min_rr, max_positions, max_leverage)`
    - `trigger: TriggerCfg(rsi_low, rsi_high, vol_mult, swing_lookback, max_debates_per_day)`
    - `debate: DebateCfg(model, fallback_model, effort, rounds, timeout_s, retries, role_models: dict[str,str])`
    - `market: MarketCfg(stale_s, reconnect_hours, backfill_limit)`
    - `tz: str`, `db_path: str`, `mode: str` ("paper" | "live")
  - `models.py`, dataclass frozen trừ khi ghi khác:
    - `Candle(open_time:int, open:float, high:float, low:float, close:float, volume:float, close_time:int)`
    - `Quote(bid:float, ask:float, ts:int)`
    - `SymbolFilters(symbol:str, min_notional:float, step_size:float, tick_size:float)`
    - `Decision(action:str, confidence:float, stop_loss:float|None, take_profit:float|None, horizon_hours:int, key_reasons:list[str], invalidation:str)`
    - `OrderIntent(intent_id:str, symbol:str, side:str, qty:float, entry_est:float, stop_loss:float, take_profit:float, horizon_hours:int, worst_case:float, debate_id:int)`
    - `Position` (mutable): `id, symbol, side, qty, entry_price, stop_loss, take_profit, opened_at, expires_at, fees, funding, status, exit_price, closed_at, close_reason, pnl`
    - `RiskVerdict(ok:bool, reason:str, intent:OrderIntent|None)`

- [ ] **Step 1:** Tạo venv rồi cài dependency: `py -3.11 -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"`. Dependency gồm `httpx websockets pandas pyyaml tzdata`. Nhóm dev gồm `pytest pytest-asyncio respx`. Đặt `asyncio_mode=auto`, đăng ký marker `live`, và bỏ qua marker này khi chạy mặc định (`-m "not live"`).
- [ ] **Step 2: Viết test (sẽ fail)** `test_config_defaults`:

```python
def test_config_defaults():
    c = load_config("config.yaml")
    assert c.symbols == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    assert c.paper.initial_balance == 100 and c.paper.taker_fee == 0.0005
    assert c.paper.maker_fee == 0.0002 and c.paper.slippage == 0.0002
    assert c.risk.safety_factor == 0.85 and c.risk.risk_per_trade == 0.40
    assert c.risk.loss_floor == -1.0 and c.risk.lock_ratio == 0.10
    assert c.risk.max_leverage == 3 and c.trigger.max_debates_per_day == 40
    assert c.debate.timeout_s == 180 and c.debate.model == "opus"
    assert c.tz == "Asia/Ho_Chi_Minh" and c.mode == "paper"
```

- [ ] **Step 3:** Chạy `pytest tests/test_config.py -v`. Kết quả đúng: FAIL vì import lỗi.
- [ ] **Step 4:** Viết `config.yaml` với đúng các giá trị ở Global Constraints. Viết `load_config` và các dataclass trong `models.py`.
- [ ] **Step 5:** Chạy lại. Kết quả đúng: PASS.
- [ ] **Step 6:** `git add -A && git commit -m "chore: scaffold, config, shared models"`

### Task 2: Binance REST client

**Files:**
- Create: `src/cdbot/market/rest.py`
- Test: `tests/market/test_rest.py`, fixtures `tests/fixtures/exchange_info.json`, `klines_1h.json`. Fixture lấy từ API thật bằng script một lần, chỉ giữ 3 cặp.

**Interfaces:**
- Produces: `class BinanceRest(base_url="https://fapi.binance.com", client: httpx.AsyncClient|None=None)` với các method async:
  - `klines(symbol, interval, limit=500, start_ms=None, end_ms=None) -> list[Candle]`: chỉ trả nến **đã đóng**, tức `close_time < now_ms`.
  - `exchange_filters(symbols) -> dict[str, SymbolFilters]`
  - `open_interest(symbol) -> float`
  - `depth(symbol, limit=5) -> tuple[list[tuple[float,float]], list[tuple[float,float]]]`
  - `premium_index(symbol) -> tuple[float, float, int]`: (mark, funding_rate, next_funding_ms)
  - `klines_range(symbol, interval, start_ms, end_ms) -> list[Candle]`: tự phân trang với limit 1500.

- [ ] **Step 1: Viết test (sẽ fail)**, dùng `respx` để giả HTTP:
  - `test_exchange_filters_parse`: BTCUSDT → `min_notional == 50.0`, `step_size == 0.001`, `tick_size == 0.1`. ETHUSDT → `20.0, 0.001, 0.01`.
  - `test_klines_drops_open_candle`: fixture có nến cuối với `close_time` ở tương lai. Kết quả không chứa nến đó.
  - `test_klines_range_paginates`: hai trang 1500 + 10 nến cho ra 1510 `Candle`, không trùng `open_time`.
  - `@pytest.mark.live test_live_smoke`: gọi thật `exchange_filters(["BTCUSDT"])` và `klines("BTCUSDT","1h",5)`.
- [ ] **Step 2:** Chạy `pytest tests/market/test_rest.py -v`. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết `BinanceRest`. Khi gặp HTTP 429 hoặc 418 thì chờ theo header `Retry-After` rồi thử lại, tối đa 3 lần.
- [ ] **Step 4:** Chạy `pytest tests/market/test_rest.py -v` và `pytest -m live tests/market/test_rest.py`. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(market): binance REST client`

### Task 3: MarketState + MarketStream

**Files:**
- Create: `src/cdbot/market/state.py`, `src/cdbot/market/stream.py`
- Test: `tests/market/test_state.py`, `tests/market/test_stream.py`

**Interfaces:**
- Consumes: `BinanceRest.klines`, `Candle`, `Quote`.
- Produces:
  - `class MarketState(symbol, maxlen=600)`:
    - Thuộc tính: `candles: dict[str, deque[Candle]]` (key `"1h"`, `"4h"`), `quote: Quote|None`, `last_trade: tuple[float,int]|None`, `mark: float`, `funding_rate: float`, `next_funding_ms: int`, `last_tick_ms: int`
    - `apply_message(msg: dict) -> list[Event]`: nhận một message của combined stream, trả về các event:
      - `CandleClosed(symbol, interval, candle)`: khi kline có `x=true`
      - `Trade(symbol, price, ts)`
      - `QuoteUpdate`
      - `Funding(symbol, rate, mark, ts)`: phát ra khi vượt mốc `next_funding_ms`
    - `merge_backfill(interval, candles)`: loại trùng theo `open_time` và sắp xếp lại
    - `is_stale(now_ms, stale_s) -> bool`
  - `class MarketStream(symbols, states: dict[str,MarketState], rest: BinanceRest, on_event: Callable[[Event], Awaitable], cfg: MarketCfg)`:
    - `async run()`: vòng lặp vô hạn
    - URL: `wss://fstream.binance.com/stream?streams=<s>@kline_1h/<s>@kline_4h/<s>@bookTicker/<s>@aggTrade/<s>@markPrice@1s` (symbol viết thường)
    - Trước lần kết nối đầu và **sau mỗi lần kết nối lại**: gọi `backfill()` (klines limit 500 cho 1h và 4h), rồi phát `Reconnected(symbol, gap_start_ms, gap_end_ms)` để broker xét SL/TP trong khoảng bị mất.
    - Thời gian chờ khi kết nối lại: 1, 2, 4… tối đa 60 giây. Chủ động đóng và mở lại kết nối sau `reconnect_hours`.

- [ ] **Step 1: Viết test (sẽ fail)**, dùng message mẫu trong fixture `tests/fixtures/ws_messages.json` (lấy thật 1 phút từ stream):
  - `test_kline_closed_emits_event_once`: kline `x=false` không phát event. `x=true` phát đúng 1 `CandleClosed`. Gửi trùng message `x=true` thì không thêm nến thứ hai.
  - `test_quote_and_trade_update_last_tick`
  - `test_stale_after_60s`: `last_tick_ms=0`, `now=60_001` → `is_stale(now, 60)` là True. `now=59_000` → False.
  - `test_funding_event_when_crossing_next_funding`
  - `test_merge_backfill_dedup_sorted`
  - `test_stream_reconnect_backfills_and_emits_gap`: dùng server WebSocket giả cục bộ (`websockets.serve`), cắt kết nối giữa chừng, rồi assert `rest.klines` được gọi lại và có `Reconnected` với khoảng thời gian đúng.
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code. Cho phép truyền URL vào `MarketStream` để test trỏ tới server giả.
- [ ] **Step 4:** Chạy `pytest tests/market -v`. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(market): realtime state and resilient stream`

### Task 4: Features + Trigger

**Files:**
- Create: `src/cdbot/features.py`, `src/cdbot/trigger.py`
- Test: `tests/test_features.py`, `tests/test_trigger.py`

**Interfaces:**
- Consumes: `MarketState`, `BinanceRest.open_interest/depth/premium_index`.
- Produces:
  - Các hàm chỉ báo, input là `pd.Series`:
    - `ema(series, n)`: `ewm(span=n, adjust=False)`
    - `rsi(close, n=14)`: Wilder, `ewm(alpha=1/n, adjust=False)`
    - `atr(df, n=14)`: Wilder trên True Range
    - `macd(close) -> (macd, signal, hist)`: 12/26/9
  - `@dataclass Features(symbol, ts, price, tf: dict[str, TfFeatures], change_24h, funding_rate, next_funding_ms, open_interest, oi_change_pct, book_imbalance, spread_bps)`
  - `TfFeatures(ema20, ema50, ema200, rsi14, macd, macd_signal, atr14, vol_ratio, swing_high, swing_low)`
  - `async build_features(state, rest) -> Features`: chỉ dùng `state.candles` (đã đóng) và `state.quote`
  - `render_features(f) -> str`: khối văn bản có thứ tự dòng cố định, làm tròn theo `tick_size`
  - `should_debate(symbol, interval, f_now: Features, prev_1h: TfFeatures|None, cfg, has_position: bool, debates_today: int, stale: bool) -> str|None`: trả về `"4h"`, `"1h:<lý do>"` hoặc `None`

- [ ] **Step 1: Viết test (sẽ fail)**:
  - `test_ema_known`: `ema(pd.Series([1,2,3]),3).tolist() == [1, 1.5, 2.25]`
  - `test_rsi_monotonic_up_is_100`: chuỗi tăng đều 30 điểm → RSI cuối `== 100`
  - `test_atr_constant_range`: 30 nến cùng high−low = 10 và không có gap → ATR cuối `≈ 10`
  - `test_features_ignore_open_candle`: thêm một nến chưa đóng có giá cực đoan vào state → `Features` không thay đổi
  - `test_render_is_deterministic`: cùng input thì ra cùng chuỗi, và chuỗi chứa các nhãn `"1h"`, `"4h"`, `"funding"`
  - Trigger:
    - `test_4h_always`: interval `"4h"`, không có vị thế, `debates_today` = 0 → `"4h"`
    - `test_1h_no_setup_none`
    - `test_1h_rsi_extreme`: RSI 72 → bắt đầu bằng `"1h:rsi"`
    - `test_1h_volume_spike`: vol_ratio 2.1
    - `test_1h_ema_cross`
    - `test_1h_swing_break`
    - `test_blocked_when_position_or_cap_or_stale`: một trong ba điều kiện đúng → `None`
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code. Khi nến 1h và 4h đóng cùng lúc, `App` chỉ gọi với `"4h"` (Task 12 chịu trách nhiệm việc này).
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat: features and trigger`

### Task 5: Storage

**Files:**
- Create: `src/cdbot/storage/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Produces: `class DB(path)` với `init()` chạy được nhiều lần không lỗi. Các bảng:
  - `debates(id, symbol, ts, trigger, features_text, transcript_json, decision_json, status, error, duration_ms, usage_usd, decision_price, atr_1h)`
  - `risk_checks(id, debate_id, ok, reason, intent_json, ts)`
  - `positions(... các trường của Position ..., debate_id)`
  - `events(id, ts, kind, symbol, detail)`
  - `scores(debate_id PK, dir_1h, dir_4h, dir_h, first_touch, scored_at)`
  - `candles_1m(symbol, open_time PK, o, h, l, c, v)`
- Methods:
  - `insert_debate(...) -> int`
  - `insert_risk_check(...)`
  - `upsert_position(p: Position)`
  - `open_positions() -> list[Position]`
  - `closed_positions_between(start_ms, end_ms) -> list[Position]`
  - `log_event(kind, symbol, detail)`
  - `last_heartbeat_ms() -> int|None`
  - `unscored_debates(now_ms) -> list[row]`
  - `save_score(...)`
  - `count_debates_between(start_ms, end_ms) -> int`
  - `cache_1m(symbol, candles)`, `get_1m(symbol, start_ms, end_ms) -> list[Candle]`

- [ ] **Step 1: Viết test (sẽ fail)**:
  - `test_roundtrip_position`
  - `test_open_positions_after_reopen_db`: đóng rồi mở lại file DB → vị thế vẫn còn
  - `test_count_debates_between`
  - `test_1m_cache_dedup`
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code. Bật `PRAGMA journal_mode=WAL`. Commit transaction sau mỗi lần ghi.
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(storage): sqlite persistence`

### Task 6: Claude runner, prompts, debate orchestrator

**Files:**
- Create: `src/cdbot/debate/schemas.py`, `prompts.py`, `runner.py`, `orchestrator.py`
- Test: `tests/debate/test_runner.py`, `tests/debate/test_orchestrator.py`

**Interfaces:**
- Produces:
  - `ROLE_ORDER = ["bull","bear","bull_rebuttal","bear_rebuttal","contrarian","risk","judge"]`. Khi `rounds=0` thì bỏ hai vai rebuttal.
  - Các schema, tất cả đều có `additionalProperties: false`:
    - `DEBATER_SCHEMA = {stance: long|short|flat, confidence: 0..1, argument: string}`
    - `RISK_SCHEMA = {stop_loss_long, take_profit_long, stop_loss_short, take_profit_short: number, notes: string}`
    - `DECISION_SCHEMA` theo spec mục 8.5: `action`, `confidence`, `stop_loss`/`take_profit` là number hoặc null, `horizon_hours` integer từ 1 đến 24, `key_reasons` là mảng tối đa 5 phần tử, `invalidation`
  - `class ClaudeRunner(exe="claude", cwd="data/claude_cwd")`
    - `async run(system_prompt, user_prompt, schema, model, fallback_model, effort, timeout_s) -> RunResult(ok, data: dict|None, error: str|None, duration_ms, usage_usd, model)`
    - Prompt truyền qua **stdin**, không truyền qua tham số dòng lệnh, để tránh giới hạn độ dài lệnh 32k ký tự của Windows.
    - Đọc output: lấy `structured_output`, `is_error`, `total_cost_usd`, `duration_ms`.
  - `class FakeClaudeRunner(responses: dict[str, dict | Exception])`: trả lời theo tên vai
  - `async run_debate(features_text, runner, cfg: DebateCfg) -> DebateResult(status: "ok"|"failed", decision: Decision|None, transcript: list[dict], duration_ms, usage_usd, error)`
- `prompts.py`: mỗi vai một system prompt tiếng Anh, khoảng 150–250 từ. Mọi prompt đều phải có:
  - "intraday 1h/4h"
  - "use only the data provided"
  - "flat is a valid answer"
  - Riêng Judge: định nghĩa confidence theo spec mục 8.5 ("probability TP is hit before SL within horizon_hours"), và SL/TP là giá tuyệt đối.
  - Các vai sau nhận thêm transcript của các vai trước, ghi dưới dạng "ROLE: argument".

- [ ] **Step 1: Viết test (sẽ fail)**:
  - `test_runner_argv`: monkeypatch `asyncio.create_subprocess_exec`, rồi assert argv chứa đúng thứ tự `-p --setting-sources project --strict-mcp-config --disable-slash-commands --tools "" --no-session-persistence --output-format json --json-schema <json> --system-prompt <sp> --model opus --fallback-model sonnet --effort medium`, **không** chứa `--bare`, và `cwd` là `data/claude_cwd`.
  - `test_runner_parses_structured_output`: stdout `{"is_error":false,"structured_output":{...},"total_cost_usd":0.01,"duration_ms":5000}` → `ok=True`, có `data`.
  - `test_runner_failure_modes` (Review Focus 5), có 4 trường hợp, tất cả đều trả `ok=False`, có `error` khác rỗng và không raise:
    - (a) exit code 1
    - (b) `is_error: true` với `result` là `"Claude usage limit reached"`
    - (c) quá thời gian timeout. Dùng `timeout_s=0.1` và một process giả bị treo, rồi kiểm tra process đã bị kill.
    - (d) stdout không phải JSON
  - Orchestrator:
    - `test_debate_order_and_transcript`: dùng FakeRunner → các vai được gọi đúng thứ tự `ROLE_ORDER`, và prompt của `bear` chứa argument của `bull`
    - `test_debate_retry_once_then_ok`
    - `test_debate_fails_after_retry`: một vai lỗi 2 lần → `status == "failed"`, `decision is None`
    - `test_judge_decision_mapped`: JSON hợp lệ → `Decision` đúng các trường
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code. Khi timeout thì gọi `proc.kill()` rồi `await proc.wait()`. Tạo thư mục `data/claude_cwd` nếu chưa có.
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5: Kiểm tra thật một lần** bằng `.venv/Scripts/python -m cdbot.debate.runner --selftest`. Lệnh này chạy vai bull với features giả. Kết quả đúng:
  - In ra `ok=True`
  - `usage_usd < 0.1`
  - Output **không** chứa chữ "superpowers", "ponytail" hay "caveman"
- [ ] **Step 6:** Commit `feat(debate): claude runner and multi-role debate`

### Task 7: Day ledger (sàn ngày có khoá lãi)

**Files:**
- Create: `src/cdbot/risk/ledger.py`
- Test: `tests/risk/test_ledger.py`

**Interfaces:**
- Produces:
  - `day_floor(peak: float, cfg: RiskCfg) -> float`
  - `day_bounds(now_ms, tz) -> (start_ms, end_ms)`
  - `class DayLedger(cfg, tz)`:
    - Thuộc tính: `day_start_ms`, `P: float`, `peak: float`
    - `rebuild(db, now_ms)`: tính lại `P` và `peak` bằng cách cộng dồn PnL của các vị thế **đóng trong ngày hôm nay**, theo thứ tự thời gian đóng
    - `on_close(pnl, now_ms)`
    - `rollover_if_needed(now_ms) -> bool`
    - `floor` (property)
    - `budget() -> float`: bằng `(P − floor) × safety_factor`, không nhỏ hơn 0

- [ ] **Step 1: Viết test (sẽ fail)**:

```python
@pytest.mark.parametrize("peak,floor", [(0,-1),(0.99,-1),(1.0,1),(1.5,1),(3,1),(10,1),(19.99,1),(20,2),(35,3)])
def test_day_floor(peak, floor, risk_cfg):
    assert day_floor(peak, risk_cfg) == floor

def test_budget_fresh_day(ledger):            # P=0, peak=0 → (0-(-1))*0.85
    assert ledger.budget() == pytest.approx(0.85)

def test_budget_after_loss(ledger):
    ledger.on_close(-0.6, T)
    assert ledger.budget() == pytest.approx(0.34)

def test_lock_after_profit(ledger):
    ledger.on_close(3.0, T); ledger.on_close(-1.5, T)   # peak 3 → floor 1, P 1.5
    assert ledger.floor == 1 and ledger.budget() == pytest.approx(0.425)

def test_floor_never_decreases(ledger):
    ledger.on_close(20, T); ledger.on_close(-15, T)
    assert ledger.floor == 2
```

  - `test_midnight_rollover_vn` (Review Focus 4): sự kiện lúc `2026-11-27T16:59:59Z` vẫn thuộc ngày 27. Sự kiện lúc `17:00:00Z` sang ngày 28, khi đó `P=0`, `peak=0`, `floor=-1`.
  - `test_ledger_rebuilt_from_db` (Review Focus 1): DB có các vị thế đóng hôm nay với PnL `[+3.0, -1.5]` và một vị thế đóng hôm qua với PnL `-5`. Sau `rebuild` thì `P=1.5`, `peak=3.0`, `floor=1`.
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code. Dùng `zoneinfo.ZoneInfo(cfg.tz)` (cần gói `tzdata` trên Windows).
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(risk): day ledger with profit lock`

### Task 8: RiskGuard

**Files:**
- Create: `src/cdbot/risk/guard.py`
- Test: `tests/risk/test_guard.py`

**Interfaces:**
- Consumes: `DayLedger.budget()`, `SymbolFilters`, `Quote`, `Decision`, `Position`.
- Produces:
  - `worst_case(qty, entry, sl, fees: PaperCfg) -> float`, tính bằng `qty × (|entry−sl| + entry×(taker+slip) + sl×(taker+slip))`
  - `evaluate(decision, *, symbol, quote: Quote, atr_1h: float, filters: SymbolFilters, open_positions: list[Position], ledger: DayLedger, balance: float, killed: bool, stale: bool, cfg: Config, debate_id: int) -> RiskVerdict`
- Thứ tự kiểm tra và mã lý do (dừng ở điều kiện sai đầu tiên):
  1. `flat`
  2. `killed`, `stale`
  3. `max_positions`, `symbol_has_position`
  4. `bad_decision`: thiếu SL/TP, confidence ngoài [0,1], horizon ngoài [1,24]
  5. `bad_sl_side`: entry_est lấy theo ask nếu long, bid nếu short, nhân thêm trượt giá
  6. `sl_too_tight`, `sl_too_wide`: so với ATR
  7. `rr_too_low`
  8. `no_budget`
  9. `size_below_min`
  10. `leverage_exceeded`
  11. `ok`
- Cách tính khối lượng:
  - `risk_usd = min(risk_per_trade, ledger.budget() − Σ worst_case(open))`
  - `qty = floor_to_step(risk_usd / per_unit, step)`
  - `leverage_needed = qty×entry / (balance − Σ margin_open)`, trong đó `margin = notional / max_leverage`

- [ ] **Step 1: Viết test (sẽ fail)** với giá trị chính xác. Dùng các fixture sau:
  - ETH: `min_notional=20`, `step=0.001`
  - BTC: `min_notional=50`, `step=0.001`
  - fees từ config
  - `entry_est = ask × 1.0002`

```python
def test_eth_long_sized():          # ask chỉnh để entry_est=3000.0, SL 2970, TP 3045, ATR 40, ledger mới
    v = evaluate(dec(long, sl=2970, tp=3045), quote=q_for_entry(3000.0), atr_1h=40, ...)
    assert v.ok and v.intent.qty == pytest.approx(0.011)
    assert v.intent.worst_case == pytest.approx(0.011 * (30 + 3000*0.0007 + 2970*0.0007))  # 0.375969

def test_btc_wide_sl_below_min():   # entry 61500, SL 61000, ATR 450
    assert evaluate(...).reason == "size_below_min"

def test_budget_limits_risk():      # ledger.on_close(-0.6) → budget 0.34 → qty = floor(0.34/34.179) = 0.009
    assert evaluate(...).intent.qty == pytest.approx(0.009)

def test_open_positions_consume_budget():  # mở sẵn worst 0.376 → còn 0.474 → risk 0.40 vẫn đủ
def test_no_budget_when_exhausted():       # ledger.on_close(-1.0) → budget 0 → "no_budget"
def test_tiny_budget_below_min():          # ledger.on_close(-0.95) → budget 0.0425 → qty 0.001, notional 3 < 20 → "size_below_min"
```

  - `test_rejects_malformed_decisions` (Review Focus 3), mỗi case trả đúng mã lý do:
    - long có SL > entry → `bad_sl_side`
    - long có TP < entry → `bad_sl_side`
    - `stop_loss=None` → `bad_decision`
    - `horizon_hours=48` → `bad_decision`
    - `confidence=1.4` → `bad_decision`
    - SL cách entry 10×ATR → `sl_too_wide`
  - `test_sl_atr_bounds`: SL ở 0.29×ATR → `sl_too_tight`. Ở 0.3×ATR thì qua bước kiểm tra này.
  - `test_rr_boundary`: R:R 1.19 → `rr_too_low`. R:R 1.2 → qua.
  - `test_short_mirror`: short dùng bid, SL phải nằm trên entry.
  - `test_kill_and_stale`
  - `test_leverage_exceeded`: balance 10 với notional 33 → cần đòn bẩy 3.3 > 3 → bị từ chối.
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết `evaluate` và `worst_case`. Hàm `floor_to_step` dùng `Decimal` để tránh lỗi số thực (ví dụ 0.011 bị thành 0.010999).
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(risk): deterministic guard and sizing`

### Task 9: PaperBroker

**Files:**
- Create: `src/cdbot/broker/base.py`, `src/cdbot/broker/paper.py`, `src/cdbot/approval/base.py`
- Test: `tests/broker/test_paper.py`

**Interfaces:**
- Produces:
  - `class Broker(Protocol)` với các method:
    - `async open(intent, quote, now_ms) -> Position`
    - `async on_trade(symbol, price, ts) -> list[Position]`: trả về các vị thế vừa đóng
    - `async on_funding(symbol, rate, mark, ts)`
    - `async check_time_stops(now_ms, quotes: dict[str,Quote]) -> list[Position]`
    - `async reconcile_gap(symbol, candles_1m: list[Candle]) -> list[Position]`
    - `load(open_positions)`
    - `balance() -> float`
  - `class PaperBroker(cfg: PaperCfg, initial_balance)`
  - `class Approver(Protocol)`: `async request(intent) -> str`, trả `"approved" | "rejected" | "expired"`
  - `class AutoApprover`: luôn trả `"approved"`
- Quy tắc khớp lệnh (spec mục 8.8):
  - Vào lệnh: long ở `ask×(1+slip)`, short ở `bid×(1−slip)`, tính phí taker.
  - SL long: kích hoạt khi giá khớp ≤ SL. Giá khớp là `min(SL, giá) × (1−slip)`, phí taker. Short làm ngược lại.
  - TP long: kích hoạt khi giá khớp **> TP**. Giá khớp đúng bằng TP, phí maker. Short làm ngược lại.
  - Time-stop: khi `now ≥ expires_at` (bằng `opened_at + horizon_hours`). Đóng ở bid/ask tương ứng nhân thêm trượt giá, phí taker.
  - Funding: `pnl −= qty × mark × rate` với long, cộng vào với short.
  - Gap: duyệt từng nến 1 phút. Nến nào chạm cả SL lẫn TP thì tính SL. Nếu nến mở gap vượt qua SL thì giá cơ sở là `open`.

- [ ] **Step 1: Viết test (sẽ fail)**:

```python
def test_long_sl_fill():   # ask 3000.0 → entry 3000.6; trade 2969.5 → exit 2969.5*0.9998
    assert round(closed.pnl, 5) == -0.38147 and closed.close_reason == "sl"

def test_tp_requires_trade_through():   # TP 3045: trade 3045.0 → vẫn mở; 3045.1 → đóng ở 3045
    assert round(closed.pnl, 4) == 0.4652 and closed.close_reason == "tp"

def test_funding_long_pays():           # qty 0.011, mark 3000, rate 0.0001
    assert pos.funding == pytest.approx(-0.0033)

def test_time_stop():                   # horizon 4h → đóng ở bid*0.9998, reason "time"
def test_short_sl_and_tp_mirror()
```

  - `test_gap_reconcile_both_hit_is_sl` (Review Focus 2): nến 1 phút có low 2960 và high 3050 → `close_reason == "sl"`, giá khớp `2970 × 0.9998`.
  - `test_gap_reconcile_gap_open_past_sl`: nến có open 2950 → giá khớp `2950 × 0.9998`.
  - `test_balance_tracks_pnl_and_load`
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code.
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(broker): pessimistic paper broker`

### Task 10: Scoring

**Files:**
- Create: `src/cdbot/stats/scoring.py`
- Test: `tests/stats/test_scoring.py`

**Interfaces:**
- Produces:
  - `first_touch(side, sl, tp, candles_1m) -> "tp"|"sl"|"none"`: nến chạm cả hai thì tính `"sl"`
  - `direction_correct(action, price0, price_h, atr) -> bool`: flat được tính đúng khi `|Δ| < 0.5×atr`
  - `wilson(k, n, z=1.96) -> (lo, hi)`
  - `brier(probs, outcomes) -> float`
  - `calibration(probs, outcomes) -> list[(bucket_lo, bucket_hi, n, mean_p, hit_rate)]`: các nhóm là `[0,0.5)`, `[0.5,0.6)` … `[0.9,1.0]`
  - `async score_pending(db, rest, now_ms)`:
    - Chỉ chấm một lượt tranh luận khi `now ≥ ts + max(4h, horizon)`.
    - Lấy nến 1 phút qua `klines_range` và lưu vào `candles_1m`.
    - Ghi kết quả vào `scores`.
    - Chấm **mọi** Decision, kể cả flat và những lệnh bị từ chối.

- [ ] **Step 1: Viết test (sẽ fail)**:

```python
def test_wilson():  lo, hi = wilson(7, 10); assert (round(lo,4), round(hi,4)) == (0.3968, 0.8922)
def test_brier():   assert brier([0.8, 0.6], [1, 0]) == pytest.approx(0.2)
def test_first_touch_long_tp(), test_first_touch_same_candle_sl(), test_first_touch_none()
def test_direction_flat(): assert direction_correct("flat", 100, 101, atr=4)   # |1| < 2
def test_score_pending_waits_for_horizon()   # chưa đủ horizon thì chưa chấm
```

- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code.
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(stats): prediction scoring`

### Task 11: Report

**Files:**
- Create: `src/cdbot/stats/report.py`
- Test: `tests/stats/test_report.py`

**Interfaces:**
- Consumes: `DB`, `scoring.*`, `BinanceRest.klines_range`.
- Produces:
  - `aggregate(db, start_ms, end_ms) -> Report`, gồm các phần:
    - `trading`: số lệnh, tỉ lệ thắng + Wilson, lãi/lỗ trung bình, expectancy (USD và R), profit factor, PnL ròng, tổng phí, tổng funding, max drawdown, số ngày chạm sàn, độ lệch trung bình giữa giá lúc ra quyết định và giá khớp. Chia theo cặp, theo chiều long/short, theo trigger.
    - `prediction`: tỉ lệ đúng hướng ở 1h/4h/h kèm Wilson, phân bố tp/sl/none của first-touch, bảng calibration, Brier
    - `rejections`: số lần từ chối theo từng lý do và từng cặp, trong đó có `size_below_min`
    - `ops`: số lượt tranh luận ok/failed, thời gian trung bình, tổng `usage_usd`, tổng thời gian mất dữ liệu (cộng từ event `Reconnected`)
    - `baselines`: buy-and-hold từng cặp; và "luôn long" ở mỗi lần đóng nến 4h với SL = entry − 1×ATR, TP = entry + 1.5×ATR, chấm bằng `first_touch`
  - `render_html(report, path)`: một file tự chứa, không dùng CDN
  - `print_summary(report)`
  - Câu cảnh báo cố định ở đầu báo cáo, ghi nguyên văn: `"Mẫu nhỏ: xem khoảng tin cậy 95% trước khi kết luận."`

- [ ] **Step 1: Viết test (sẽ fail)**:
  - `test_aggregate_known_db`: DB mẫu có 3 lệnh thắng (+0.46) và 2 lệnh thua (−0.38) → `win_rate == 0.6`, `net_pnl == pytest.approx(0.62)`, `profit_factor == pytest.approx(1.38/0.76)`.
  - `test_fees_reported_separately`
  - `test_html_written_and_selfcontained`: file tồn tại, chứa câu cảnh báo, không có `http://` hay `https://` trong `<script>` hoặc `<link>`.
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code.
- [ ] **Step 4:** Chạy test. Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat(stats): report`

### Task 12: App wiring, CLI, kill switch, keep-awake

**Files:**
- Create: `src/cdbot/app.py`, `src/cdbot/cli.py`, `src/cdbot/ops/keepawake.py`
- Test: `tests/test_app.py`

**Interfaces:**
- Consumes: tất cả các phần trên.
- Produces: `class App(cfg, db, rest, runner, broker, approver, stream_factory)`, với `async run()` khởi động các task sau:
  - Stream
  - Hàng đợi tranh luận: chạy **từng lượt một**. Nến 1h và 4h đóng cùng lúc chỉ tạo một lượt với trigger `"4h"`.
  - Heartbeat mỗi 60 giây: `log_event("heartbeat")`
  - Kiểm tra time-stop mỗi 10 giây
  - `score_pending` mỗi giờ
  - Report lúc 00:05 giờ Việt Nam
  - Đổi ngày của ledger
- Luồng xử lý một lượt tranh luận:
  ```
  build_features → render → run_debate → insert_debate (luôn ghi)
    → evaluate → insert_risk_check → approver.request → broker.open → upsert_position
  ```
  Khi broker trả về vị thế vừa đóng: gọi `ledger.on_close`, rồi `upsert_position`.
- Kill switch: nếu có file `data/KILL` thì `killed=True`.
- CLI:
  - `python -m cdbot.cli run --mode paper`
  - `report [--from YYYY-MM-DD --to YYYY-MM-DD]`
  - `kill`, `unkill`
- `keepawake.enable()` gọi `ctypes.windll.kernel32.SetThreadExecutionState(0x80000000|0x00000001)`. Trên hệ điều hành khác thì không làm gì.

- [ ] **Step 1: Viết test (sẽ fail)**. Dùng stream giả phát lại `tests/fixtures/ws_messages.json` cộng các event dựng sẵn, `FakeClaudeRunner` và DB tạm:
  - `test_pipeline_opens_and_closes_paper_trade`: nến 4h đóng → Judge trả long hợp lệ → có vị thế mở → trade chạm TP → vị thế đóng, `ledger.P > 0`.
  - `test_flat_decision_recorded_no_position`
  - `test_pipeline_survives_claude_failure` (Review Focus 5): runner luôn lỗi → `debates.status == "failed"`, có event, sau đó trade vẫn được xử lý cho một vị thế có sẵn.
  - `test_restart_restores_positions_and_ledger` (Review Focus 1): chạy App, mở vị thế, đóng một lệnh thắng +3, dừng App. Tạo App mới trên cùng DB → vị thế vẫn mở, `ledger.peak == 3`, `ledger.floor == 1`.
  - `test_kill_file_blocks_entries`
  - `test_daily_debate_cap`: đã có 40 lượt trong ngày → lượt thứ 41 bị bỏ qua và có event `debate_cap`.
  - `test_reconnect_triggers_gap_reconcile`
- [ ] **Step 2:** Chạy test. Kết quả đúng: FAIL.
- [ ] **Step 3:** Viết code.
- [ ] **Step 4:** Chạy `pytest -v` (toàn bộ). Kết quả đúng: PASS.
- [ ] **Step 5:** Commit `feat: app wiring and CLI`

### Task 13: Watchdog

**Files:**
- Create: `scripts/watchdog.ps1`, `scripts/install_watchdog.ps1`, mục "Vận hành" trong `README.md`

**Interfaces:**
- `watchdog.ps1`:
  - Đọc heartbeat mới nhất bằng `.venv/Scripts/python -m cdbot.cli heartbeat-age`, in ra số giây. Thêm subcommand này vào `cli.py`.
  - Nếu quá 180 giây hoặc không có tiến trình bot: khởi động `cli run --mode paper` ở chế độ ẩn, và hiện toast Windows qua `New-BurntToastNotification` nếu có, không thì dùng `msg *`.
- `install_watchdog.ps1`: `Register-ScheduledTask` với trigger lặp mỗi 5 phút và một trigger AtLogOn.

- [ ] **Step 1: Viết test (sẽ fail)** `tests/test_cli.py::test_heartbeat_age`: DB có heartbeat cách đây 200 giây → lệnh in ra `200` (sai số ±2).
- [ ] **Step 2:** Viết code rồi chạy test. Kết quả đúng: PASS.
- [ ] **Step 3: Kiểm tra bằng tay**: chạy `install_watchdog.ps1`, tắt tiến trình bot, chờ 5 phút. Kết quả đúng: bot tự chạy lại và có thông báo.
- [ ] **Step 4:** Commit `ops: watchdog and scheduled restart`

### Task 14: Chạy thử ngắn, rồi chạy giả lập 7 ngày

- [ ] **Step 1:** `python -m cdbot.cli run --mode paper` trong 2–4 giờ, có chứa ít nhất một lần đóng nến 4h.
- [ ] **Step 2:** Chạy `python -m cdbot.cli report`. Ghi lại:
  - Số lượt tranh luận
  - Thời gian trung bình mỗi lượt (mong đợi dưới 3 phút)
  - `usage_usd` mỗi lượt
  - Có lượt nào failed không
  - Có event stale hoặc reconnect không
- [ ] **Step 3:** Đọc 2 transcript đầy đủ trong bảng `debates`. Mỗi vai phải đúng vai của mình, và Decision phải có SL/TP hợp lý so với ATR.
- [ ] **Step 4:** Báo kết quả chạy thử cho người dùng. Bắt đầu chạy 7 ngày **sau khi người dùng đồng ý**. Ghi thời điểm bắt đầu vào `README.md`.

---

## GIAI ĐOẠN 2 (viết trong tuần chạy giả lập, tắt mặc định)

### Task 15: LiveBroker (Binance USDT-M)

**Files:**
- Create: `src/cdbot/broker/live.py`
- Test: `tests/broker/test_live.py`

**Interfaces:**
- Produces: `class LiveBroker(base_url, api_key, secret, cfg)` theo `Broker` Protocol.
- Cách hoạt động:
  - Ký request bằng HMAC-SHA256 (`timestamp`, `recvWindow=5000`).
  - `open` lần lượt gọi:
    - `POST /fapi/v1/marginType ISOLATED` (bỏ qua lỗi -4046 vì đã là isolated)
    - `/fapi/v1/leverage`
    - `/fapi/v1/order type=MARKET`
    - `STOP_MARKET closePosition=true workingType=CONTRACT_PRICE`
    - `TAKE_PROFIT_MARKET closePosition=true`
  - Nếu đặt SL lỗi: đóng vị thế ngay bằng lệnh market reduce-only, rồi raise.
  - `reconcile()` đọc `/fapi/v2/positionRisk` và `/fapi/v1/openOrders`. Vị thế không có SL thì đặt SL, đặt không được thì đóng.
  - User data stream: listenKey, keepalive mỗi 30 phút.
- Giá và khối lượng làm tròn theo `tick_size` và `step_size`.
- Chỉ được tạo khi `mode=="live"`, biến môi trường `CONFIRM_LIVE=="yes"`, và approver là `TelegramApprover`. Nếu không thì raise `RuntimeError`.

- [ ] **Step 1: Viết test (sẽ fail)**, dùng `respx`:
  - `test_signature_matches_binance_doc_example`: dùng ví dụ HMAC trong tài liệu Binance
  - `test_open_places_entry_sl_tp_in_order`
  - `test_sl_failure_closes_position`
  - `test_reconcile_adds_missing_sl`
  - `test_refuses_without_confirm_live`
  - `test_secret_not_logged` (dùng `caplog`)
- [ ] **Step 2:** Viết code rồi chạy test. Kết quả đúng: PASS.
- [ ] **Step 3 (cần người dùng):** Người dùng tạo key trên Binance Futures testnet (`https://testnet.binancefuture.com`) và lưu vào `.env`. Chạy `pytest -m live tests/broker/test_live.py` với `base_url=https://testnet.binancefuture.com`, mở rồi đóng một lệnh ETH nhỏ nhất. Kết quả đúng: PASS, và trên testnet thấy vị thế có SL và TP.
- [ ] **Step 4:** Commit `feat(broker): live binance broker (off by default)`

### Task 16: TelegramApprover và cảnh báo

**Files:**
- Create: `src/cdbot/approval/telegram.py`
- Test: `tests/approval/test_telegram.py`

**Interfaces:**
- Produces: `class TelegramApprover(token, allowed_chat_ids: set[int], expiry_s=600, drift_atr=0.3)` theo `Approver` Protocol, cùng với `notify(text)` dùng cho cảnh báo và báo cáo ngày.
- Gọi trực tiếp Bot API qua `httpx`:
  - `sendMessage` kèm `inline_keyboard` ✅/❌, `callback_data = "<approve|reject>:<intent_id>"`
  - Long-poll bằng `getUpdates`
- Kết quả trả về:
  - `"expired"` khi quá 600 giây hoặc khi `|giá hiện tại − entry_est| > 0.3×ATR`
  - Bỏ qua callback từ `chat_id` không nằm trong allowlist
  - Mỗi `intent_id` chỉ được xử lý một lần
- Sau khi người dùng bấm duyệt, `App` gọi lại `evaluate` với giá hiện tại rồi mới gọi `broker.open`. Phần này sửa trong `app.py`.

- [ ] **Step 1: Viết test (sẽ fail)**:
  - `test_message_contains_sl_tp_qty_worst_case`
  - `test_approve_callback`
  - `test_foreign_chat_ignored`
  - `test_expiry`
  - `test_price_drift_expires`
  - `test_double_click_idempotent`
  - `test_app_rechecks_risk_after_approval`
- [ ] **Step 2:** Viết code rồi chạy test. Kết quả đúng: PASS.
- [ ] **Step 3 (cần token):** Gửi một yêu cầu duyệt thử tới Telegram của người dùng, bấm ✅ rồi kiểm tra log.
- [ ] **Step 4:** Commit `feat(approval): telegram approval and alerts`
