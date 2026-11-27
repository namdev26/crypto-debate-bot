# Crypto Debate Bot — Thiết kế

Ngày: 2026-11-27 · Trạng thái: đã duyệt (2026-11-27)

## 1. Mục đích và lý do

Người dùng muốn một bot giao dịch crypto trên Binance, trong đó **nhiều agent Claude tranh luận** (bên mua, bên bán, phản biện, quản lý rủi ro, người ra quyết định) dựa trên **dữ liệu Binance realtime**. Bot đưa ra kết luận, và sau này chỉ đặt lệnh thật khi người dùng **duyệt qua Telegram**.

Trước khi bỏ tiền thật, người dùng muốn **chạy giả lập như thật trong 1 tuần** để biết **lãi/lỗ thực tế** và **độ chính xác của dự đoán**. Kết quả này là căn cứ để quyết định có chạy thật hay không. Vì vậy, độ trung thực của con số quan trọng hơn việc kết quả trông đẹp.

## 2. Mục tiêu

1. Đọc dữ liệu Binance USDT-M Futures realtime qua WebSocket: nến 1h/4h, giá bid/ask tốt nhất, giá khớp, mark price và funding.
2. Tranh luận nhiều vai bằng Claude, gọi qua **Claude Code CLI (`claude -p`) theo gói Ultra của người dùng**, không dùng API key.
3. **Giới hạn cứng: lỗ tối đa 1 USD mỗi ngày**, kiểm soát bằng code cố định. LLM không có quyền vượt qua.
4. Giao dịch giả lập trên giá thật, khớp lệnh bi quan (có phí, trượt giá, funding, xử lý lúc mất kết nối).
5. Thống kê: lãi/lỗ ròng, tỉ lệ thắng, expectancy, drawdown, **độ chính xác dự đoán** (kể cả các lệnh không vào), và độ tin cậy của con số (khoảng tin cậy 95%).
6. Có sẵn **LiveBroker cho Binance thật** và **duyệt qua Telegram**, nhưng **tắt mặc định**. Bật ở giai đoạn sau.

## 3. Ngoài phạm vi (non-goals)

- Scalping hoặc giao dịch tần suất cao. Bot chỉ giao dịch trong ngày trên nến 1h/4h.
- Backtest bằng LLM trên dữ liệu lịch sử: tốn lượt dùng và dễ bị look-ahead bias.
- Tin tức, mạng xã hội, web search. v1 chỉ dùng dữ liệu thị trường.
- Nhiều sàn. v1 chỉ hỗ trợ Binance.
- Dashboard web. Báo cáo bằng CLI cộng một file HTML tĩnh.
- Tự đặt lệnh thật mà không có người duyệt.

## 4. Những kết quả bị coi là thất bại, dù code vẫn chạy (anti-goals)

- PnL trong ngày tụt dưới **sàn ngày** (mục 8.6: −1 USD khi chưa lãi, và khoá lãi khi đã lãi) do lỗi của bot: lỗi làm tròn, quên phí, mở trùng lệnh, khởi động lại giữa chừng.
- LLM tự quyết khối lượng, bỏ stop-loss, hoặc lách được chốt chặn rủi ro.
- Kết quả giả lập **đẹp hơn thực tế**: khớp ở giá có lợi, bỏ qua phí hoặc funding, dùng dữ liệu tương lai, hoặc trong cùng một nến chạm cả SL lẫn TP mà lại tính TP.
- Bot chết âm thầm nhiều giờ mà không ai biết, khiến thống kê bị thủng.
- Báo con số độ chính xác mà không nói mẫu nhỏ đến mức nào.

## 5. Ràng buộc

- Máy chạy: Windows 11, Python 3.11 (có sẵn, cài qua `py -3.11`). Bot chạy liên tục 7 ngày nên máy không được ngủ.
- Claude Code CLI 2.1.328 đã đăng nhập bằng gói Ultra, đã kiểm tra:
  - `--print --output-format json --json-schema` trả về `structured_output` đúng schema, mất khoảng 6 giây mỗi lần.
  - Có các tuỳ chọn `--model`, `--fallback-model`, `--effort`, `--system-prompt`, `--tools ""`, `--no-session-persistence`.
  - Gói có giới hạn lượt dùng, nên phải đo lượng dùng và xử lý khi bị chặn.
