# Chia sẻ TKQC qua Email BM và Partner BM

## Sử dụng

Tại `/accounts`, chọn TKQC rồi mở Chia sẻ BM; hoặc chọn một TKQC và tiện ích Chia sẻ BM/TKQC trên `/adscheck`. Chọn khách, BM nguồn, Email BM hoặc BM ID đối tác và các quyền cần cấp. Quyền mặc định là `ADVERTISE`, `ANALYZE`; người được mời vào BM có vai trò `EMPLOYEE`.

Email đã thuộc BM được cấp quyền ngay. Email chưa thuộc BM được đối chiếu lời mời đang chờ trước khi gửi lời mời mới. Không coi ID trả về từ lệnh mời là Business User đã Accept. Chỉ sau khi tìm thấy email trong `business_users` và Meta xác nhận cấp quyền mới chuyển `ASSIGNED`. Cùng TKQC có thể share cho nhiều khách/email/Partner BM. Nếu đã có `SyncedAdAccount.customer_id` hoặc assignment CRM hiện hành, chỉ cấp quyền Meta và giữ nguyên chủ công nợ, phí, assignment. Chỉ TKQC chưa có cả hai mới tự mở assignment và cập nhật chủ theo D-071; muốn chuyển chủ phải dùng thao tác CRM riêng có xác nhận (D-075).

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

Không cấp mới khi TKQC CRM không ACTIVE hoặc không xác minh được quan hệ BM nguồn. Chủ công nợ khác và yêu cầu share cho khách khác không chặn cấp quyền Meta. Khi thuộc owned/client của BM nguồn, trạng thái Meta (kể cả Cần thanh toán, DIE hoặc thiếu trạng thái) và thiếu `user_tasks`/MANAGE chỉ tạo cảnh báo audit `BM_SHARE_PRECHECK_WARNING`; vẫn gửi lệnh để Meta quyết định quyền thực tế. Đây không phải xác nhận tài khoản có thể chạy quảng cáo hay đã thanh toán. Lỗi quyền, tham số và rate limit được lưu theo từng yêu cầu; không giả lập thành công. Link mời chỉ hiển thị khi Meta trả URL HTTPS thuộc Facebook.

### Chẩn đoán BM và chọn token

- Thông báo gộp cũ nằm trong `connectors/meta_bm_share.py::assert_account`, được gọi bởi `services/bm_shares.py::process`. Code cũ chỉ so `business.id`, chỉ nhận trạng thái 1 và chỉ dùng OAuth/Token của `request.via_id`; DB `bm_id` không phải điều kiện trực tiếp của lỗi gộp. Vì vậy tài khoản được chia sẻ qua client BM, tài khoản nợ hoặc VIA thiếu quyền đều bị gộp cùng một lỗi.
- Đối chiếu chủ sở hữu từ GET `/act_{id}`. Nếu khác/thiếu BM nguồn, kiểm tra cả `/{bm}/owned_ad_accounts` và `/{bm}/client_ad_accounts` với phân trang. Client asset hợp lệ không bị loại chỉ vì chủ sở hữu là BM khác; quyền cuối cùng vẫn do Meta quyết định. Không đọc được edge/cursor không hợp lệ/đạt giới hạn 30 trang thì báo chưa xác minh, không kết luận tài khoản không thuộc BM.
- Ưu tiên OAuth của VIA ACTIVE không DIE có liên kết BM/TKQC (VIA chính và holder), sau đó OAuth ACTIVE khác. Kiểm tra scope qua `/me/permissions`, BM nguồn trong `/me/businesses`, và quan hệ TKQC. Ứng viên thiếu scope/không truy cập được sẽ nhường ứng viên kế tiếp; giữ Token của VIA yêu cầu làm backup sau OAuth. Không đòi MANAGE trong pre-check. Lỗi mạng/rate-limit dừng dò thay vì quét tiếp hàng loạt.
- Khi Meta từ chối quyền ở `business_users`, `assigned_users` hoặc `agencies`, trả `backup_available=true` cùng lỗi gốc đã lọc token/proof, HTTP và code. UI email có nút chuyển Extension giữ BM nguồn, TKQC, khách, email, tasks và lỗi; không tự gửi lại POST hoặc đánh dấu đã cấp quyền. Partner BM vẫn có nút mở Bridge hiện có nhưng chưa có chuyển form Partner tự động. Chưa thêm adapter AGraph/ZGraph/Metasuite vì chưa có hợp đồng API trong repo.
- Sau lượt xử lý thành công, đồng bộ `owner_bm_id` từ Meta; điền BM quản lý trống bằng BM nguồn đã chọn và giữ BM/client hiện hữu. Lượt lỗi giữ metadata cũ. Yêu cầu FAILED có thể bấm Kiểm tra lại sau khi sửa quyền; không tự gửi lại lời mời khi kết quả chưa rõ.

## Worker, chống trùng và thu hồi

