# Kế hoạch & Đặc tả Kỹ thuật cho Codex: Tích hợp Giao diện Workspace 3 Vùng vào `/adscheck` và Extension Khách hàng

Tài liệu này được thiết kế để đưa trực tiếp cho **Codex** thực thi trên kho lưu trữ [Davinci-MP/Ads-Business-OS](https://github.com/Davinci-MP/Ads-Business-OS) (`D:\ads-business-os`). Mục tiêu trước mắt là **Phase 1: nâng cấp giao diện trang `/adscheck`** theo đúng bản thiết kế 3 vùng đã chốt, đồng thời tổ chức component sạch để tái sử dụng cho **bản Extension miễn phí dành cho khách hàng** ở các phase tiếp theo.

## 1. Kiến trúc tổng thể: 1 Bộ Component – 2 Chế độ (`staff` vs `customer`)

Thay vì viết 2 giao diện tách biệt, Codex cần tách phần giao diện mới thành thư mục component dùng chung `apps/web/components/workspace/` nhận prop `audience: "staff" | "customer"`:

* **Chế độ `staff` (chạy tại `/adscheck` trong ADS Business OS):** Hiển thị đầy đủ bộ 6 không gian (`HOME`, `CLONE`, `ADS`, `BM`, `PAGE`, `GROUP`), giữ nguyên kết nối tới các API nội bộ (`getAdsCheckData`, `getAdsCheckPixels`, `getVias`, `scanVia`, `PATCH /ads-check/accounts/{account_id}`, `POST /ads-check/share-bm-accounts`, `POST /ads-check/import-raw-vias-and-sync`), kèm nút `"← Về CRM"` trên Top Bar để quay về `/dashboard` hoặc `/balances`.

* **Chế độ `customer` (chạy cho Extension miễn phí phát qua Telegram Bot):** Tái sử dụng đúng bộ khung 3 vùng, bảng dữ liệu, ngăn kéo tiện ích phải và hộp thoại Cài đặt 6 tab, nhưng **ẩn hoàn toàn** các chức năng nội bộ agency (không hiện cột chọn `customer_id`, không hiện PingPong, không hiện công nợ toàn hệ thống, không hiện cấu hình System User Token).

## 2. Quy chuẩn Thiết kế & UX đã chốt (Design Spec)

* **Typography:** Sử dụng font **Be Vietnam Pro** (trọng số `400`, `500`, `600`, `700`, subset `vietnamese`) qua `next/font/google` trong [apps/web/app/layout.tsx](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/web/app/layout.tsx). Mọi cột số (`ID TKQC`, `ID BM`, `Số dư`, `Ngưỡng`, `Chi tiêu`) bắt buộc dùng `font-variant-numeric: tabular-nums`. Cỡ chữ menu sidebar và ngăn kéo phải là `13px` (`text-[13px]`, `font-medium`).

* **Bảng màu VEX Tech / FBP ADS:**

  * Top Bar gradient: `#0754C3` → `#0E7AD1` → `#1597EF`, chữ trắng, tab đang chọn dạng pill trắng chữ `#0754C3`.

  * Nền sáng: `#F8FAFC` (canvas), `#FFFFFF` (panel), viền `#E2E8F0`. Nền tối (`dark:`): `slate-950` / `slate-900` / `slate-800`.

  * Trạng thái: Hoạt động/Live (`emerald`), Tạm dừng/Hạn chế (`amber`), Die/Die 3 Dòng (`rose`).

* **Bố cục 3 vùng toàn màn hình (Full-bleed):**

  1. **Top Bar (`h-12`):** 6 tab chính (`HOME`, `CLONE`, `ADS`, `BM`, `PAGE`, `GROUP`), bên phải là Profile pill, chuông thông báo, nút Sáng/Tối và bánh răng Cài đặt.

  2. **Left Sidebar (`w-52`, thu gọn được xuống `w-16`):** Brand FBP ADS, nút `Tất cả ứng dụng` mở Mega-menu phân nhóm, danh sách mục con thay đổi theo tab hiện tại (bao gồm nhóm `NỘI DUNG` cho `PAGE` và `GROUP`), nhóm `TÀI KHOẢN`, nhóm `KHÁC` (có mục `Cài đặt`) và nút `Thu gọn menu`.

  3. **Center Table + Right Action Drawer (`w-64`, ẩn/hiện được):**

     * Thanh công cụ 1 dòng gọn: `Bắt đầu / Dừng lại`, lọc trạng thái, tìm kiếm, `Luồng`, `Delay`, nút Xuất CSV và nút nhanh theo tab.

     * Dải thông báo đồng bộ (`Cập nhật lúc ...` + nút `Tải lại`).

     * Bảng dữ liệu có checkbox chọn hàng loạt, copy ID 1-click, **cột `Ghi chú` nhấp đúp sửa trực tiếp**, cột `Tiến trình` (`READY` / `Đang chạy` / `HOÀN TẤT` + nút xem Log), và thanh tổng kết dính đáy (`TỔNG`, `CHỌN`, lọc `Mix/VND/USD`, `Ẩn tiền tệ`, đếm `Live / Die`).

     * **Quy tắc UX bắt buộc cho Ngăn kéo phải (`Tiện ích đã bật`):** Khi bật bất kỳ công tắc nào, khung cấu hình của tiện ích đó **bung ra ngay tại chỗ (in-place)**, tuyệt đối **không đẩy lên đầu danh sách** và phải **giữ nguyên vị trí `scrollTop`** của ngăn kéo.

* **Hộp thoại Cài đặt 6 tab:** `Cài đặt chung` (Giao diện Sáng/Tối, Ngôn ngữ, Tự động tải, Thu gọn dòng, Vạch kẻ dọc, Phân trang, Ẩn tiền tệ, Quy đổi tiền tệ), `Thông tin bảo mật` (hiện/ẩn Token & Cookie), `Popup thông tin`, `Đồng bộ` (Google Sheet), `Thông báo` (Email/Telegram/Zalo), `Tài khoản` (Thông tin, License + Copy/Reset key, đổi mật khẩu).

## 3. Lộ trình 4 Giai đoạn cho Codex

### Phase 1 (Ưu tiên ngay) — Tích hợp giao diện 3 vùng vào `/adscheck`

1. **Mở khóa Full-bleed cho `/adscheck` trong [apps/web/app/shell.tsx](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/web/app/shell.tsx):**

   * Hiện tại `shell.tsx` chỉ bỏ khung `<div className="admin-shell">` cho `/login` và `/portal/*`.

   * Cần tách nhánh render full-bleed `<>{children}</>` khi `pathname.startsWith("/adscheck")`, **nhưng bắt buộc giữ nguyên `useEffect` kiểm tra xác thực đăng nhập** để không làm hở bảo mật trang quản trị.

2. **Nạp font `Be Vietnam Pro` trong [apps/web/app/layout.tsx](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/web/app/layout.tsx):**

   * Cấu hình `Be_Vietnam_Pro` từ `next/font/google` làm font mặc định toàn app hoặc gắn class riêng cho workspace `/adscheck`.

3. **Tạo bộ component modular trong `apps/web/components/workspace/`:**

   * `WorkspaceShell.tsx`: Top Bar 6 tab + Collapsible Left Sidebar + Mega-menu + nút quay về CRM (khi `audience === "staff"`).

   * `AssetTable.tsx`: Bảng dữ liệu mật độ cao hỗ trợ `Thu gọn dòng`, `Vạch kẻ dọc`, `Ẩn tiền tệ`, sửa `Ghi chú` inline (double-click), copy ID 1-click, thanh tổng kết dính đáy và modal xem Log từng dòng.

   * `ActionDrawer.tsx`: Ngăn kéo phải với tìm kiếm, bật/tắt công tắc bung cấu hình **ngay tại chỗ** (không nhảy lên đầu, giữ nguyên `scrollTop`), cấu hình chi tiết cho từng module (`Add thẻ`, `Thêm người`, `Check die tự động hoá`, `Check TK Die Selfie`, `Xóa Camp/Nháp`, `Tải hóa đơn`, `Cấp quyền vào TKQC`, v.v.).

   * `SettingsModal.tsx`: Hộp thoại Cài đặt 6 tab áp dụng hiệu ứng thật lên `WorkspaceShell` và `AssetTable`.

   * `types.ts` & `moduleSchemas.ts`: Định nghĩa schema cấu hình cho tất cả tiện ích theo từng tab (`CLONE`, `ADS`, `BM`, `PAGE`, `GROUP`).

4. **Nâng cấp [apps/web/app/adscheck/page.tsx](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/web/app/adscheck/page.tsx) (550 dòng hiện tại):**

   * Thay thế giao diện bảng cũ bằng `WorkspaceShell` + `AssetTable` + `ActionDrawer` (`audience="staff"`).

   * **Giữ nguyên 100% kết nối API thật đang hoạt động** từ `apps/web/lib/api.ts`:

     * Tab `ADS` ↔ `getAdsCheckData` (`SyncedAdAccount`, `AdsCheckSummary`) + `getAdsCheckPixels` (`PixelItem`).

     * Tab `BM` ↔ `SyncedBM`.

     * Tab `PAGE` ↔ `SyncedPageItem`.

     * Tab `CLONE` ↔ `getVias` (`ViaProfile`) + `scanVia` (`ScanResult`) + `POST /ads-check/import-raw-vias-and-sync`.

     * Nút gán khách / phí dịch vụ ↔ `PATCH /ads-check/accounts/{account_id}` và `POST /ads-check/share-bm-accounts` trong [apps/api/app/api/v1/ads_check.py](https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/api/v1/ads_check.py).

   * Giữ nguyên `apps/web/app/ads-check/page.tsx` chuyển hướng về `/adscheck`.

### Phase 2 — Chuẩn hóa Official Meta API, Ghi chú Google Sheets & Báo cáo Telegram 09:00

* Sửa hệ số chia tiền tệ trong [apps/api/app/connectors/meta.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/connectors/meta.py): thay `100.0` bằng `Decimal` theo bảng tiền tệ (`VND`/`JPY`/`KRW` chia `1`, `USD`/`EUR` chia `100`).

* Bổ sung trường lưu `note` cho `SyncedAdAccount` để khi sửa cột `Ghi chú` inline trên `/adscheck`, dữ liệu lưu vào DB và được `sheet_writer.py` ghi thành **Cell Note** (`updateCells` của Google Sheets API v4) mà không ghi đè công thức trên Sheet có sẵn.

* Nối job `09:00` trong [apps/api/app/jobs/meta_sync_job.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/jobs/meta_sync_job.py) sang job `09:05` ghi Sheet và đẩy báo cáo từng khách qua Telegram Bot (`customer_scope`).

### Phase 3 — Đóng gói Bản Extension Khách hàng Miễn phí & Phát hành qua Telegram Bot

* Tạo route `/client-workspace` (hoặc build gói Chrome Extension MV3 trong `extensions/fbp-client-extension/`) dùng lại đúng `WorkspaceShell` + `AssetTable` + `ActionDrawer` với `audience="customer"` (ẩn 100% chức năng nội bộ).

* Xây router `apps/api/app/api/v1/ext_bridge.py` thay thế toàn bộ server ngoài: `/api/v1/ext/license-status` (khóa theo `Customer.is_active`, cache ân hạn 72h), `/api/v1/ext/branding`, `/api/v1/ext/config`, `/api/v1/ext/bm-security-alert` (đẩy về Telegram Admin).

* Thêm nút **"Tải Extension miễn phí"** vào [apps/api/app/services/telegram_bot.py](https://www.google.com/search?q=https://github.com/Davinci-MP/Ads-Business-OS/blob/main/apps/api/app/services/telegram_bot.py) xác thực qua `get_verified_customer` rồi gửi gói `.zip` đã minify/obfuscate (giấu cấu trúc giống XMETA, dùng TOTP 2FA cục bộ thay `2fa.live`).

### Phase 4 — Kiểm thử & Nghiệm thu

* Frontend: chạy `npm.cmd run build` trong `apps/web` đảm bảo không lỗi TypeScript/Next.js.

* Backend: chạy `pytest -q tests` trong `apps/api`.

* Kiểm tra tay: mở `/adscheck` xác nhận render full-bleed có kiểm tra đăng nhập, test lọc `ADS/BM/PAGE/CLONE`, test bật công tắc mở cấu hình tại chỗ không nhảy lên đầu, test Cài đặt 6 tab (`Thu gọn dòng`, `Vạch kẻ dọc`, `Ẩn tiền tệ`, `Dark mode`) và test quét `scanVia`.

## 4. Prompt mẫu copy-paste trực tiếp vào Codex cho Phase 1

```
Hãy tích hợp giao diện Workspace 3 vùng mới (phong cách FBP ADS / VEX Tech) vào trang /adscheck của dự án Ads-Business-OS theo đúng yêu cầu kỹ thuật sau:

1. Mở full-bleed cho /adscheck trong apps/web/app/shell.tsx:
   - Khi pathname.startsWith("/adscheck"), render trực tiếp <>{children}</> không bọc trong <div className="admin-shell"> và không hiện sidebar cũ.
   - BẮT BUỘC giữ nguyên useEffect kiểm tra xác thực đăng nhập cho /adscheck (không bỏ qua auth như /login và /portal/).

2. Typography & Theme:
   - Nạp font Be Vietnam Pro (400, 500, 600, 700, subset vietnamese) và áp dụng tabular-nums cho các cột số liệu/ID.
   - Top Bar dùng gradient #0754C3 -> #0E7AD1 -> #1597EF với 6 tab chính: HOME, CLONE, ADS, BM, PAGE, GROUP, kèm nút "← Về CRM" (chuyển về /dashboard), nút Dark/Light mode và nút Cài đặt.

3. Tách component dùng chung trong apps/web/components/workspace/ nhận prop audience: "staff" | "customer":
   - WorkspaceShell.tsx: Top Bar + Collapsible Left Sidebar (có nút "Tất cả ứng dụng" mở Mega-menu, mục con theo tab bao gồm nhóm NỘI DUNG cho PAGE/GROUP, và mục Cài đặt).
   - AssetTable.tsx: Bảng mật độ cao có checkbox chọn hàng loạt, copy ID 1-click, sửa cột Ghi chú inline bằng double-click, cột Tiến trình + modal xem Log, thanh tổng kết dính đáy (TỔNG, CHỌN, lọc Mix/VND/USD, Ẩn tiền tệ, đếm Live/Die). Hỗ trợ bật/tắt Thu gọn dòng và Vạch kẻ dọc từ Cài đặt.
   - ActionDrawer.tsx: Ngăn kéo tiện ích phải có ô tìm kiếm và công tắc bật/tắt từng module. QUY TẮC BẮT BUỘC: khi bật công tắc, form cấu hình chi tiết của module đó mở NGAY TẠI CHỖ (in-place), KHÔNG nhảy lên đầu danh sách và giữ nguyên vị trí cuộn scrollTop.
   - SettingsModal.tsx: Hộp thoại Cài đặt 6 tab (Cài đặt chung, Thông tin bảo mật, Popup thông tin, Đồng bộ, Thông báo, Tài khoản) tác động thật lên giao diện bảng.

4. Kết nối dữ liệu thật trong apps/web/app/adscheck/page.tsx (audience="staff"):
   - Giữ nguyên 100% các hàm API đang gọi từ apps/web/lib/api.ts: getAdsCheckData, getAdsCheckPixels, getVias, scanVia và các endpoint trong apps/api/app/api/v1/ads_check.py (PATCH /ads-check/accounts/{account_id}, POST /ads-check/share-bm-accounts, POST /ads-check/import-raw-vias-and-sync).
   - Không làm vỡ route redirect apps/web/app/ads-check/page.tsx.

5. Kiểm chứng trước khi hoàn tất:
   - Chạy npm.cmd run build trong apps/web và sửa sạch mọi lỗi TypeScript/lint.

```