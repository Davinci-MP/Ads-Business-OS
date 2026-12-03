# Dashboard: chuyển ngày Việt Nam và khôi phục số liệu ngày

## Nguyên nhân trong mã trước bản sửa

Tại `2026-12-03 01:21+07:00` (`2026-12-02 18:21Z`), Dashboard đã tính ngày Việt Nam đúng. Không tìm thấy `date.today()` hoặc `datetime.utcnow().date()` trong các nhánh Dashboard/refresh đang xét; timestamp UTC của snapshot là hợp lệ để lưu trữ.

Hai đường đưa số ngày cũ vào ngày mới:

1. `operational_dashboard` cộng phần dương của `SyncedAdAccount.spend_today - snapshot_today`, tương đương lấy max, không đối chiếu ngày sync/ngày Meta. Giá trị cache 11.130.241 của ngày 02/12 vì vậy có thể được cộng sang ngày 03/12.
2. Batch Insights dùng `date_preset(today/yesterday/this_month)`, không lấy `date_start/date_stop`; sync lại chọn ngày VN sau khi HTTP hoàn tất để gán số vào snapshot. Ngày báo cáo theo timezone tài khoản hoặc request qua nửa đêm có thể bị gán sai nhãn ngày VN.

Snapshot account-day cũ còn dùng mốc cố định 23:55 theo ngày báo cáo và sửa đè số, khiến snapshot tương lai giả định có thể thắng bản sửa lấy lúc 01:21. Cache frozen giữ kết quả đó ở ngày quá khứ.

## Hành vi mới

- `core/meta_dates.py` dùng Asia/Ho_Chi_Minh; sync chốt ngày một lần trước HTTP và truyền `target_date` tới connector. Today/yesterday/month dùng time_range ngày cụ thể, yêu cầu `spend,date_start,date_stop`.
- Sai/thiếu ngày, số tiền không hợp lệ hoặc API lỗi: giữ dữ liệu đã xác minh, báo lỗi; không tạo snapshot zero thay lỗi. Response `data=[]` của edge Insights được yêu cầu bằng khoảng ngày cụ thể mới được hiểu là zero của khoảng đó.
- Snapshot account-day chỉ được ghi sau khi ngày trả về khớp ngày yêu cầu; gắn `META_API_DATED`. Ghi append tại thời điểm lấy thật; kết quả không đổi không thêm trùng. Zero đã xác minh cũng có snapshot để thay giá trị sai trước đó.
- Dashboard không cộng raw `spend_today` vào tổng tiền. Snapshot synthetic legacy của ngày hiện tại chưa có bằng chứng ngày bị bỏ qua; raw cache không bị xóa hoặc ghi zero. API trả `spend_data_status` và `unverified_today_accounts`; timestamp mới do quét billing/asset không đủ chứng minh ngày của chi tiêu.
- Khi có bản thay thế đã xác minh cho cùng account/ngày, snapshot legacy `META_API` chuyển UNVERIFIED, giữ nguyên số và lịch sử; append snapshot mới. Snapshot campaign thật/tích lũy và công thức tiền trôi không đổi.
- Cache dùng `dashboard_frozen:v2:...` để bỏ qua kết quả frozen phiên bản cũ. Staff CRM và scheduler Sheets nhận cả hai nguồn Meta hợp lệ; không ghi Sheets thật trong bản sửa này.
- Deep ingest Token/Extension vẫn giữ dữ liệu raw làm backup; thiếu metadata ngày thì không được tạo snapshot ngày VERIFIED. Không sửa mã Extension, Token toggle hoặc guard ghi Meta.

Billing health còn các preset theo timezone TKQC cho dữ liệu raw của màn hình tài sản; các giá trị đó không được tự gán vào snapshot ngày VN thiếu date_start/date_stop. `meta_sync` cho campaign vẫn lưu chi tiêu tích lũy và timestamp UTC thật, không đổi thành chi tiêu ngày hay sửa công thức checkpoint.

`time_range` lựa chọn nhãn ngày báo cáo của Meta, không tự quy đổi lại chi tiêu theo từng giờ giữa các timezone tài khoản. Không thêm công thức phân bổ giờ; tham chiếu [Meta Ad Account Insights](https://developers.facebook.com/docs/graph-api/reference/adaccount/insights/).

## Khôi phục riêng ngày 03/12

Không xóa bảng snapshot hay sửa số bằng SQL. Với phiên admin/staff đã đăng nhập:

1. Ngày hiện tại: bấm **Làm mới** trên Dashboard. UI hiện có gọi POST refresh rồi tải lại với `force_refresh=true`.
2. Nếu 03/12 đã là ngày quá khứ, gọi `POST /api/v1/dashboard/refresh-live-spend?target_date=2026-12-03`, rồi `GET /api/v1/dashboard/operational?date_from=2026-12-03&date_to=2026-12-03&force_refresh=true` bằng phiên JWT hiện có. POST chỉ GET Meta Insights và cập nhật snapshot CRM, không gọi mutation Meta.
3. Chỉ khi Meta trả khoảng ngày đúng mới thay thế dữ liệu legacy. Đối chiếu `ok`, `failed_count`, `errors`; `ok=false` có thể kèm cập nhật một phần, không có nghĩa ghi zero cho tài khoản lỗi. Không mở cờ ghi Meta/Sheets để sửa lỗi đọc Insights.
4. POST xóa các cache frozen Dashboard để lần GET kế tiếp tính lại. GET `force_refresh=true` riêng lẻ chỉ tính lại từ DB, không tự gọi Meta; không đủ để sửa snapshot sai chưa được xác minh lại.
5. Làm mới ngày quá khứ không đổi raw `spend_today` hoặc kéo lùi tổng tháng hiện tại. Bản legacy và số cũ còn nguyên để kiểm tra. Kiểm thử không tự chạy bước này trên production.

## Kiểm thử

Mốc 01:21 VN với raw cache ngày trước; timestamp mới nhưng không có ngày Meta; response ngày 02/12/thiếu ngày/kỳ sai; sửa snapshot 11.130.241 thành zero đã xác minh; retry idempotent; lỗi API giữ bản hợp lệ; endpoint refresh và cache; sửa ngày quá khứ giữ tổng tháng; batch truyền time_range và giữ date_start Meta trả về.
