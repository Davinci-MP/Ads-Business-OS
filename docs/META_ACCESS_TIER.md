# Bộ chạy Access Tier (Official OAuth)

Trang `/config` có bộ chạy chỉ đọc, OWNER khởi động thủ công. Không khởi động sau deploy, không dùng manual token/env token/session token và không đổi cơ chế API/TOKEN hoặc Extension.

- GET `/api/v1/meta-review/access-tier`: tiến độ lượt hiện tại/gần nhất.
- POST `/api/v1/meta-review/access-tier/start`: `{ "calls": 520, "delay_seconds": 3 }`, giới hạn 1–2000 calls, delay 2–60 giây.
- POST `/api/v1/meta-review/access-tier/stop`: dừng trước request kế tiếp, kể cả đang delay. Request đã gửi có timeout 20 giây.

Chỉ dùng credential `META_REVIEW_OAUTH_*` hoặc `META_ACCESS_OAUTH_*` được ghi từ callback OAuth đã xác thực UID/App, có hạn dùng còn hiệu lực. Callback OAuth thường ghi `META_ACCESS_OAUTH_*` song song với token VIA, không ghi đè credential Review. Token cũ chưa có bản credential OAuth cần kết nối lại; không suy đoán nguồn của token nhập tay.

Mỗi token đọc GET `/me/adaccounts?fields=id,account_id,account_status,user_tasks&limit=25`, phân trang trong ngân sách calls. Chỉ TKQC có trạng thái 1 và quyền đọc/quản lý đã xác nhận được đưa vào vòng đọc:

| Graph v26.0 | Fields |
| --- | --- |
| GET `/act_ID/campaigns` | `id,name,status` |
| GET `/act_ID/adsets` | `id,name,status` |
| GET `/act_ID/ads` | `id,name,status` |
| GET `/act_ID/insights` | `date_start,date_stop,spend,impressions,clicks`, yesterday, level account |

Mọi request Graph thực tế (kể cả discovery và lỗi) đều tính trong tổng; không có retry nội bộ. Tự dừng ngay khi tỷ lệ lượt chạy dưới 90%, tính bằng số đếm chính xác trước khi làm tròn hiển thị. Nút Stop luôn khả dụng khi đang chạy. Khóa và tiến độ lưu trong `app_settings` mã hóa; khởi động lại tiến trình không tự chạy tiếp. Lượt RUNNING không heartbeat trên 120 giây hiển thị INTERRUPTED.

Cooldown 24 giờ lưu theo hash của token + ID TKQC, token đổi không kế thừa cooldown cũ. Lỗi token/user rate limit (4/17/190/613, HTTP 401/429) khóa toàn token; lỗi tài khoản (gồm 100/200/80004, HTTP 400/403) khóa cặp token/TKQC. Cooldown được kiểm tra trước mọi request. Không trả token/hash ra UI.

Thống kê lượt chạy là số liệu ứng dụng; Meta App Dashboard quyết định đủ điều kiện. Mục tiêu cấu hình 520 không bảo đảm đủ 500 request thành công nếu gặp lỗi/không có tài khoản hợp lệ. Chỉ số Meta Review dùng 500 calls gần nhất với ngưỡng **>=85%** (kể cả đúng 85%), tách khỏi ngưỡng dừng 90% của lượt chạy.

Billing không nằm trong bộ chạy. Khi truy vấn billing tổng hợp bị 400, đọc core không có field Billing, sau đó đọc funding, chu kỳ thanh toán, từng insights và users riêng. Một field tùy chọn lỗi 400/403 không xóa các field đọc được; `unavailable_fields` cho biết phần thiếu, số chưa biết trả null. Dư nợ thiếu gây lỗi để caller giữ dữ liệu cũ. Tiền tiếp tục Decimal/ROUND_HALF_UP, VND offset 1.

Nguồn: https://developers.meta.com/blog/updates-to-ads-management-standard-access-feature/ ; https://developers.facebook.com/docs/graph-api/guides/error-handling