- Binance Futures public API gọi được từ máy này. Ví dụ bộ lọc của sàn (min notional / step / tick):
  - BTCUSDT: 50 / 0.001 / 0.10
  - ETHUSDT: 20 / 0.001 / 0.01
  - SOLUSDT: 5 / 0.01 / 0.01
  - Lúc chạy phải đọc lại từ `exchangeInfo`, không được hard-code.
- TradingAgents (Apache-2.0) chỉ được dùng để tham khảo vai và prompt. Không copy code vận hành.

## 6. Các cách đã cân nhắc

| Cách | Nội dung | Đánh đổi |
|---|---|---|
| A | Sửa TradingAgents-crypto | Repo khoảng 11 nghìn dòng, viết quanh dữ liệu **ngày** từ Yahoo và agent tự gọi công cụ qua LangChain bằng API key. Phải viết lại cả phần dữ liệu lẫn phần gọi LLM, và vẫn kéo theo nhiều phần không dùng. |
| **B (đã chọn)** | **App Python gọn riêng, mượn vai và prompt tranh luận** | Dữ liệu được tính sẵn rồi đưa cho Claude dưới dạng văn bản, hợp với `claude -p`. Kiểm soát và test được từng phần. Phải tự viết phần dữ liệu và broker giả lập. |
| C | Để Claude Code tự điều phối qua MCP và agent con | Ít code nhất, nhưng khó đoán trước và khó chấm điểm. Chốt chặn rủi ro vẫn phải nằm ngoài. |

Người dùng đã chọn **B**.

## 7. Quyết định của người dùng

- Giao dịch trong ngày, nến 1h/4h.
- Claude chạy bằng gói Ultra qua Claude Code.
- Spot hay Futures đều được.
- Lỗ tối đa 1 USD/ngày là giới hạn cứng. Lãi thì linh hoạt.
- Chạy giả lập như thật trong 1 tuần, có thống kê lãi/lỗ và độ chính xác.
- LiveBroker phải có sẵn nhưng để sau mới bật. Token Telegram sẽ cung cấp sau.

## 8. Thiết kế

### 8.1 Tổng quan luồng

```
Binance WS ──► MarketState (nến 1h/4h, bookTicker, aggTrade, markPrice/funding)
                 │
     đóng nến ──► Trigger ──► Features (văn bản/JSON cố định)
                                 │
                                 ▼
                         Debate (claude -p × N vai)
                                 │  Decision JSON
                                 ▼
                         RiskGuard (code cố định) ──► từ chối (ghi lý do)
                                 │  OrderIntent (đã tính khối lượng)
                                 ▼
                         Approver (paper: tự duyệt / live: Telegram)
                                 │
                                 ▼
                 Broker (PaperBroker | LiveBroker) ──► SQLite ──► Stats/Report
```

Toàn bộ chạy trong **một tiến trình asyncio**. Mọi trạng thái được lưu trong SQLite để khởi động lại không mất dữ liệu.

### 8.2 Thị trường và cấu hình mặc định (quyết định của người viết, sửa được trong `config.yaml`)

- **Sản phẩm: USDT-M Futures**, isolated margin, đòn bẩy tối đa 3x. Lý do: được bán khống, nên số cơ hội gấp đôi Spot. Rủi ro vẫn do SL và RiskGuard giới hạn, không phụ thuộc đòn bẩy.
- Cặp: `BTCUSDT, ETHUSDT, SOLUSDT`.
- Vốn giả lập ban đầu: 100 USDT.
- Một ngày tính từ 00:00 đến 24:00 theo giờ `Asia/Ho_Chi_Minh`.
- Phí: taker 0.05%, maker 0.02%. Trượt giá giả định 0.02% cho mỗi lệnh market hoặc stop. Để trong config.
- *(Quyết định của người viết)* **Giữ cả BTC**.
  - Lệnh nhỏ nhất của BTC là 0.001 BTC, khoảng 62 USD notional ở giá 61.5k. Như vậy BTC chỉ vào được khi SL hẹp, khoảng ≤ 0.5% giá. SL rộng hơn sẽ bị từ chối với lý do `size_below_min`, nhưng Decision đó **vẫn được chấm độ chính xác**.
  - Báo cáo phải nêu riêng tỉ lệ bị từ chối vì khối lượng cho từng cặp.
