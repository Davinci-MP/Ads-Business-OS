# Official Marketing workflows

Các endpoint `/api/v1/adscheck` yêu cầu JWT và vai trò OWNER, ADMIN hoặc STAFF_OPS. Request Graph dùng Bearer token của VIA, v26.0 và appsecret_proof hiện có; thống kê lệnh ghi qua Meta Review. Không dùng mock khi live lỗi.

| Tác vụ | Endpoint CRM | Graph |
| --- | --- | --- |
| Share Partner BM | POST `/accounts/share-bm?via_id=…` | POST `act_ID/agencies`, `business`, `permitted_tasks` |
| Thành viên BM | GET `/businesses/ID/users?via_id=…` | GET `ID/business_users`, có phân trang |
| Cấp quyền TKQC | POST `/accounts/assign-bm-user?via_id=…` | Kiểm tra BM sở hữu, xác nhận thành viên, POST `act_ID/assigned_users`, `user`, `tasks` |
| Spend Cap | POST `/accounts/ID/settings?via_id=…` | POST `act_ID`, tiền Decimal theo VND/USD |
| Đọc đối tượng | GET `/accounts/ID/saved-audiences?via_id=…` | GET `act_ID/saved_audiences`, có phân trang |
| Lưu đối tượng CRM | POST `/accounts/ID/audience-templates` | Không ghi Meta |
| Lưu/nạp mẫu | GET `/accounts/ID/templates`, POST `/accounts/ID/drafts` | Dùng bảng `saved_ad_assets` hiện có |
| Tạo từ bản nháp | POST `/accounts/ID/drafts/DRAFT_ID/publish?via_id=…` | Campaign và adsets PAUSED, cần `confirm=true` |

Ghi thật vẫn cần `APP_ENV=production` (hoặc local để thử nghiệm) và `ADSOS_META_WRITES_ENABLED=true`; staging chỉ đọc Graph. Phát hành mã không tự bật cờ này.

`ADSOS_META_WRITE_ALLOWLIST_IDS` rỗng giữ phạm vi cũ; danh sách có giá trị giới hạn TKQC hoặc BM đích. Spend Cap/publish xét TKQC, Share Partner xét TKQC hoặc BM đối tác, assigned_users xét TKQC hoặc BM đã xác minh. Không dùng campaign/user ID làm account ID trong allowlist. `/api/v1/meta-review/health` trả `allowlist_enabled`, `allowlist_count`; xem `docs/META_WRITE_GUARD.md`.

## Đối tượng và chiến dịch

Meta không hỗ trợ tạo Saved Audience qua POST. Route POST `saved-audiences` trả 405 có hướng dẫn; UI lưu mẫu targeting CRM riêng và đọc đối tượng Meta có sẵn. Khi chọn đối tượng, targeting được áp dụng vào các nhóm quảng cáo; nút “Dùng đối tượng chỉnh tay” bỏ override.

Trình tạo lưu đầy đủ cấu hình vào JSON CRM; bước gửi hiện hỗ trợ AUCTION, ngân sách chiến dịch ngày và LOWEST_COST_WITHOUT_CAP. Các cấu hình chưa hỗ trợ bị chặn rõ, không bị âm thầm chuyển đổi. Nội dung creative/quảng cáo lưu trong nháp; bước gửi mới tạo campaign và nhóm quảng cáo. Các bước gửi đều PAUSED.

Trước khi gọi Meta, bản nháp được claim nguyên tử theo trạng thái DRAFT. ID campaign và từng adset được lưu ngay sau khi Meta xác nhận. Khi lỗi mạng/kết quả không rõ, giữ PUBLISHING và ID đã biết để đối chiếu; không tự retry tạo trùng. Không xóa nháp hoặc lịch sử.

Billing Hub là liên kết HTTPS mở tab mới, chỉ nhận ID TKQC dạng số; ứng dụng không thu thập thông tin thanh toán Meta.

## Nguồn hợp đồng API

- SDK chính thức v26: https://github.com/facebook/facebook-python-business-sdk/blob/26.0.0/facebook_business/adobjects/adaccount.py
- Saved Audiences, mục Creating ghi rõ không hỗ trợ: https://developers.facebook.com/docs/marketing-api/reference/ad-account/saved_audiences/

Extension 2.3.4 giữ launcher `https://app.vextech.vn/adscheck?ext=1`. Các luồng mới chạy ở backend và workspace; ZIP được dựng bằng `node build_dist.mjs`.
