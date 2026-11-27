# cdbot

Bot paper-trading Binance chạy tự động bằng Python.

## Vận hành

Chạy mọi lệnh từ thư mục gốc repo, dùng `.venv\Scripts\python`.

### Kiểm tra trước khi để bot chạy nhiều ngày

Watchdog chỉ chạy khi bạn đang đăng nhập Windows, nên máy phải giữ phiên đăng nhập suốt đợt chạy.

- [ ] Tạm dừng Windows Update 2 tuần (Settings → Windows Update → Pause updates), để máy không tự khởi động lại.
- [ ] Tắt Sleep và Hibernate khi cắm sạc (Settings → System → Power: "When plugged in" → Never; `powercfg /hibernate off`).
- [ ] Giữ tài khoản đăng nhập: không Sign out; nếu máy có thể khởi động lại thì bật tự đăng nhập (auto sign-in).
- [ ] Đã cài watchdog (`scripts\install_watchdog.ps1`) và `-DryRun` báo bot khỏe.
- [ ] Mỗi ngày mở báo cáo mới trong `reports\` và xem `data\watchdog.log`; bot dừng ghi heartbeat khi mất dữ liệu thị trường quá 10 phút để watchdog khởi động lại.

### Chạy bot

```
.venv\Scripts\python -m cdbot.cli run --mode paper
```

Bot ghi heartbeat vào SQLite mỗi 60 giây và ghi PID vào `data\bot.pid` (xóa khi thoát bình thường).
Mỗi lúc chỉ chạy được một bot: bot giữ khóa `data\bot.lock`; lần chạy thứ hai in thông báo và thoát mã 3.
Kiểm tra lần heartbeat gần nhất: `.venv\Scripts\python -m cdbot.cli heartbeat-age` (in số giây; in `none` và thoát mã 1 nếu chưa có).

### Báo cáo

```
.venv\Scripts\python -m cdbot.cli report [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

In tóm tắt ra màn hình và ghi file HTML vào `reports\`. Báo cáo ngày do bot tự tạo cũng nằm trong `reports\`.

### Kill switch

- Dừng giao dịch: `.venv\Scripts\python -m cdbot.cli kill` (tạo file `data\KILL`).
- Bật lại: `.venv\Scripts\python -m cdbot.cli unkill`.

### Watchdog (tự khởi động lại)

Watchdog là Scheduled Task `cdbot-watchdog`, chạy mỗi 5 phút và khi đăng nhập, chỉ khi bạn đang đăng nhập.
Nếu heartbeat cũ hơn 180 giây hoặc `data\bot.pid` không còn là tiến trình python đang chạy, nó dừng tiến trình treo (nếu có), chạy lại bot ở chế độ ẩn và hiện thông báo (BurntToast nếu có, không thì `msg`).
Watchdog cũng giữ trang theo dõi luôn chạy ở http://127.0.0.1:8787 (chỉ đọc dữ liệu, chỉ mở được trên máy này). Nếu trang tắt, tối đa 5 phút sau nó tự bật lại. Mở thủ công: `.venv\Scripts\python -m cdbot.cli web`.

Bot đang khỏe thì watchdog không làm gì. Heartbeat còn mới (≤ 180 giây) thì watchdog không bao giờ chạy thêm bot, kể cả khi `data\bot.pid` mất hoặc sai.

- Cài: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_watchdog.ps1`
- Gỡ: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\uninstall_watchdog.ps1`
- Thử không tác động: `powershell -NoProfile -File scripts\watchdog.ps1 -DryRun`

Lưu ý: kill switch chỉ dừng giao dịch, không dừng tiến trình, nên watchdog không khởi động lại bot vì kill switch.
Để dừng hẳn bot, gỡ watchdog trước rồi mới tắt tiến trình.

### Vị trí log và dữ liệu

| Thứ | Đường dẫn |
|---|---|
| Log bot (xoay theo ngày, giữ 30 ngày) | `data\logs\cdbot.log` |
| Log watchdog | `data\watchdog.log` |
| Cơ sở dữ liệu | `data\cdbot.sqlite` |
| Báo cáo HTML | `reports\` |
| PID bot | `data\bot.pid` |

## Đợt chạy giả lập 7 ngày

- Bắt đầu: **2026-11-27 23:36** (giờ Việt Nam), luật chất lượng `bc5913d` (độ tự tin ≥ 0,60, lợi thế ≥ 0,15R sau phí).
- 2026-11-28 ~00:10: trước lượt tranh luận đầu tiên, mở rộng lên 6 cặp (thêm XRPUSDT, DOGEUSDT, BNBUSDT) và nâng giới hạn lên 80 lượt/ngày. Khung thời gian giữ nguyên nến 1h/4h.
- Kết thúc dự kiến: **2026-12-04 23:36**.
- Dữ liệu chạy thử trước đó được cất ở `data\smoke-2026-11-27\` (không tính vào thống kê).
- Báo cáo tổng kết: `.venv\Scripts\python -m cdbot.cli report --from 2026-11-27 --to 2026-12-04`

## Thử nghiệm nến 15 phút (chạy song song)

- Thư mục riêng `..\cdbot-15m` (git worktree, nhánh `exp/15m`), dữ liệu riêng trong `data\` của thư mục đó.
- Cấu hình `config.15m.yaml`: nến 15m/1h, chỉ tranh luận khi có tín hiệu 15m (không tranh luận định kỳ mỗi giờ), tối đa 80 lượt/ngày; các luật rủi ro giống bot chính.
- Web: http://127.0.0.1:8788. Watchdog riêng: task `cdbot-15m-watchdog`.
- Cài: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_watchdog.ps1 -TaskName cdbot-15m-watchdog -Config config.15m.yaml -WebPort 8788`
- Báo cáo: `.venv\Scripts\python -m cdbot.cli --config config.15m.yaml report --from 2026-11-28 --to 2026-12-05`