- *Hệ quả đã biết của hạn mức 1 USD/ngày*: phí và trượt giá mỗi lệnh khoảng 0.05–0.10 USD, tức 12–25% mức rủi ro 0.40 USD. Báo cáo phải tách riêng tổng phí để thấy rõ phí ăn bao nhiêu lợi nhuận.

### 8.3 Dữ liệu (`market/`)

- Một kết nối combined stream cho mỗi cặp, gồm `kline_1h`, `kline_4h`, `bookTicker`, `aggTrade`, `markPrice@1s`.
- **Khi khởi động** và **sau mỗi lần mất kết nối**: tải bù nến qua REST (`/fapi/v1/klines`) để không bị hở dữ liệu.
- Tự kết nối lại với thời gian chờ tăng dần. Chủ động kết nối lại trước mốc 24 giờ vì Binance tự cắt kết nối ở mốc đó.
- **Dữ liệu cũ**: nếu quá 60 giây không nhận được tick của một cặp thì chặn mở lệnh mới cho cặp đó và ghi sự kiện.
- `Features` chỉ được tính từ **nến đã đóng** cộng ảnh chụp giá hiện tại, để không dùng dữ liệu tương lai. Gồm:
  - EMA 20/50/200, RSI14, MACD, ATR14 trên cả 1h và 4h
  - Volume so với trung bình 20 nến
  - Đỉnh/đáy swing gần nhất
  - Thay đổi 24h
  - Funding rate và thời điểm funding tiếp theo
  - Open interest (REST) và thay đổi của nó
  - Độ lệch sổ lệnh (top 5, REST depth) và spread
- Đầu ra là một khối văn bản có cấu trúc cố định, giống nhau giữa các lần gọi để so sánh được.

### 8.4 Kích hoạt (`trigger`)

- **Mỗi lần đóng nến 4h**: tranh luận cho từng cặp chưa có vị thế mở.
- **Mỗi lần đóng nến 1h**: chỉ tranh luận khi bộ lọc cố định thấy có setup. Bộ lọc gồm: phá đỉnh hoặc đáy swing, RSI ngoài khoảng 30–70, volume trên 2 lần trung bình, hoặc EMA20 cắt EMA50. Ngưỡng nằm trong config.
- Khi một cặp đang có vị thế mở thì không tranh luận cho cặp đó. Vị thế chỉ đóng bằng SL, TP hoặc time-stop.
- Giới hạn `max_debates_per_day` (mặc định 40) để bảo vệ lượt dùng của gói. Khi chạm giới hạn thì ghi sự kiện và bỏ qua.

### 8.5 Tranh luận (`debate/`)

Các vai chạy tuần tự. Mỗi vai là một lần gọi `claude -p`:

1. **Bull**: lập luận cho phe long dựa trên Features.
2. **Bear**: đọc Features và lập luận của Bull, rồi phản bác và lập luận cho phe short.
3. **Bull rebuttal** và **Bear rebuttal**: một vòng phản bác. Số vòng nằm trong config, mặc định 1.
4. **Contrarian**: chỉ ra điều cả hai phe đang bỏ sót, và trường hợp "đứng ngoài là tốt nhất".
5. **Risk manager**: đề xuất SL/TP theo cấu trúc giá và ATR, và đánh giá rủi ro sự kiện (ví dụ funding sắp đến).
6. **Judge** (người ra quyết định): đọc toàn bộ và trả về `Decision`:

