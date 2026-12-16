# SMIT → VEX CRM Bridge (Manifest V3)

Extension nhỏ đọc bảng TKQC trên `https://adscheckv6.smit.vn/app/adscheck-pro` và gửi về CRM qua `POST /api/v1/adscheck/smit-sync`.

**An toàn VIA:** chỉ khai báo quyền trên `adscheckv6.smit.vn`, `api.vextech.vn`, `localhost:8000` (+ quyền `storage`). Không có quyền/script nào trên `facebook.com`, không đọc cookie hay session VIA.

## Cài đặt
1. Mở `chrome://extensions`, bật **Developer mode**.
2. **Load unpacked** → chọn thư mục `extensions/smit-crm-bridge`.
3. Trên server CRM đặt biến môi trường (ví dụ trong `infra/server/.env`) rồi khởi động lại API:
   ```
   ADSOS_SMIT_BRIDGE_TOKEN=<chuỗi ngẫu nhiên dài, ví dụ: python -c "import secrets;print(secrets.token_urlsafe(32))">
   ```
4. Bấm biểu tượng extension → nhập **CRM API URL** (`https://api.vextech.vn` hoặc `http://localhost:8000`) và **Bridge Token** (đúng giá trị trên) → **Lưu**. Token lưu trong `chrome.storage.local` của trình duyệt này.

## Dùng
Mở trang `adscheck-pro` trên SMIT, lọc/tải bảng như thường. Thanh nổi góc dưới phải hiện số TKQC đang thấy (cập nhật khi cuộn/lọc) → bấm **Đồng bộ về VEX CRM**. Kết quả: `Đã đồng bộ: N cập nhật, M mới`.

## Hành vi phía CRM
- Khớp theo `synced_ad_accounts.act_id` (không có tiền tố `act_`).
- Chỉ cập nhật trạng thái (LIVE/DIE/WARNING), số dư, tổng tiêu, hạn mức chi tiêu, ngưỡng, limit ngày, tiền tệ, lý do khóa. Không đổi khách hàng, VIA, phí, phân quyền.
- TK chưa có trong CRM **không được tạo** (bảng cần VIA nguồn); chúng được đếm vào `skipped` với lý do `NOT_IN_CRM`, nên `mới` luôn là 0 cho tới khi chủ dự án duyệt cách tạo.
- Bảng chỉ có các dòng đang được tải/hiển thị trên trang (bảng ảo hóa chỉ đọc được phần đang cuộn tới).

## Kiểm thử
```
node --test tests/*.test.mjs
```
Cột được map theo **tiêu đề thực tế** của bảng; `localStorage.adaccount_table_config` chỉ là gợi ý khi tiêu đề không nhận ra và số cột khớp. Chưa được kiểm trên giao diện SMIT thật.
