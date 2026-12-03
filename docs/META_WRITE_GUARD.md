# Guard ghi Meta và thử trên một TKQC

## Cấu hình

Guard chung tại `apps/api/app/core/meta_write.py`, được services và các connector ghi trực tiếp dùng chung. Token/OAuth/Token map và mã Extension không bị thay thế. Không migration.

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `ADSOS_META_WRITES_ENABLED` | `false` | Cho phép ghi thật khi môi trường cũng hợp lệ |
| `APP_ENV` / `ADSOS_APP_ENV` / `ENV` | `local` | Alias theo thứ tự ưu tiên; chỉ local/production được ghi, staging và tên lạ bị chặn |
| `ADSOS_META_WRITE_ALLOWLIST_IDS` | rỗng | Rỗng: giữ phạm vi cũ. Có ID: chỉ cho phép khi account hoặc BM đích khớp |

Allowlist bỏ `act_`, khoảng trắng hai đầu, loại trùng; chỉ chấp nhận ID số ASCII tối đa 32 ký tự. Giá trị sai bị từ chối khi nạp settings, không âm thầm biến thành danh sách rỗng. Danh sách không chọn token và không thay kiểm tra quyền Meta, LIVE hay chủ sở hữu.

## Phạm vi

- PR #45: Share Partner kiểm tra account hoặc BM đối tác; assigned_users kiểm tra account hoặc BM nguồn đã xác minh. Spend Cap/đổi tên/publish PAUSED kiểm tra account. Các route Meta Review khác cũng dùng chung guard; mẫu CRM và GET không bị khóa.
- PR #47: email xét account hoặc BM nguồn nhận lời mời, Partner xét account hoặc BM đối tác. Tạo/verify/revoke đều trả 403 nếu bị khóa hoặc ngoài danh sách. Worker lọc phạm vi trước LIMIT 50 để yêu cầu bị chặn không làm đói hàng đợi hợp lệ; không đổi trạng thái chờ của yêu cầu ngoài danh sách.
- Spend Cap cũ: cả API và manual Token, `/spend-cap` và `/bridge-spend-cap` khi `update_on_meta=true` trả 403 trước khi gọi Meta nếu bị chặn. Không fallback mock ngoài local. Nhánh `update_on_meta=false` vẫn chỉ đồng bộ DB. VND offset 1, USD 100 và ROUND_HALF_UP giữ nguyên; dùng helper offset và URL Graph hiện có, sửa hai tham chiếu cũ chưa định nghĩa. Chỉ xác nhận thành công khi Meta trả `success=true`.
- `_graph_post` và batch ghi: mỗi mutation phải được phép riêng trước khi gửi batch. Mutation trên campaign/object ID phải đọc `account_id` sở hữu để đối chiếu; không coi object ID là account. Không xác minh được thì chặn. Batch chỉ GET vẫn dùng được khi tắt ghi.
- Hàng đợi edit metaOs: kiểm tra môi trường/allowlist khi tạo và nhận lệnh, đối chiếu account với share trong DB; giữ lệnh chờ khi cấu hình thay đổi. Không thay giao thức/mã Extension.
- Like/comment seeding dùng cùng chốt môi trường/cờ ghi. Khi bật allowlist BM/TKQC, đường này không xác minh được account/BM nên không gửi POST; không coi post ID là account/BM.

Guard phía server không thu hồi thao tác đã hoàn tất hay hủy request đang chạy. Extension tự gọi Meta trong trình duyệt là runtime riêng; thay env backend không thể hủy một thao tác nó đã nhận/chạy. Giữ backup Token/Extension, không tự chuyển từ lỗi Official sang một luồng khác để vượt guard.

## Giá trị Railway thử đúng một TKQC

Chỉ áp dụng sau khi chủ dự án duyệt ghi thật, ưu tiên service/DB thử riêng, một VIA OAuth đủ MANAGE và một TKQC test. Ví dụ ID TKQC mẫu `123456789`:

```dotenv
ADSOS_APP_ENV=production
ADSOS_META_WRITES_ENABLED=true
ADSOS_META_WRITE_ALLOWLIST_IDS=123456789
ADSOS_SCHEDULER_ENABLED=true
ADSOS_CUSTOMER_SHEETS_WRITES_ENABLED=false
```

Không để `APP_ENV`/`ENV` xung đột; redeploy/restart sau đổi biến. Để chỉ giới hạn một account, chỉ điền account ID. Thêm BM ID cho phép các thao tác có BM đích đó khớp theo quy tắc OR, phạm vi rộng hơn một account. Không xóa allowlist để xử lý lỗi quyền: rỗng đồng nghĩa bỏ giới hạn ID khi cờ ghi đang bật.

OWNER đọc `GET /api/v1/meta-review/health`: cần `writes_enabled=true`, `allowlist_enabled=true`, `allowlist_count=1`. Health không xác nhận quyền token. Kiểm tra một request ngoài danh sách trả 403 và không phát sinh POST/DELETE Graph bằng log/mock trước thử thật.

Tại `/accounts` chọn đúng TKQC rồi Share Email BM (PR #47), hoặc `/adscheck` → tiện ích Official Đặt Spend Cap (PR #45). Email test đi qua PENDING_ACCEPT → Accept → ASSIGNED; worker hai phút, Telegram theo liên hệ khách đã xác minh. Xem `error_code/error_message` của request, không chỉ HTTP 200. Thu hồi/hoàn nguyên trong lúc cờ còn bật và ID còn trong allowlist; sau đó đặt `ADSOS_META_WRITES_ENABLED=false`, trả môi trường về staging và redeploy. Giữ allowlist để lần sau không vô tình mở toàn bộ.

Các bài kiểm thử dùng HTTP mock, không bật biến production hoặc gửi lời mời/ghi Meta/Sheets/Telegram thật trong phát triển.