**Định nghĩa `confidence`** (quyết định của người viết, prompt của Judge phải nói rõ):
- Với long/short: xác suất **TP bị chạm trước SL** trong `horizon_hours`.
- Với flat: không dùng để hiệu chỉnh. Flat chỉ được chấm theo "đúng hướng".

```json
{ "action": "long|short|flat", "confidence": 0.0-1.0,
  "entry": "market", "stop_loss": <price>, "take_profit": <price>,
  "horizon_hours": 1-24, "key_reasons": ["..."], "invalidation": "..." }
```

Cách gọi Claude Code:
- `claude -p --output-format json --json-schema <schema> --model <m> --fallback-model <f> --system-prompt <vai> --tools "" --no-session-persistence`.
- Chạy trong một thư mục trống riêng để không nạp CLAUDE.md. `--system-prompt` thay prompt mặc định của Claude Code để giảm lượt dùng.
- **Phải tắt plugin, hook và MCP ở cấp người dùng** trong các lần gọi này. Máy này có plugin superpowers, ponytail, caveman, telegram, và hook SessionStart sẽ chèn thêm ngữ cảnh làm sai lệch vai và tốn lượt dùng. Có thể dùng `--setting-sources`, `--strict-mcp-config` với config rỗng, hoặc cách tương đương. Phải kiểm tra bằng cách xem output của một lần gọi không còn dấu vết của hook.
- Timeout 180 giây cho mỗi vai, thử lại 1 lần. Nếu vẫn lỗi thì cả lượt tranh luận bị đánh dấu `failed`: không vào lệnh và ghi lý do.
- Mặc định mọi vai dùng `opus`, fallback sang `sonnet`, effort `medium`. Có thể đổi riêng cho từng vai trong config.
- Lưu toàn bộ: input, output của từng vai, model thực tế, thời gian, `total_cost_usd` mà CLI báo (dùng làm thước đo lượt dùng, không phải tiền thật).

**Prompt**: viết mới, tham khảo cách chia vai của TradingAgents. Mỗi prompt nói rõ:
- Khung thời gian là trong ngày.
- Chỉ dùng dữ liệu được cung cấp.
- "flat" là một câu trả lời hợp lệ và thường đúng.
- Confidence phải phản ánh xác suất thật.

### 8.6 Chốt chặn rủi ro (`risk/guard.py`), bằng code cố định

Đầu vào gồm `Decision`, trạng thái tài khoản và bộ lọc của sàn. Kiểm tra theo thứ tự. Gặp điều kiện nào trước thì từ chối ngay ở điều kiện đó và ghi lý do.

1. `action == flat`: không vào lệnh. Vẫn lưu lại để chấm độ chính xác.
2. Kill switch đang bật, dữ liệu cũ, hoặc đã chạm sàn lỗ trong ngày: từ chối.
3. SL bắt buộc phải có và nằm đúng phía. Khoảng cách SL phải trong khoảng `[0.3, 3.0] × ATR14(1h)`. R:R = |TP−entry| / |entry−SL| phải ≥ 1.2.
4. **Sàn ngày có khoá lãi** (người dùng đã chốt):
   - `P` là PnL ròng đã chốt trong ngày, tính cả phí và funding. `peak` là giá trị lớn nhất của `P` trong ngày.
   - Sàn được tính như sau:
     ```
     floor = −1.00                                   nếu peak < 1.00
     floor = max(1.00, floor_step × ⌊0.10 × peak⌋)   nếu peak ≥ 1.00
     ```
     Tức là đã lãi thì giữ chắc ít nhất 1 đô, và giữ chắc 10% lãi đỉnh, làm tròn xuống theo bậc 1 đô.
   - Ví dụ:

     | peak | floor | còn được thử |
     |---|---|---|
     | < 1 | −1 | 1 |
     | 1,5 | +1 | 0,5 |
     | 3 | +1 | 2 |
     | 10 | +1 | 9 |
     | 20 | +2 | 18 |

   - Sàn **chỉ tăng, không giảm**. Các tham số (−1, 1, 10%, bậc 1 đô) nằm trong config.
   - Công thức kiểm tra:
     ```
     worst_case(lệnh) = qty × |entry − SL| + phí_vào + phí_ra(taker) + trượt_giá(vào+ra)
     budget = (P − floor) × safety_factor (0.85)
     cho phép nếu:  Σ worst_case(các vị thế đang mở) + worst_case(lệnh mới) ≤ budget
     ```
     `safety_factor` chừa 15% cho trường hợp SL khớp tệ hơn khi giá nhảy. Người dùng đã chấp nhận rằng không thể bảo đảm tuyệt đối khi giá nhảy cực mạnh.
   - **Vị thế mở qua nửa đêm**: lúc 00:00, `P` và `peak` về 0 và sàn về −1. Worst-case của vị thế còn mở được tính vào ngân sách của ngày mới, và lãi/lỗ của nó được ghi vào ngày đóng lệnh. Không bắt buộc đóng lệnh lúc nửa đêm. Time-stop tối đa vẫn là 24 giờ.