- `active_key` chống trùng cặp TKQC + loại share + email/Partner BM, không giữ chỗ toàn TKQC. Cùng cặp đang PENDING_ACCEPT còn hạn trả lại yêu cầu hiện hữu, không sửa khách/quyền của yêu cầu đó. Thành công giải phóng key; khi tạo mới cũng giải phóng key legacy của yêu cầu kết thúc/lỗi/hết hạn. Lượt đang xử lý còn lease không được tạo chồng. Không có cờ force mới; vẫn kiểm tra lời mời chưa rõ kết quả trước khi gửi lại.
- Thông báo riêng theo khách nhận quyền truy cập Meta, không gửi số dư/công nợ của chủ TKQC sang khách nhận quyền khác. Thu hồi một share chỉ có thể đóng assignment mà chính luồng share đã tạo; share trên TKQC có chủ/assignment từ trước không liên kết để thu hồi assignment đó.

- Scheduler `bm_share_accept_sync` chạy mỗi hai phút, `max_instances=1`, kèm claim DB cho từng yêu cầu và lease BM/email để phối hợp giữa tiến trình. Mỗi lượt kiểm tra tối đa 50 yêu cầu, xoay vòng theo lần cập nhật.
- Chỉ quét `PENDING_ACCEPT`; hết 72 giờ chuyển `EXPIRED`. Nhân viên tạo yêu cầu phải còn hoạt động và còn quyền vận hành. Môi trường staging/chưa bật ghi Meta không chạy tác vụ ghi.
- Lưu checkpoint trước POST mời. Nếu timeout hoặc kết quả không rõ, không tự mời lại; `Kiểm tra lại` chỉ đối chiếu members/pending. HTTP từ chối rõ ràng cho phép thử lại thủ công sau khi sửa quyền. Yêu cầu `FAILED` không được worker retry liên tục.
- Thu hồi PENDING_ACCEPT hoặc FAILED chưa có liên kết assignment/thông báo đã cấp chỉ cập nhật REVOKED trong DB, xóa active_key/processing_at và cập nhật thời gian, bỏ qua connector/Meta/lease cũ. Không xóa người/lời mời BM dùng chung; quản lý lời mời đó trong Meta Business Settings. Bản ghi có dấu vết đã cấp không đi đường thu hồi local, kể cả status bị chuyển FAILED.
- Thu hồi ASSIGNED chọn token hiện có và chỉ gọi DELETE assigned_users/agencies cần thiết, không lặp account/OAuth/BM pre-check. Giữ kiểm tra grant dùng chung để không xóa quyền còn được yêu cầu khác sử dụng, giữ guard môi trường/allowlist và audit. Thu hồi quyền TKQC không xóa membership BM.
- Không đóng assignment được gán thủ công từ trước; không xóa grant Meta còn được một yêu cầu ASSIGNED khác của cùng account sử dụng. Khi Meta từ chối thu hồi, giữ nguyên quyền/assignment trong CRM và hiển thị lỗi.
- Extension Bridge mở luồng dự phòng cũ theo thao tác của admin, không tự chạy sau lỗi API và không coi mở Bridge là đã cấp quyền. Dừng yêu cầu chờ trước khi chuyển để tránh mời trùng. Cần kiểm tra kết quả thực tế của Bridge theo cơ chế hiện có.

## Telegram và phát hành

Tái sử dụng `TelegramOutbox` với trạng thái riêng `BM_SHARE_PENDING` để không cạnh tranh với flusher cũ. Mỗi yêu cầu tối đa một nhắc Accept và một thông báo cấp xong. Trước khi xếp và gửi, kiểm tra khách active, Chat ID cá nhân dương và username khớp duy nhất qua `get_verified_customer`; kiểm tra lại request/contact trước gửi và hủy tin đã lỗi thời. Tôn trọng công tắc ngưng gửi toàn cục. Khi Telegram chưa xác nhận nhận tin, không tự gửi lặp để tránh spam. Ngoài local, connector Telegram mock không được đánh dấu đã gửi thật.

Giữ nguyên `APP_ENV` và `ADSOS_META_WRITES_ENABLED`. Deploy không tự bật ghi thật. Kiểm thử dùng Graph/Telegram giả lập, không gửi mail mời hoặc thao tác tài khoản thật. Migration đã thử upgrade/downgrade/upgrade trên SQLite riêng và PostgreSQL riêng sao chép schema, không dữ liệu khách; sao lưu PostgreSQL trước phát hành đặt ngoài repo.

Guard chung bổ sung `ADSOS_META_WRITE_ALLOWLIST_IDS`: danh sách ID số hoặc `act_ID`, phân cách dấu phẩy. Rỗng giữ phạm vi cũ; có danh sách thì account hoặc BM đích phải khớp. Email BM xét account và BM nguồn nhận người; Partner xét account và BM đối tác, không dùng BM nguồn để bỏ qua giới hạn. Verify/revoke cũng chịu giới hạn; worker chỉ lấy các yêu cầu hợp lệ trước khi mở kết nối, giữ nguyên yêu cầu ngoài danh sách. Không dùng username/email/user ID làm ID được phép ghi. Hướng dẫn thử: `docs/META_WRITE_GUARD.md`.

## Telegram nhóm khách: đề xuất và duyệt 1-click (D-073)

