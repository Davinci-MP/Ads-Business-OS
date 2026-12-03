# Chia sẻ TKQC qua Email BM và Partner BM

## Sử dụng

Tại `/accounts`, chọn TKQC rồi mở Chia sẻ BM; hoặc chọn một TKQC và tiện ích Chia sẻ BM/TKQC trên `/adscheck`. Chọn khách, BM nguồn, Email BM hoặc BM ID đối tác và các quyền cần cấp. Quyền mặc định là `ADVERTISE`, `ANALYZE`; người được mời vào BM có vai trò `EMPLOYEE`.

Email đã thuộc BM được cấp quyền ngay. Email chưa thuộc BM được đối chiếu lời mời đang chờ trước khi gửi lời mời mới. Không coi ID trả về từ lệnh mời là Business User đã Accept. Chỉ sau khi tìm thấy email trong `business_users` và Meta xác nhận cấp quyền mới chuyển `ASSIGNED`, mở assignment CRM và cập nhật `SyncedAdAccount.customer_id`.

Phí dùng quy tắc hiện có: phí tháng hiện tại theo giờ Việt Nam, fallback phí khách; chỉ điền khi TKQC chưa có mức phí riêng. Lịch sử assignment được giữ nguyên. Từ đó bot và quy trình Sheets hiện có nhận diện khách qua liên kết DB; chức năng này không ghi trực tiếp vào Sheets.

## API nội bộ

Tất cả endpoint yêu cầu JWT của `OWNER`, `ADMIN` hoặc `STAFF_OPS`:

| Phương thức | Đường dẫn | Chức năng |
| --- | --- | --- |
| POST | `/api/v1/ad-accounts/share-bm` | Tạo yêu cầu và xử lý lần đầu |
| GET | `/api/v1/ad-accounts/share-bm` | Lịch sử, lọc `customer_id`, `status`; phân trang `limit`, `offset` |
| POST | `/api/v1/ad-accounts/share-bm/{id}/verify` | Kiểm tra Accept và hoàn tất cấp quyền |
| POST | `/api/v1/ad-accounts/share-bm/{id}/revoke` | Thu hồi quyền của yêu cầu và đóng assignment do quy trình tạo khi không còn yêu cầu khác sử dụng |

Ví dụ body tạo yêu cầu (ID minh họa):

```json
{
  "customer_id": 123,
  "ad_account_id": "123456789",
  "business_id": "987654321",
  "share_mode": "email",
  "target_value": "customer@example.com",
  "tasks": ["ADVERTISE", "ANALYZE"]
}
```

`ad_account_id` trong API là ID Meta dạng số, không phải khóa nội bộ của bảng `ad_accounts`. Trong DB, trường cùng tên là FK tới bảng đó. `act_` chỉ được thêm trong connector khi gọi Graph. Với `partner_bm`, `target_value` là BM ID đối tác. Bảng `bm_share_requests` có migration `n3c4d5e6f7a8` nâng cấp/hoàn nguyên độc lập.

## Graph API và token

Tái sử dụng `MetaReviewConnector` hiện có, Graph v26.0, appsecret proof và thứ tự token hiện hành: OAuth của VIA nguồn trước, token VIA hợp lệ làm dự phòng. Không sửa API/TOKEN toggle, Access Tier hoặc mã Extension.

| Thao tác | Endpoint Meta | Tham số chính |
| --- | --- | --- |
| Kiểm tra chủ sở hữu/quyền | GET `/act_{id}` | `id,account_status,user_tasks,business{id}` |
| Tìm người đã Accept | GET `/{business_id}/business_users` | `id,name,email,role`, phân trang |
| Tìm lời mời | GET `/{business_id}/pending_users` | `email`, `id,email,invite_link`, phân trang |
| Mời người | POST `/{business_id}/business_users` | `email`, `role=EMPLOYEE` |
| Cấp TKQC | POST `/act_{id}/assigned_users` | `business`, `user`, JSON `tasks` |
| Share Partner | POST `/act_{id}/agencies` | `business`, JSON `permitted_tasks` |
| Thu hồi người | DELETE `/act_{id}/assigned_users` | `user` |
| Thu hồi Partner | DELETE `/act_{id}/agencies` | `business` |

