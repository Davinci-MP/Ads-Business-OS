# Lộ trình Ưu tiên Số 1 (Bám sát 100% cấu trúc hiện có của Ads-Business-OS cho Codex)

Tài liệu này bám sát chính xác tên **tệp, model, cột DB và hàm sẵn có** trên nhánh `main` của [Davinci-MP/Ads-Business-OS](https://github.com/Davinci-MP/Ads-Business-OS) — tái sử dụng tối đa hạ tầng đang chạy (`SyncedAdAccount`, `SheetReportSource`, `SheetReportCustomerLink`, `calculate_via_daily_reporting_rows`, `writeback_reporting_rows_to_sheets`, `checkpoint_9h_job`, `TelegramOutbox`) thay vì tạo mới các bảng/service trùng lặp.

## 1. Luồng 5 bước bám sát cấu trúc sẵn có

```
[1] Meta Graph API (connectors/meta.py + services/meta_sync.py)
        └─ Sửa chia 100.0 -> Decimal theo tiền tệ (VND ÷ 1, USD ÷ 100) + lấy insights hôm qua
        ▼
[2] Đối chiếu gắn khách trên /adscheck (models/via.py: SyncedAdAccount.customer_id & service_fee_rate)
        └─ Hợp nhất với AdAccountAssignment (models/ad_account.py); lọc TK có chi tiêu chưa gắn khách
        ▼
[3] Tổng hợp chi tiêu & ngân sách còn lại (services/sheet_writer.py: calculate_via_daily_reporting_rows)
        └─ Lọc khách active có chi tiêu > 0; lấy số dư từ customer_sheets_overview / prepaid.py
        ▼
[4] Ghi Google Sheet có sẵn (services/sheet_writer.py: writeback_reporting_rows_to_sheets)
        └─ Tận dụng SheetReportSource + SheetReportCustomerLink; vá lỗi ghi đè A:H để KHÔNG đè công thức + thêm Cell Note
        ▼
[5] Gửi báo cáo Telegram khách (services/telegram_bot.py + jobs/meta_sync_job.py + DAILY_REPORT_SCHEDULE)
        └─ Đẩy chi tiêu hôm qua & ngân sách còn lại tới đúng telegram_chat_id (chat riêng, cách ly customer_id, retry qua TelegramOutbox)

```

## 2. Bản đồ chỉnh sửa chính xác từng tệp hiện có

### Bước 1 — Chuẩn hóa đọc dữ liệu TKQC qua Official Meta API

* **Tệp hiện có:** [apps/api/app/connectors/meta.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/connectors/meta.py), [apps/api/app/services/meta_sync.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/services/meta_sync.py)

* **Việc cần sửa (không viết lại từ đầu):**

  * Trong `connectors/meta.py` (dòng \~629–676): thay phép chia `100.0` (float) cho `amount_spent`, `balance`, `spend_cap`, `threshold_amount` bằng `Decimal` (`ROUND_HALF_UP`) theo bảng `ZERO_DECIMAL_CURRENCIES = {"VND", "JPY", "KRW", "IDR", "TWD", "CLP"}` (chia `1` cho tiền không có số lẻ, chia `100` cho `USD`/`EUR`...).

  * Bổ sung hàm `get_account_yesterday_spend(meta_ad_account_id)` gọi `GET /act_{id}/insights?date_preset=yesterday&level=account&fields=spend,account_currency` có retry backoff cho mã lỗi rate-limit `#17` / `#80004`.

### Bước 2 — Kiểm tra gắn khách & Ghi chú trên `SyncedAdAccount`

* **Tệp hiện có:** [apps/api/app/models/via.py](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/models/via.py) (`SyncedAdAccount`), [apps/api/app/models/ad_account.py](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/models/ad_account.py) (`AdAccountAssignment`), [apps/api/app/api/v1/ads_check.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/api/v1/ads_check.py)

* **Chú ý tên cột thực tế trong DB:**

  * `SyncedAdAccount` đã có sẵn: `customer_id` (`FK -> customers.id`), **`service_fee_rate`** (`Numeric(6, 4)` — *không phải `service_fee_percent`*), `amount_spent`, `total_spend`, `balance`, `currency`.

  * `SyncedAdAccount` hiện **chưa có cột `note`**: chỉ cần thêm 1 migration Alembic nhẹ bổ sung `note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)` vào `synced_ad_accounts` và cho phép cập nhật `note` trong `PATCH /ads-check/accounts/{account_id}`.

  * Khi đối chiếu tài khoản gắn khách, giữ đúng logic hợp nhất `SyncedAdAccount.customer_id` và `AdAccountAssignment` (khử trùng theo `act_id` đã bỏ tiền tố `act_`), tách riêng danh sách tài khoản có chi tiêu nhưng `customer_id is None` để báo Admin.

### Bước 3 & 4 — Nâng cấp ghi Google Sheet có sẵn trong `sheet_writer.py` (KHÔNG đè công thức)

* **Tệp hiện có:** [apps/api/app/services/sheet_writer.py](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/services/sheet_writer.py), [apps/api/app/models/sheet_reports.py](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/models/sheet_reports.py)

* **Tận dụng nguyên cơ chế đang chạy:**

  * Giữ nguyên cách tìm `spreadsheet_id` từ `SheetReportSource` (`period == YYYY-MM`, `active == True`), tìm tab khách từ `SheetReportCustomerLink` (`tab_by_id` → `tab_by_title`), tìm dòng ngày từ `source_rows` (`max_row_num = 3`, so khớp cột `A` với `date_iso`/`date_vn` để ra `UPDATED_EXISTING_ROW` hay `INSERTED_NEW_ROW`), và ghi log vào `MaxcareActivityLog`.

* **Vá 3 điểm hở thực tế đang có trong `sheet_writer.py`:**

  1. **Sửa lỗi ghi đè cả dải `A{row_idx}:H{row_idx}`:** Hiện tại `calculate_via_daily_reporting_rows` tính `cells_to_update` có chọn lọc, nhưng `writeback_reporting_rows_to_sheets` lại ghi đè nguyên `A:H` (làm mất cột `D`/`E` khi update dòng cũ và ghi đè công thức nếu cột `G`/`H` đang chứa `=F...*4%`). Cần đọc trước `valueRenderOption="FORMULA"` cho dòng đích và **bỏ qua mọi ô đang bắt đầu bằng `=`**, chỉ ghi từng ô dữ liệu lẻ (`A`, `B`, `C`, `F`, và `G`/`H` chỉ khi ô đó chưa có công thức; tuyệt đối giữ nguyên `J`, `K`).

  2. **Thêm ghi Cell Note (ghi chú ẩn góc ô):** Sau khi `values:batchUpdate` xong, gọi thêm `spreadsheets.batchUpdate` với `updateCells` (`fields: "note"`) trên ô chi tiêu `F{row_idx}` ghi rõ `Auto 09:00 | {account_ids_str} | {note}` để đối soát không làm vỡ bố cục Sheet.

  3. **Bỏ qua khách không có chi tiêu (`spend <= 0`):** Chỉ ghi Sheet và gửi thông báo cho khách có phát sinh chi tiêu trong ngày báo cáo.

### Bước 5 — Gửi báo cáo chi tiêu hôm qua & ngân sách còn lại qua Bot Telegram

* **Tệp hiện có:** [apps/api/app/services/telegram_bot.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/services/telegram_bot.py), [apps/api/app/services/automation_rules.py](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/services/automation_rules.py), [apps/api/app/jobs/meta_sync_job.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/jobs/meta_sync_job.py), [apps/api/app/jobs/scheduler.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/jobs/scheduler.py)

* **Nối thẳng vào hạ tầng đang chạy:**

  * Trong `services/telegram_bot.py`: tái sử dụng `customer_scope` (khách `is_active == True`, có `telegram_chat_id` hợp lệ) và `customer_sheets_overview` / `prepaid` để lấy **ngân sách còn lại** chính xác của đúng `customer.id`, gửi tin HTML đã escape chứa: chi tiêu hôm qua theo từng TKQC, tổng chi tiêu, phí dịch vụ (`service_fee_rate` hoặc mặc định `4%`) và ngân sách còn lại. Lỗi gửi đẩy vào `TelegramOutbox` có sẵn.

  * Trong `services/automation_rules.py`: nâng cấp rule **`DAILY_REPORT_SCHEDULE`** (hiện mới nhắc Admin gõ `/baocao today` không có cooldown) — thêm kiểm tra chống gửi trùng theo ngày (`last_triggered_at` cùng ngày `Asia/Ho_Chi_Minh`) thay vì bắn lặp lại mỗi lần evaluate.

  * Trong `jobs/scheduler.py` & `jobs/meta_sync_job.py`: thêm job `daily_customer_dispatch_job` chạy lúc **09:05 `Asia/Ho_Chi_Minh`** (sau `checkpoint_9h_job` 09:00), có cờ bật/tắt trong `app_settings` (`auto_sheet_writeback_enabled`, `auto_telegram_customer_report_enabled` mặc định `False` để bạn test `dry_run=True` trước trên `/adscheck`).

## 3. Prompt mẫu bám sát 100% cấu trúc hiện có cho Codex

```
Hãy triển khai luồng vận hành ưu tiên số 1 cho Ads-Business-OS theo đúng chuỗi 5 bước (AdsCheck đọc TKQC -> kiểm tra gắn khách -> có chi tiêu thì điền Google Sheet có sẵn -> gửi chi tiêu hôm qua & ngân sách còn lại cho khách qua Telegram Bot), BÁM SÁT 100% cấu trúc model/service hiện có và KHÔNG tạo bảng trùng lặp:

1. Meta API chuẩn tiền tệ (apps/api/app/connectors/meta.py):
   - Sửa đoạn chia 100.0 (float) sang Decimal (ROUND_HALF_UP) với ZERO_DECIMAL_CURRENCIES = {"VND", "JPY", "KRW", "IDR", "TWD", "CLP"} (chia 1, còn lại chia 100).
   - Bổ sung hàm get_account_yesterday_spend(meta_ad_account_id) gọi /act_{id}/insights?date_preset=yesterday&level=account&fields=spend,account_currency có retry backoff cho lỗi #17/#80004.

2. Model SyncedAdAccount & API /ads-check (apps/api/app/models/via.py, apps/api/app/api/v1/ads_check.py):
   - Giữ nguyên các cột sẵn có trên SyncedAdAccount (customer_id, service_fee_rate, amount_spent, total_spend, balance, currency).
   - Tạo 1 Alembic migration nhỏ thêm cột note: Mapped[Optional[str]] (Text, nullable=True) vào synced_ad_accounts và cho phép PATCH /ads-check/accounts/{account_id} cập nhật thêm note.

3. Nâng cấp apps/api/app/services/sheet_writer.py (tận dụng nguyên calculate_via_daily_reporting_rows & writeback_reporting_rows_to_sheets):
   - Giữ nguyên cơ chế tìm SheetReportSource (period=YYYY-MM, active=True), SheetReportCustomerLink và log vào MaxcareActivityLog.
   - Vá lỗi writeback_reporting_rows_to_sheets đang ghi đè nguyên dải A:H: trước khi ghi thật, đọc dòng đích với valueRenderOption="FORMULA"; tuyệt đối KHÔNG ghi đè bất kỳ ô nào đang bắt đầu bằng "=" (đặc biệt cột G/H) và không chạm cột D/E khi UPDATED_EXISTING_ROW, không chạm J/K.
   - Bổ sung gọi spreadsheets.batchUpdate (updateCells fields="note") để ghi Cell Note vào ô chi tiêu F{row_idx} (kèm mã TKQC và SyncedAdAccount.note).
   - Chỉ xử lý các khách có chi tiêu > 0 trong ngày báo cáo; trả kèm danh sách tài khoản có chi tiêu nhưng customer_id is None (chưa gắn khách) để báo Admin.

4. Gửi báo cáo Telegram khách & Nối lịch 09:05 (apps/api/app/services/telegram_bot.py, apps/api/app/services/automation_rules.py, apps/api/app/jobs/meta_sync_job.py, apps/api/app/jobs/scheduler.py):
   - Thêm hàm send_customer_daily_report(session, report_date_str, customer_ids=None, dry_run=True) lấy dữ liệu từ calculate_via_daily_reporting_rows + ngân sách còn lại từ customer_sheets_overview/prepaid, chỉ gửi tới khách active có telegram_chat_id (chat riêng, tuyệt đối cách ly theo customer_id, escape HTML, lỗi đẩy vào TelegramOutbox).
   - Thêm kiểm tra cooldown cùng ngày (Asia/Ho_Chi_Minh) cho rule DAILY_REPORT_SCHEDULE trong automation_rules.py để không gửi trùng.
   - Đăng ký job 09:05 (Asia/Ho_Chi_Minh) trong scheduler.py gọi writeback_reporting_rows_to_sheets + send_customer_daily_report, khóa sau cờ app_settings (mặc định tắt để test dry_run trước), và gửi 1 tin tóm tắt (kèm danh sách TK có chi tiêu chưa gắn khách) về admin_chat_id.

5. Nút chạy thử & kiểm chứng:
   - Mở endpoint bảo vệ bằng require_local_admin_or_owner để gọi luồng trên từ /adscheck với tham số dry_run=true|false.
   - Viết unit test trong apps/api/tests/ kiểm tra: quy đổi Decimal VND/USD, không ghi đè ô công thức "=" trong sheet_writer.py, tách TK chưa gắn khách, cooldown DAILY_REPORT_SCHEDULE và cách ly Telegram theo customer_id. Chạy pytest -q tests pass 100%.

```