5. **Khối lượng do code tính, không do LLM**:
   - `risk_usd = min(risk_per_trade (0.40 USD), budget − Σ worst_case(đang mở))`
   - `qty = floor_to_step(risk_usd / (|entry−SL| + chi_phí_mỗi_đơn_vị))`
   - Kiểm tra lại `worst_case` sau khi làm tròn.
   - Notional < min notional của sàn: từ chối với lý do `size_below_min`.
   - Margin cần > số dư khả dụng, hoặc đòn bẩy cần > 3x: từ chối.
6. Tối đa 2 vị thế mở cùng lúc, mỗi cặp 1 vị thế.

Khi ngân sách còn lại không đủ cho một lệnh tối thiểu: không mở lệnh mới đến hết ngày, trừ khi `P` tăng lên nhờ một vị thế đang mở chốt lời. Các vị thế đang mở vẫn giữ SL, và chúng đã nằm trong ngân sách ngay từ lúc mở.

Mọi lần từ chối đều được ghi lại. **Decision bị từ chối vẫn được chấm độ chính xác**, để tách được "AI đoán đúng hay sai" khỏi "chốt chặn có làm mất cơ hội không".

### 8.7 Duyệt lệnh (`approval/`)

Interface `Approver.request(intent) -> approved | rejected | expired`.

- `AutoApprover` (chế độ paper): duyệt ngay. Lưu cả giá lúc ra quyết định lẫn giá lúc khớp.
- `TelegramApprover` (giai đoạn 2):
  - Gửi kết luận, lý do chính, entry/SL/TP, khối lượng, mức lỗ tối đa của lệnh, và hai nút ✅/❌.
  - Hết hạn sau 10 phút, hoặc khi giá lệch quá 0.3 × ATR so với lúc ra quyết định.
  - Chỉ nhận nút bấm từ `chat_id` có trong allowlist.
  - Khoá idempotent theo `intent_id` để không đặt lệnh hai lần.
  - Sau khi bấm duyệt, RiskGuard **chạy lại** với giá hiện tại rồi mới đặt lệnh.

### 8.8 Broker (`broker/`)

Interface chung: `open(intent)`, `close(position, reason)`, `on_market(event)`, `reconcile()`.

**PaperBroker** khớp lệnh theo hướng bi quan:
- **Vào lệnh market**: long khớp ở best ask, short khớp ở best bid (theo `bookTicker` tại thời điểm duyệt), cộng trượt giá và phí taker.
- **SL** (stop-market): kích hoạt khi giá khớp (`aggTrade`) chạm SL. Khớp ở mức tệ hơn giữa giá SL và giá tick kích hoạt, cộng trượt giá và phí taker.
- **TP** (limit, reduce-only): chỉ khớp khi giá **vượt qua** TP. Chạm đúng TP thì chưa tính. Khớp đúng giá TP, phí maker.
- **Time-stop**: đóng market sau `horizon_hours` của Decision, tối đa 24 giờ.
- **Funding**: tại mỗi mốc funding, trừ hoặc cộng `notional × funding_rate` theo đúng chiều vị thế.
- **Khoảng mất kết nối**: dùng nến 1 phút qua REST để kiểm tra xem SL/TP có bị chạm trong khoảng đó không. Nếu cả hai cùng chạm trong một nến thì **tính SL**.
- Bỏ qua thanh lý vì SL luôn nằm xa giá thanh lý. RiskGuard bảo đảm điều này bằng đòn bẩy ≤ 3x.