Khách gửi ví dụ `share TKQC 123456789 act_222222222 về mail customer@example.com` vào nhóm đã liên kết. Cần email, ý định share/cấp quyền và ID; trò chuyện thông thường giữ luồng bot cũ. Mỗi tin tối đa 50 ID; loại trùng và hiển thị số thuần. Không tự gửi lời mời trước khi người vận hành duyệt.

1. Nhóm phải liên kết duy nhất một khách active qua `Customer.group_chat_id`, Telegram contact của khách, hoặc `Team.group_chat_id` với đúng một khách active. Nếu các ánh xạ xung đột, bỏ qua. Không nhận yêu cầu từ bot hoặc người gửi ẩn danh dưới tên nhóm.
2. Chỉ giữ TKQC LIVE/ACTIVE đang gán đúng khách, có BM nguồn xác định; loại TKQC chết, không tồn tại, thuộc khách khác hoặc xung đột assignment CRM. Không tiết lộ tên/chủ sở hữu của ID bị loại. Không có ID hợp lệ thì chỉ phản hồi ngắn trong nhóm, không tạo thẻ Admin.
3. Lưu `telegram_bm_share_proposals` (`o4d5e6f7a8b9`, reversible), chống trùng cùng khách/email/tập ID trong 10 phút. Gửi thẻ về Admin Chat ID cấu hình; nếu chưa có thì chọn Leader hợp lệ của Team. Nếu chưa có đích nhận, lưu chờ và scheduler thử tìm đích mỗi phút. Nhóm nhận thông báo chờ duyệt và ID bị loại.
4. **Xác thực người bấm bằng `callback_query.from.id`**, không dùng username, danh sách Leader đối tác gửi bill, hoặc chỉ tin Admin Chat ID. Phải khớp duy nhất `StaffMember.telegram_chat_id`, hồ sơ ACTIVE liên kết `StaffUser` active: OWNER/ADMIN duyệt mọi khách; STAFF_OPS chỉ duyệt khách thuộc Team đang hoạt động mà hồ sơ đó có `StaffTeamAssignment.is_active=true`, `manage_full_team=true`. Thiết lập tại quản lý Nhân viên/Team; Admin Chat ID chỉ quyết định nơi gửi thẻ, không tự cấp quyền duyệt. Người nhận cần mở bot trước nếu dùng chat riêng.
5. Callback phải khớp nonce, đúng chat và đúng message ID của thẻ. Trước duyệt kiểm tra lại ánh xạ nhóm, sở hữu/trạng thái TKQC và `core/meta_write.py`. Ghi bị khóa/staging/ngoài allowlist → `BLOCKED`, báo rõ trên thẻ Admin, giữ nút để thử lại sau khi cấu hình được phê duyệt; không báo thành công cho khách.
6. Claim DB `PROCESSING` trước khi gọi service PR #47 `bm_shares.create/process`, quyền `ADVERTISE`, `ANALYZE`, BM nguồn của từng TKQC. Bấm đúp không gọi lại. Kết quả từng ID lưu liên kết yêu cầu PR #47; trạng thái đề xuất `APPROVED`/`PARTIAL`/`FAILED`. Email đã trong BM được gán ngay; chưa Accept thì thông báo lời mời đã được Meta xác nhận, worker PR #47 mỗi hai phút tiếp tục theo dõi (hết hạn 72h). Không coi lời mời là đã cấp TKQC. Từ chối → `REJECTED`, không gọi Meta.
7. Sửa chính thẻ Admin, ghi người duyệt, bỏ nút khi kết thúc; thông báo kết quả vào nhóm gốc sau khi kiểm tra lại binding. Tái sử dụng `TelegramOutbox` trạng thái riêng `TG_SHARE_PENDING`, claim từng tin, tôn trọng Ngưng gửi toàn cục. Telegram timeout/kết quả không rõ → FAILED, không tự gửi lặp; cần đối chiếu log/outbox. Nếu tiến trình chết lúc `PROCESSING`, kiểm tra lịch sử proposal/PR #47 và Meta trước khi thao tác lại, không tự chạy lại POST chưa rõ kết quả.

Webhook/polling hiện có cùng dùng dispatcher này; không thêm endpoint công khai hay thay cơ chế secret webhook. Theo [Telegram FAQ](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get), để nhận tin nhắn thường trong nhóm, bot phải là quản trị viên hoặc tắt privacy mode. Giữ chế độ callback mặc định có `message` để xác thực đúng thẻ. Tham khảo [editMessageText](https://core.telegram.org/bots/api#editmessagetext).

Triển khai không đổi cờ ghi Meta/allowlist, không gửi mời thật trong test, không ghi Sheets hoặc sửa cơ chế Token/Extension. Có thể khóa bằng `ADSOS_META_WRITES_ENABLED=false`; quyền đã cấp thu hồi tại lịch sử Share BM hiện có, proposal không thay thế lịch sử đó.

## Tham chiếu contract

Đối chiếu [Business SDK v26.0 Business](https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/business.py), [BusinessRoleRequest](https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/businessrolerequest.py) và [AdAccount](https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/adaccount.py). Việc API thực tế cấp quyền còn phụ thuộc quyền ứng dụng, token, BM và chính sách Meta.
