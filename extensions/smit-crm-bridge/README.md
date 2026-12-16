# SMIT → VEX CRM Bridge (Manifest V3)

Extension nhỏ đọc bảng TKQC trên `https://adscheckv6.smit.vn/app/adscheck-pro` và gửi về CRM qua `POST /api/v1/adscheck/smit-sync`.

**An toàn VIA:** chỉ khai báo quyền trên `adscheckv6.smit.vn`, `api.vextech.vn`, `localhost:8000` (+ quyền `storage`). Không có quyền/script nào trên `facebook.com`, không đọc cookie hay session VIA.

## Cài đặt
Cách nhanh: OWNER/ADMIN bấm **Tải SMIT Bridge (.zip)** trên trang `/adscheck` của CRM, giải nén rồi làm từ bước 1 bên dưới.

1. Mở `chrome://extensions`, bật **Developer mode**.
2. **Load unpacked** → chọn thư mục `extensions/smit-crm-bridge`.
3. Trên server CRM đặt biến môi trường (ví dụ trong `infra/server/.env`) rồi khởi động lại API:
   ```
   ADSOS_SMIT_BRIDGE_TOKEN=<chuỗi ngẫu nhiên dài, ví dụ: python -c "import secrets;print(secrets.token_urlsafe(32))">
   ```
4. Bấm biểu tượng extension → nhập **CRM API URL** (`https://api.vextech.vn` hoặc `http://localhost:8000`) và **Bridge Token** (đúng giá trị trên) → **Lưu**. Token lưu trong `chrome.storage.local` của trình duyệt này.

## Dùng (chạy ngầm, không có giao diện nổi trên SMIT)
Mở `adscheck-pro` trên SMIT như thường. Extension tự theo dõi bảng; khi trang reload/đổi bộ lọc/cuộn và DOM **yên tĩnh 3 giây** thì mới đọc bảng:
- Bảng trống (0 dòng hợp lệ, ví dụ đang F5) → bỏ qua, không gửi.
- Tính hash ổn định của danh sách TKQC (sắp theo `account_id`). Hash giống lần đồng bộ thành công trước (lưu trong `chrome.storage.local`, còn nguyên sau khi F5) → không gọi API. Gửi lỗi thì không nhớ hash nên lần sau tự thử lại.
- Icon trên thanh công cụ: `...` đang gửi; số TKQC nền xanh lá khi thành công; `!` nền đỏ khi lỗi (sai Token, 401/403, mất mạng); `OFF` nền xám khi tắt tự động.

Popup: công tắc **Tự động đồng bộ ngầm khi SMIT reload** (mặc định bật), cấu hình URL/Token, nút **Đồng bộ ngay** (gửi `FORCE_SYNC` tới tab SMIT đang mở, bỏ qua hash và công tắc) và trạng thái lần gần nhất (thời gian, tổng đọc / cập nhật / bỏ qua vì chưa có trong CRM, lỗi nếu có).

## Hành vi phía CRM
- Khớp theo `synced_ad_accounts.act_id` (không có tiền tố `act_`).
- Chỉ cập nhật trạng thái (LIVE/DIE/WARNING), số dư, tổng tiêu, hạn mức chi tiêu, ngưỡng, limit ngày, tiền tệ, lý do khóa. Không đổi khách hàng, VIA, phí, phân quyền.
- TK chưa có trong CRM **không được tạo** (bảng cần VIA nguồn); chúng được đếm vào `skipped` với lý do `NOT_IN_CRM`, nên `mới` luôn là 0 cho tới khi chủ dự án duyệt cách tạo.
- Bảng chỉ có các dòng đang được tải/hiển thị trên trang (bảng ảo hóa chỉ đọc được phần đang cuộn tới).

## Kiểm thử
```
node --test tests/*.test.mjs
```
SMIT V6 không dùng `<table>`: extension đọc lưới `<div>` trong `.ads-check-container` (không dựa vào class hash). Cột lấy từ `localStorage.adaccount_table_config` (`show !== false`, đúng thứ tự); dòng TKQC là `div` có số ô bằng số cột và ô `account` có dòng cuối là ID 12–18 số (bỏ dòng tiêu đề và dòng tổng "Tài khoản quảng cáo"/"MIX"). Không có config thì dùng dòng tiêu đề "TT"/"Trạng thái" + "Tài khoản". Vẫn hỗ trợ `<table>` chuẩn. Quy ước ô: `Đặt giới hạn` ở Spend cap → `0` (không giới hạn), `-` → bỏ qua (giữ giá trị cũ), `No limit` → `0`, `VND-TS` → `VND`, `Thêm ghi chú` bỏ qua.

Cột được map theo **tiêu đề thực tế** của bảng; `localStorage.adaccount_table_config` chỉ là gợi ý khi tiêu đề không nhận ra và số cột khớp. Logic debounce/hash/FORCE_SYNC có test riêng (`tests/autosync.test.mjs`). Chưa được kiểm trên giao diện SMIT thật.

## Dành cho dev: gói tải từ CRM
Image Docker của API chỉ có `apps/api` (không có `extensions/`), nên endpoint `GET /api/v1/adscheck/smit-bridge-extension/download` đọc bản chép tại `apps/api/app/static/smit-crm-bridge/`. **Mỗi khi sửa extension chạy:**
```
node extensions/smit-crm-bridge/build-bundle.mjs
```
`pytest tests/test_smit_bridge_download.py::test_docker_bundle_matches_source` sẽ báo lỗi nếu bản chép lệch mã nguồn.
