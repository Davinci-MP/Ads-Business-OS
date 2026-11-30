# Đặc tả Kỹ thuật cho Codex: Kiến trúc Dual-Engine (Official Meta API + Extension Bridge kiểu ToolFB)

Tài liệu này hướng dẫn **Codex** xây dựng toàn bộ hệ thống module chức năng chạy **song song 2 động cơ (Dual-Engine)** cho [Davinci-MP/Ads-Business-OS](https://github.com/Davinci-MP/Ads-Business-OS) và gói Extension khách hàng:

1. **Engine 1 — `GRAPH_API` (Official Meta Marketing API v26.0):** Chạy ổn định trên cả Backend FastAPI (`apps/api`) lẫn Extension, phục vụ đọc/ghi tài sản chính thức, đồng bộ 09:00, ghi Google Sheets và báo cáo Telegram.

2. **Engine 2 — `EXTENSION_BRIDGE` (Kiểu ToolFB):** Chạy trực tiếp qua phiên trình duyệt Chrome cho các thao tác Billing/Business Settings không có trên Graph API công khai, đồng thời làm **kênh dự phòng (Fallback)** khi server quá tải.

## 1. Kiến trúc điều phối chung (`BatchRunner` + `ModuleRegistry`)

Tạo thư mục `apps/web/lib/workspace-engine/` gồm 4 tệp độc lập:

* `types.ts`: Định nghĩa `ExecutionEngine = "GRAPH_API" | "EXTENSION_BRIDGE" | "HYBRID"`, `ExecutionMode = "AUTO" | "API_ONLY" | "BRIDGE_ONLY"`, `ModuleDef`, `RunContext`, `RowResult`.

* `metaGraphExecutor.ts`: Gọi Official Meta Graph API v26.0 (qua `apps/api` khi chạy ở chế độ Staff CRM, hoặc gọi trực tiếp qua token người dùng ở chế độ Extension).

* `extensionBridgeExecutor.ts`: Giao tiếp với Chrome Extension qua `window.FbpAdsBridge.send({ action, ... })` (kênh `FBP_ADS_REQUEST_*` / `FBP_ADS_RESPONSE_*`).

* `batchRunner.ts`: Điều phối chạy song song theo **`Luồng` (`concurrency`)** và **`Delay` (`delaySec`)**, cập nhật trạng thái từng dòng (`READY` → `RUNNING` → `DONE` / `ERROR`), ghi log chi tiết và hỗ trợ **Dừng giữa chừng (`AbortController`)**.

### Quy tắc định tuyến Dual-Engine (`resolveEngine`)

* Nếu module có `engine === "GRAPH_API"` và chế độ hiện tại là `AUTO` hoặc `API_ONLY` → chạy qua `metaGraphExecutor`.

* Nếu module có `engine === "HYBRID"`:

  * Ưu tiên chạy `metaGraphExecutor` (Official API).

  * Nếu gặp lỗi kết nối server (`5xx`, timeout > 4 giây) hoặc người dùng chọn `BRIDGE_ONLY` → tự động chuyển sang `extensionBridgeExecutor`.

* Nếu module có `engine === "EXTENSION_BRIDGE"` → kiểm tra `window.FbpAdsBridge` đã sẵn sàng chưa; nếu chưa cài Extension thì hiển thị thông báo hướng dẫn cài thay vì báo lỗi chung chung.

* **Tách quyền `audience`:** Mọi module nội bộ agency (ghi Sheet đối soát tổng, khóa TK theo công nợ hệ thống, đọc System User Token) gắn `audience: "staff"`, tuyệt đối không render ở bản `audience: "customer"`.

## 2. Đặc tả Nhóm A — Official Meta Graph API v26.0 (`metaGraphExecutor.ts`)

**Quy tắc tiền tệ bắt buộc (tránh lệch 100x với tiền VND):**

* Tiền không có số lẻ (`VND`, `JPY`, `KRW`, `CLP`, `IDR`, `TWD`, `HUF`, `ISK`, `PYG`, `UGX`) → hệ số chia = `1`.

* Tiền có 2 số lẻ (`USD`, `EUR`, `GBP`, `SGD`, `AUD`, ...) → hệ số chia = `100`.

* Dùng `Decimal` (`ROUND_HALF_UP`) ở Backend FastAPI ([apps/api/app/connectors/meta.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/connectors/meta.py)).

* Retry với exponential backoff khi gặp mã lỗi rate-limit Meta (`#17`, `#80004`, `#613`).

### Bảng ánh xạ Endpoint Graph API v26.0

| Tab | Module ID | Tên chức năng | Method & Endpoint Graph API v26.0 | Tham số chính | 
| ----- | ----- | ----- | ----- | ----- | 
| **ADS** | `ad_sync` | Đọc danh sách TKQC | `GET /me/adaccounts` hoặc `GET /{bm_id}/owned_ad_accounts` | `fields=id,account_id,name,account_status,disable_reason,currency,amount_spent,balance,spend_cap,timezone_name,business{id,name}` | 
| **ADS** | `ad_yesterday` | Kéo chi tiêu hôm qua | `GET /act_{id}/insights` | `date_preset=yesterday&level=account&fields=spend,account_currency` | 
| **ADS** | `ad_add_user` | Thêm người / Share TKQC | `POST /act_{id}/assigned_users` | `user={uid}`, `tasks=["ADVERTISE","ANALYZE"]` (hoặc `["MANAGE","ADVERTISE","ANALYZE"]`) | 
| **ADS** | `ad_grant` | Cấp quyền vào TKQC (Graph) | `POST /act_{id}/assigned_users` | `user={userBm}`, `business={bmId}`, `tasks=[...]` | 
| **ADS** | `ad_del_admin` | Xóa admin / người dùng | `DELETE /act_{id}/assigned_users` | `user={uid}` | 
| **ADS** | `ad_del_partner` | Xóa đối tác khỏi TKQC | `DELETE /act_{id}/agencies` | `business={partnerBmId}` | 
| **ADS** | `ad_set_cap` | Đặt / Reset Spend Cap | `POST /act_{id}` | `spend_cap={amount}` hoặc `spend_cap_action=RESET` | 
| **ADS** | `ad_rename` | Đổi tên TKQC | `POST /act_{id}` | `name={newName}` | 
| **ADS** | `ad_del_camp` | Xóa Camp, Nháp | `GET /act_{id}/campaigns` → `DELETE /{camp_id}` | Lọc theo `delAllCamp` / `delAllDraft` (`effective_status`) | 
| **ADS** | `ad_share_pixel` | Share Pixel vào TKQC | `POST /{pixel_id}/shared_accounts` | `account_id={id}`, `business={bmId}` | 
| **ADS** | `ad_check_die` | Kiểm tra trạng thái & lý do Die | `GET /act_{id}` | `fields=account_status,disable_reason` (`status === 2`) | 
| **BM** | `bm_sync` | Đọc danh sách BM | `GET /me/businesses` | `fields=id,name,verification_status,created_time` | 
| **BM** | `bm_create_act` | Tạo TKQC trong BM | `POST /{bm_id}/adaccount` | `name`, `currency`, `timezone_id`, `end_advertiser`, `media_agency`, `partner` | 
| **BM** | `bm_assign` | Thêm tài sản cho user | `POST /{asset_id}/assigned_users` | `user={userId}`, `tasks=[...]`, `business={bmId}` | 
| **BM** | `bm_asset_grp` | Nhóm tài sản BM | `GET/POST /{bm_id}/business_asset_groups` | `name` + gán `adaccounts`/`pages` | 
| **BM** | `bm_del_admin` | Xóa QTV BM | `DELETE /{bm_user_id}` | Bảo vệ: bắt buộc kiểm tra danh sách `keepUid` trước khi xóa | 
| **BM** | `bm_cancel_inv` | Hủy lời mời pending | `DELETE /{pending_user_id}` | Đọc trước từ `GET /{bm_id}/pending_users` | 
| **BM** | `bm_revoke_su` | Quản lý / Thu hồi System User | `GET /{bm_id}/system_users` | Kiểm tra & thu hồi quyền tài sản gắn với System User | 
| **PAGE** | `pg_sync` | Đọc danh sách Page | `GET /me/accounts` | `fields=id,name,category,is_published,access_token` | 
| **PAGE** | `pg_add_bm` | Add Page vào BM | `POST /{bm_id}/owned_pages` hoặc `/client_pages` | `page_id={pageId}`, `permitted_tasks=[...]` | 
| **PAGE** | `pg_unpub` | Hủy đăng / Kích hoạt Page | `POST /{page_id}` | `is_published=false` / `true` | 
| **PAGE** | `pg_del_post` | Xóa bài viết Page | `GET /{page_id}/posts` → `DELETE /{post_id}` | Dùng Page Access Token tương ứng | 

## 3. Đặc tả Nhóm B — Extension Bridge kiểu ToolFB (`extensionBridgeExecutor.ts`)

Các chức năng không có trên Official Graph API chạy qua `window.FbpAdsBridge.send({ action, payload })` tới `background.js` của Extension:

| Action gửi xuống Extension | Chức năng phục vụ | Ghi chú kỹ thuật & Bảo mật | 
| ----- | ----- | ----- | 
| `cookies.getFb` | Đọc phiên Facebook hiện tại (`c_user`, cookies) | Chỉ chạy cục bộ trên trình duyệt người dùng, không gửi cookie ra server bên thứ 3. | 
| `totp.generate` | Sinh mã 2FA 6 số | Dùng Web Crypto API (`js/totp.js`, RFC 6238) hoàn toàn cục bộ, **không gọi `2fa.live`**. | 
| `bridge.fetchWithCookies` | Tải hóa đơn PDF, Check Die Selfie, Billing Hub, Kích hoạt trả trước, Add/Xóa thẻ, Nhét dòng 1/2 BM, Nhận link BM | Thực thi trong ngữ cảnh trình duyệt có sẵn phiên Facebook; hỗ trợ hàng đợi `Luồng` & `Delay` để tránh chạm ngưỡng giới hạn. | 
| `bridge.graphql` | Đọc/gỡ QTV BM nâng cao, Check BM Die Selfie, Cấp quyền `Metasuite` | Tách `doc_id` ra cấu hình động `/api/v1/ext/config` (cập nhật được trên server mà không cần cài lại Extension). | 
| `bmGuard.snapshot` | Giám sát thay đổi QTV BM chạy nền | So sánh diff danh sách QTV; ở bản Staff gửi cảnh báo về Telegram Admin qua `POST /api/v1/ext/bm-security-alert`. | 
| `fbOpt.update` | Tối ưu Facebook (`fb-opt-main.js`) | Bật/tắt giữ vị trí bảng tin (chống reload), ẩn bài gợi ý. | 

## 4. Prompt mẫu copy-paste trực tiếp vào Codex (Xây Dual-Engine hoàn chỉnh)

```
Hãy triển khai hệ thống Dual-Engine (chạy song song Official Meta Graph API v26.0 và Extension Bridge kiểu ToolFB) cho Ads-Business-OS theo kiến trúc sau:

1. Backend (apps/api/):
   - Trong apps/api/app/connectors/meta.py: sửa lỗi chia 100.0 bằng float sang Decimal (ROUND_HALF_UP) kết hợp bảng ZERO_DECIMAL_CURRENCIES (VND, JPY, KRW, IDR, TWD, CLP chia 1; USD, EUR... chia 100). Thêm hàm lấy insights chi tiêu hôm qua (date_preset=yesterday) có retry khi gặp lỗi rate-limit #17 / #80004.
   - Tạo router apps/api/app/api/v1/ext_bridge.py cung cấp:
     * GET /api/v1/ext/license-status?key=... (xác thực theo Customer.is_active).
     * GET /api/v1/ext/config (trả về graphVer="v26.0", feature flags từ app_settings).
     * POST /api/v1/ext/bm-security-alert (đẩy cảnh báo thay đổi QTV BM về Telegram Admin qua TelegramBotConnector).

2. Frontend Dual-Engine (apps/web/lib/workspace-engine/):
   - Tạo types.ts, metaGraphExecutor.ts, extensionBridgeExecutor.ts và batchRunner.ts.
   - Hỗ trợ chế độ ExecutionMode = "AUTO" | "API_ONLY" | "BRIDGE_ONLY" với quy tắc:
     * Module Nhóm A (đọc TKQC/BM/Page, kéo insights hôm qua, Thêm người/Cấp quyền Graph, Xóa admin/đối tác, Spend Cap, Đổi tên, Xóa Camp/Nháp, Share Pixel, Tạo TKQC trong BM) gọi Official Meta Graph API v26.0.
     * Module Nhóm B (Add/Xóa thẻ, Tải hóa đơn, Kích hoạt trả trước, Check Die Selfie, Nhét dòng 1/2 BM, Nhận link BM, Cấp quyền Metasuite, TOTP 2FA cục bộ) gọi qua window.FbpAdsBridge.
     * Khi ở chế độ AUTO và server API trả 5xx/timeout, tự động fallback sang Extension Bridge (nếu đã cài) để vận hành không bị gián đoạn.
   - BatchRunner chạy song song theo Luồng (concurrency) & Delay (seconds), hỗ trợ AbortController để nút "Dừng lại" ngắt tức thì, cập nhật cột Tiến trình và lưu log chi tiết từng dòng.

3. Nối vào giao diện apps/web/components/workspace/:
   - Nối toàn bộ công tắc trong ActionDrawer.tsx (mở cấu hình ngay tại chỗ, giữ nguyên scrollTop) vào BatchRunner.
   - Giữ ranh giới audience="staff" vs audience="customer" để bản khách hàng miễn phí không bao giờ thấy chức năng nội bộ agency.

4. Kiểm chứng:
   - Chạy pytest -q tests trong apps/api và npm.cmd run build trong apps/web đảm bảo pass 100%.

```