**LiveBroker** (Binance USDT-M, viết sẵn nhưng tắt mặc định):
- Gọi REST có ký HMAC. Đặt isolated margin và đòn bẩy, vào lệnh MARKET, sau đó đặt `STOP_MARKET` với `closePosition` và `TAKE_PROFIT_MARKET`, cả hai là reduce-only.
- Theo dõi khớp lệnh qua user data stream (listenKey, keepalive mỗi 30 phút).
- `reconcile()` khi khởi động: đọc vị thế và lệnh đang mở trên sàn để đồng bộ với SQLite. Vị thế nào không có SL thì đặt SL ngay hoặc đóng.
- Chỉ chạy khi `mode: live` **và** approver là Telegram **và** biến môi trường `CONFIRM_LIVE=yes`. Đọc API key từ `.env`, không ghi key vào log.
- Kiểm thử trên Binance Futures testnet ở giai đoạn 2, khi người dùng cung cấp testnet key. Hướng dẫn người dùng tạo key **không có quyền rút tiền**.

### 8.9 Lưu trữ (`storage/`, SQLite)

Các bảng: `debates` (snapshot features, output từng vai, model, thời gian, lượng dùng, trạng thái), `decisions`, `risk_checks`, `intents`, `orders`, `fills`, `positions`, `funding`, `daily_pnl`, `events` (heartbeat, mất kết nối, lỗi, chạm giới hạn).

Tất cả mốc thời gian lưu theo UTC. Khi báo cáo thì đổi sang giờ Việt Nam.

### 8.10 Chấm điểm và thống kê (`stats/`)

**Độ chính xác dự đoán** áp dụng cho **mọi** Decision, kể cả những lệnh không vào:
- *Đúng hướng*: so chiều lợi nhuận từ giá lúc ra quyết định đến các mốc +1h, +4h, +`horizon_hours` với `action`. Với `flat`, tính là đúng nếu |biến động| < 0.5 × ATR.
- *SL hay TP chạm trước*: với Decision long/short, kiểm tra trên giá thật xem SL hay TP bị chạm trước, hoặc không chạm cái nào cho đến hết horizon. Đây là thước đo chính.
- *Hiệu chỉnh độ tin cậy*: chia confidence thành các nhóm (0.5–0.6, 0.6–0.7, …) và so với tỉ lệ đúng thực tế. Tính thêm Brier score.
- Báo **khoảng tin cậy 95%** (Wilson) cho mỗi tỉ lệ, kèm cỡ mẫu.

**Giao dịch**: số lệnh, tỉ lệ thắng, lãi/lỗ trung bình, expectancy (USD và R), profit factor, PnL ròng (sau phí và funding, tách riêng từng khoản), max drawdown, số ngày chạm sàn lỗ, và chênh lệch giữa giá lúc ra quyết định với giá khớp. Chia theo cặp, theo chiều long/short, và theo nguồn kích hoạt (4h hay 1h).

**So sánh với mốc**:
- Buy-and-hold từng cặp trong cùng giai đoạn.
- "Luôn long với cùng quy tắc SL/TP theo ATR", tính trên nến.

**Vận hành**: số lượt tranh luận thành công/lỗi, thời gian trung bình, lượng dùng mà CLI báo, tổng thời gian mất dữ liệu.

**Báo cáo**:
- Lệnh `bot report` in kết quả ra terminal và ghi file `reports/report-YYYY-MM-DD.html` (một file tự chứa).
- Mỗi ngày lúc 00:05 tự ghi một bản tóm tắt.

### 8.11 Vận hành