Không cấp mới khi TKQC CRM không ACTIVE, tài khoản Meta không LIVE, không thuộc BM nguồn, token thiếu MANAGE, hoặc account thuộc/đang dành cho khách khác. Lỗi quyền, tham số và rate limit được lưu theo từng yêu cầu bằng mã và thông báo tiếng Việt; không giả lập thành công. Link mời chỉ hiển thị khi Meta trả URL HTTPS thuộc Facebook.

## Worker, chống trùng và thu hồi

- Scheduler `bm_share_accept_sync` chạy mỗi hai phút, `max_instances=1`, kèm claim DB cho từng yêu cầu và lease BM/email để phối hợp giữa tiến trình. Mỗi lượt kiểm tra tối đa 50 yêu cầu, xoay vòng theo lần cập nhật.
- Chỉ quét `PENDING_ACCEPT`; hết 72 giờ chuyển `EXPIRED`. Nhân viên tạo yêu cầu phải còn hoạt động và còn quyền vận hành. Môi trường staging/chưa bật ghi Meta không chạy tác vụ ghi.
- Lưu checkpoint trước POST mời. Nếu timeout hoặc kết quả không rõ, không tự mời lại; `Kiểm tra lại` chỉ đối chiếu members/pending. HTTP từ chối rõ ràng cho phép thử lại thủ công sau khi sửa quyền. Yêu cầu `FAILED` không được worker retry liên tục.
- Thu hồi một yêu cầu chưa Accept chỉ dừng theo dõi trong CRM; không xóa người/lời mời BM dùng chung. Quản lý lời mời đó trong Meta Business Settings. Thu hồi quyền TKQC không xóa membership BM.
- Không đóng assignment được gán thủ công từ trước; không xóa grant Meta còn được một yêu cầu ASSIGNED khác của cùng account sử dụng. Khi Meta từ chối thu hồi, giữ nguyên quyền/assignment trong CRM và hiển thị lỗi.
- Extension Bridge mở luồng dự phòng cũ theo thao tác của admin, không tự chạy sau lỗi API và không coi mở Bridge là đã cấp quyền. Dừng yêu cầu chờ trước khi chuyển để tránh mời trùng. Cần kiểm tra kết quả thực tế của Bridge theo cơ chế hiện có.

## Telegram và phát hành

Tái sử dụng `TelegramOutbox` với trạng thái riêng `BM_SHARE_PENDING` để không cạnh tranh với flusher cũ. Mỗi yêu cầu tối đa một nhắc Accept và một thông báo cấp xong. Trước khi xếp và gửi, kiểm tra khách active, Chat ID cá nhân dương và username khớp duy nhất qua `get_verified_customer`; kiểm tra lại request/contact trước gửi và hủy tin đã lỗi thời. Tôn trọng công tắc ngưng gửi toàn cục. Khi Telegram chưa xác nhận nhận tin, không tự gửi lặp để tránh spam. Ngoài local, connector Telegram mock không được đánh dấu đã gửi thật.

Giữ nguyên `APP_ENV` và `ADSOS_META_WRITES_ENABLED`. Deploy không tự bật ghi thật. Kiểm thử dùng Graph/Telegram giả lập, không gửi mail mời hoặc thao tác tài khoản thật. Migration đã thử upgrade/downgrade/upgrade trên SQLite riêng và PostgreSQL riêng sao chép schema, không dữ liệu khách; sao lưu PostgreSQL trước phát hành đặt ngoài repo.

Guard chung bổ sung `ADSOS_META_WRITE_ALLOWLIST_IDS`: danh sách ID số hoặc `act_ID`, phân cách dấu phẩy. Rỗng giữ phạm vi cũ; có danh sách thì account hoặc BM đích phải khớp. Email BM xét account và BM nguồn nhận người; Partner xét account và BM đối tác, không dùng BM nguồn để bỏ qua giới hạn. Verify/revoke cũng chịu giới hạn; worker chỉ lấy các yêu cầu hợp lệ trước khi mở kết nối, giữ nguyên yêu cầu ngoài danh sách. Không dùng username/email/user ID làm ID được phép ghi. Hướng dẫn thử: `docs/META_WRITE_GUARD.md`.

## Tham chiếu contract

Đối chiếu [Business SDK v26.0 Business](https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/business.py), [BusinessRoleRequest](https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/businessrolerequest.py) và [AdAccount](https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/adaccount.py). Việc API thực tế cấp quyền còn phụ thuộc quyền ứng dụng, token, BM và chính sách Meta.