- `bot run --mode paper` để chạy.
- `bot report` để xem báo cáo.
- `bot kill` bật kill switch. `bot unkill` tắt.
- Trong lúc chạy, gọi `SetThreadExecutionState` của Windows để giữ máy không ngủ.
- Ghi log ra file theo ngày, và ghi heartbeat vào `events` mỗi phút.
- **Giám sát ở GĐ1** (quyết định của người viết):
  - Một tác vụ Windows Task Scheduler chạy mỗi 5 phút. Nếu heartbeat cũ hơn 3 phút hoặc tiến trình không còn chạy, nó khởi động lại bot và hiện thông báo Windows (toast).
  - Bot cũng tự chạy lại sau khi máy khởi động lại.
  - Nếu người dùng đưa token Telegram sớm, cảnh báo sẽ được gửi thêm qua Telegram.
- Khởi động lại an toàn: nạp vị thế giả lập đang mở từ SQLite, tải bù dữ liệu cho khoảng thời gian bị mất, rồi chạy tiếp.

## 9. Kiểm thử

- **Unit test** (bắt buộc cho phần liên quan đến tiền):
  - RiskGuard: ngân sách ngày, làm tròn theo step, min notional, hệ số an toàn, phí.
  - Khớp lệnh của PaperBroker: SL/TP cùng nến, nhảy giá, funding, time-stop.
  - Chấm điểm: chạm trước, Wilson, Brier.
  - Chỉ báo: so với giá trị đã biết.
- **Test tích hợp**: phát lại luồng dữ liệu đã ghi, với một `FakeClaudeRunner` trả về Decision định sẵn, chạy từ đầu đến cuối pipeline mà không gọi Claude.
- **Chạy thử ngắn** trước khi chạy 1 tuần: 2–4 giờ trên dữ liệu thật với Claude thật, để đo lượt dùng và thời gian thực tế.
- LiveBroker: thêm test trên testnet ở giai đoạn 2.

## 10. Giai đoạn

1. **GĐ1 (làm ngay)**: dữ liệu, features, trigger, debate, RiskGuard, PaperBroker, lưu trữ, thống kê, báo cáo. Sau đó chạy thử ngắn, rồi **chạy giả lập 7 ngày**.
2. **GĐ2 (viết song song trong tuần chạy giả lập)**:
   - Người dùng muốn phần chạy thật được "tích hợp sẵn", nên LiveBroker và TelegramApprover được viết **trong lúc bản giả lập đang chạy 7 ngày**, không làm chậm việc bắt đầu chạy.
   - LiveBroker được kiểm thử trên Binance Futures testnet. Cần người dùng tạo testnet key (miễn phí, không cần tài khoản thật) và token Telegram.
   - Tắt mặc định, theo điều kiện ở mục 8.8.
3. **GĐ3 (người dùng tự quyết)**: chạy thật với vốn nhỏ.

## 11. Phần để người xây tự quyết

- Chọn thư viện: `websockets`/`httpx`, hoặc connector chính thức của Binance. Tính chỉ báo bằng pandas hay tự viết. Định dạng config.
- Cấu trúc module chi tiết, schema SQLite cụ thể, giao diện báo cáo HTML.
- Câu chữ của prompt từng vai, miễn là đúng yêu cầu ở mục 8.5.

## 12. Rủi ro đã biết

- **Một tuần là mẫu nhỏ** (khoảng 20–60 lệnh). Báo cáo phải ghi rõ khoảng tin cậy, không kết luận quá mức.
- **Giới hạn lượt dùng của gói Ultra** có thể làm hụt một số lượt tranh luận. Bot ghi lại, báo cáo nêu rõ, và fallback sang Sonnet.
- **Giả lập vẫn khác thật**: không mô phỏng độ sâu sổ lệnh khi khớp. Lệnh nhỏ nên ảnh hưởng thấp, và cách khớp bi quan bù phần nào.
- **Máy tắt hoặc mất mạng nhiều giờ**: khi chạy lại bot sẽ tải bù và ghi lại thời gian mất dữ liệu, nhưng không tranh luận bù cho những lượt đã lỡ.
