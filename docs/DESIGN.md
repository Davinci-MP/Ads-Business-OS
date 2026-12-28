# DESIGN.md — Chuẩn giao diện Ads Business OS (ĐỀ XUẤT — chờ VXNQR duyệt)

Phạm vi: **chỉ giao diện** `apps/web`. Không đổi API, nghiệp vụ, backend, migration, công thức tài chính.
Bối cảnh/số liệu: [`UI_AUDIT.md`](UI_AUDIT.md). Khi được duyệt, file này thay `apps/web/DESIGN.md` (bản cũ Emerald/Indigo, sẽ để lại một dòng trỏ về đây).

**Hướng thiết kế:** desktop SaaS CRM mật độ dữ liệu cao · nền sáng sạch · đồng bộ logo VEX TECH (xanh điện + bạc) · **đúng 1 màu nhấn** · không gradient, không tím, không glow · màu ngữ nghĩa chỉ dành cho trạng thái.

---

## 1. Nguyên tắc

1. **Một màu nhấn**: xanh VEX (`--accent`). Dùng cho nút chính, liên kết, mục đang chọn, focus. Không dùng màu nhấn để trang trí.
2. **Màu = ý nghĩa**: xanh lá / cam / đỏ / xanh thông tin / xám chỉ xuất hiện ở trạng thái, cảnh báo, số âm — luôn kèm chữ (không truyền đạt chỉ bằng màu).
3. **Dữ liệu là trung tâm**: ít viền màu, ít bóng, khoảng cách chặt nhưng đọc được (chữ dữ liệu ≥ 12px).
4. **Token trước, class sau**: mọi màu/khoảng cách/bo góc lấy từ biến CSS (`--*`). Cấm hex cứng và `style={{}}` cho màu trong trang.
5. **Class Tailwind phải thắng**: CSS chung nằm trong `@layer` thấp hơn `utilities` (xem §10) để `px-2`, `rounded-md`… luôn có hiệu lực.
6. **Tiếng Việt có dấu, không mã kỹ thuật thô**: mã gốc (`SOURCE_ROWS_CLASSIFIED`…) nằm trong `title`.

## 2. Màu (tokens — theme sáng)

| Nhóm | Token | Giá trị | Dùng cho / ghi chú |
|---|---|---|---|
| Nền | `--bg` | `#F6F8FB` | nền trang |
| | `--surface` | `#FFFFFF` | thẻ, bảng, modal, sidebar |
| | `--surface-2` | `#F8FAFC` | tiêu đề bảng, vùng phụ, hover hàng |
| | `--surface-3` | `#F1F5F9` | nền chip/segmented, ô vô hiệu |
| Viền | `--border` | `#E2E8F0` | viền thẻ/bảng/ô nhập |
| | `--border-strong` | `#CBD5E1` | viền ô nhập khi hover, đường chia mạnh |
| Chữ | `--text` | `#0F172A` | nội dung chính |
| | `--text-2` | `#475569` | nhãn, phụ đề (7,1:1 trên trắng) |
| | `--text-muted` | `#5B6678` | chú thích, placeholder (5,8:1) |
| | `--text-on-accent` | `#FFFFFF` | chữ trên nút chính |
| Nhấn | `--accent` | `#0B6BCB` | nút chính, link, mục chọn (5,28:1 trên trắng — đạt AA) |
| | `--accent-hover` | `#0959AB` | hover/active nút chính |
| | `--accent-soft` | `#EAF3FD` | nền mục đang chọn, chip lọc đang bật |
| | `--accent-bright` | `#0185ED` | **chỉ** logo, viền focus, trang trí lớn (3,76:1 — không dùng cho chữ nhỏ) |
| Thành công | `--success` / `--success-soft` | `#15803D` / `#ECFDF3` | LIVE, Đã phân loại, Hoạt động |
| Cảnh báo | `--warning` / `--warning-soft` | `#B45309` / `#FFF7E6` | Cần kiểm tra, Một phần, Chờ |
| Nguy hiểm | `--danger` / `--danger-soft` | `#B91C1C` / `#FEF2F2` | DIE, Lỗi, số âm |
| Thông tin | `--info` / `--info-soft` | `#0B6BCB` / `#EAF3FD` | thông báo trung tính, đang chạy |
| Trung tính | `--neutral` / `--neutral-soft` | `#475569` / `#F1F5F9` | Tạm dừng, Chưa gắn, Không áp dụng |
| Focus | `--ring` | `#0185ED` @ 100%, 2px, offset 2px | `:focus-visible` mọi phần tử tương tác |

Tương phản đã tính (WCAG, chữ thường ≥ 4,5:1): `--text-2` 7,12 · `--text-muted` 5,81 · `--success` 5,02 · `--warning` 5,02 · `--danger` 6,47 · `--accent` 5,28 (đều trên `#FFFFFF`). Chữ trạng thái đặt trên `*-soft` tương ứng; sẽ đo lại bằng Playwright khi triển khai.

Cấm: gradient (`linear/radial-gradient`, `bg-gradient-*`), `violet|purple|fuchsia|indigo-*`, glow/shadow màu, banner màu cho tiêu đề trang, `rounded-full` cho nút (chỉ cho avatar và chip lọc).

## 3. Chữ & số liệu

- Font: **Be Vietnam Pro** (đã nạp) cho giao diện; **Geist Mono** cho ID dài (TKQC, UID, sheetId, mã).
- Thang cỡ (px / dòng): `caption 12/16` (chú thích, badge) · `body 13/20` (bảng, form — mặc định dữ liệu) · `body-lg 14/22` (đoạn văn) · `title-sm 14/20 600` (tiêu đề thẻ) · `title 16/24 600` (tiêu đề khu vực) · `page 20/28 600` (tiêu đề trang). **Tối thiểu 12px** cho mọi chữ dữ liệu; bỏ `text-[9|10|11px]` (hiện 339 chỗ) — riêng nhãn trong badge được 12px/600.
- Tiêu đề cột: 12px/600, **không IN HOA**, màu `--text-2`, không letter-spacing.
- **Số & tiền**: `font-variant-numeric: tabular-nums`; **căn phải** ở cột tiền/số lượng và ở tiêu đề cột đó; đơn vị đứng sau (`1.250.000 ₫`, `$12.50`); số âm màu `--danger` kèm dấu `-`; giá trị rỗng là `—` (không phải `0`). Mỗi tiền tệ giữ riêng; không cộng chéo (giữ nguyên quy tắc tài chính).
- Ngày: `dd/MM/yyyy` (giờ VN khi có giờ: `dd/MM HH:mm`).
- Chữ dài trong bảng: cắt bằng `truncate` + `title`; ID dùng font mono + nút sao chép.

## 4. Khoảng cách, bo góc, đổ bóng

- Lưới 4px. Khoảng cách chuẩn: `4 · 8 · 12 · 16 · 24`. Padding thẻ 16 (dày 20 chỉ cho KPI); khoảng cách giữa các khối 16; giữa trang và mép 24 (desktop).
- Bo góc: `--r-control: 6px` (nút, ô nhập, badge) · `--r-card: 8px` (thẻ, bảng, menu) · `--r-modal: 12px` · `999px` chỉ avatar/chip lọc.
- Bóng (chỉ 3 mức, màu xám xanh, không màu thương hiệu):
  `--shadow-card: 0 1px 2px rgba(15,23,42,.06)` (thẻ; có thể bỏ, dùng viền) ·
  `--shadow-pop: 0 4px 12px rgba(15,23,42,.12)` (menu, popover) ·
  `--shadow-modal: 0 12px 32px rgba(15,23,42,.18)`.
- Không `transform: translateY` khi hover thẻ. Chuyển động ≤ 150ms, tôn trọng `prefers-reduced-motion`.

## 5. Trạng thái tương tác

| Trạng thái | Quy tắc |
|---|---|
| Hover | nền chuyển `--surface-2` (nút phụ/hàng bảng) hoặc `--accent-hover` (nút chính); viền ô nhập → `--border-strong` |
| Focus | `:focus-visible` luôn thấy: outline 2px `--ring`, offset 2px (ô nhập: viền `--accent` + vòng 3px `--accent-soft`). Không `outline:0` |
| Active/chọn | nền `--accent-soft`, chữ `--accent`, font 600 (tab, mục sidebar, chip, hàng đã chọn) |
| Disabled | opacity .5, `cursor:not-allowed`, **không** đổi khi hover; nút kèm `title` nêu lý do khi có thể |
| Loading | nút giữ kích thước, đổi nhãn "Đang…" + vô hiệu; bảng dùng khung xương hoặc dòng "Đang tải…" |
| Lỗi | viền `--danger` + thông báo `--danger` ngay dưới ô; lỗi toàn khối dùng `Notice` |

## 6. Nút

Cao: `sm 28 · md 32 (mặc định) · lg 40 (chỉ trang đăng nhập)`; chữ 13px/600; bo 6px; icon 16px.

| Loại | Kiểu | Dùng |
|---|---|---|
| Chính | nền `--accent`, chữ trắng | **tối đa 1 nút/khu vực** (header trang hoặc modal) |
| Phụ (mặc định) | nền trắng, viền `--border`, chữ `--text` | hầu hết hành động |
| Ghost | không viền/nền, chữ `--text-2`, hover `--surface-2` | thao tác trong hàng bảng, đóng |
| Nguy hiểm | viền `--danger`, chữ `--danger`; xác nhận cuối mới là nền đỏ | Xoá, huỷ |
| Link | chữ `--accent`, gạch chân khi hover | điều hướng nội dòng |

Không gradient, không bóng màu. Nút chỉ icon phải có `aria-label`.

## 7. Cấu trúc trang

### 7.1 Header trang (`PageHeader`)
```
[Tiêu đề trang 20/600]                         [Nút phụ] [Nút phụ] [ Nút CHÍNH ] [Tác vụ nâng cao ▾]
[Mô tả 13px, --text-muted, tối đa 1–2 dòng]
```
- Nền trong suốt (không banner), viền dưới `--border` tuỳ trang. Không icon màu.
- **Tối đa 1 nút chính**; tối đa 2 nút phụ hiển thị; mọi hành động còn lại (xuất, backup, kẻ & ghi, cài đặt…) vào menu **`Tác vụ nâng cao ▾`** (đóng khi click ngoài/Esc; mục nguy hiểm đặt cuối, tách bằng đường kẻ). Mẫu đã có ở `/sheets` (D-121).
- Hành động theo quyền: **ẩn** khi không có quyền (backend vẫn kiểm tra); mục Admin-only chỉ là ngoại lệ có ghi chú (vd. `Phân quyền nhân viên`, tab `Nhật ký` ở `/materials`).

### 7.2 Thanh lọc (`FilterBar`)
- Một hàng, nền `--surface`, viền `--border`, bo 8px, padding 8–12px; thứ tự: ô tìm kiếm (rộng nhất) → bộ lọc chọn (select) → **chip lọc nhanh có số đếm** → bên phải: tuỳ chọn hiển thị/cột.
- Chip: cao 28px, bo 999px, tắt = viền `--border` chữ `--text-2`; bật = `--accent-soft` + chữ `--accent`. Có nút `Xoá lọc` khi có bộ lọc đang bật.
- Nhãn ô lọc đặt phía trên (12px `--text-2`) hoặc placeholder; không nhãn IN HOA.

### 7.3 Bảng dữ liệu (`DataTable`)
- Khung: nền `--surface`, viền 1px `--border`, bo 8px, cuộn ngang **bên trong** khung (không tràn trang).
- Tiêu đề: nền `--surface-2`, 12/600 `--text-2`, cao 36px, dính đầu (sticky) khi bảng cao.
- Hàng: cao **36px (dày) / 44px (thoáng)**, padding ô `8px 12px`, viền dưới `--border`, hover `--surface-2`, hàng chọn `--accent-soft`. Không zebra.
- Cột tiền/số: căn phải + `tabular-nums` (cả tiêu đề). Cột trạng thái: Badge. Cột hành động: ghost button, căn phải, cuối cùng.
- Dòng **TỔNG** (nếu có): nền `--surface-2`, chữ 600, đặt đầu hoặc cuối nhất quán trong từng bảng; cộng bằng chuỗi thập phân/BigInt (không float).
- Rỗng: biểu tượng xám + "Chưa có dữ liệu" + 1 hành động gợi ý; lỗi: `Notice` đỏ + nút "Thử lại". Không hiển thị `0` thay cho "không đọc được".
- Phân trang dưới bảng: `Trước · 1/8 · Sau` + chọn cỡ trang (20/50/100).

### 7.4 Thẻ & KPI
- Thẻ: nền trắng, viền `--border`, bo 8px, padding 16, không bóng (hoặc `--shadow-card`).
- KPI: nhãn 12px `--text-2` → số 24/600 `tabular-nums` → chú thích 12px `--text-muted`. Cảnh báo: **vạch trái 3px** màu ngữ nghĩa (không đổ nền cả thẻ). Thẻ KPI bấm được dùng thẻ `div role="button" tabIndex=0` (tránh style `button` toàn cục).

### 7.5 Modal / Drawer
- Một component `Modal` (dialog native, khoá cuộn nền, trả focus, Esc đóng). Rộng `sm 420 · md 560 · lg 720 · xl 1240` (`xl` chỉ cho bảng đối chiếu nhiều cột, tối đa 95vw); bo 12px; `--shadow-modal`; lớp phủ `rgba(15,23,42,.45)`.
- Cấu trúc: tiêu đề 16/600 + nút Đóng · thân cuộn · chân: nút phụ trái-phải, **nút chính cuối cùng bên phải**. Không dựng `fixed inset-0` thủ công (hiện 25 chỗ).
- z-index: một thang duy nhất — dropdown 30 · sticky 20 · drawer 40 · modal 50 · toast 60.

### 7.6 Ô nhập / Select / Form (`Field`)
- Cao 32px (`md`) / 28 (`sm`), padding ngang 10px, bo 6px, viền `--border`, nền trắng, chữ 13px; placeholder `--text-muted`.
- Nhãn phía trên 12px/500 `--text-2`; gợi ý dưới 12px `--text-muted`; lỗi dưới 12px `--danger`. Trường bắt buộc ghi `*` hoặc "(bắt buộc)".
- Checkbox/radio 16px, `accent-color: var(--accent)`. Công tắc: `role="switch"`, bật = `--accent`.
- Ô mật khẩu/bí mật: luôn ẩn mặc định; không bao giờ hiện lại giá trị bí mật đã lưu.

### 7.7 Badge trạng thái tiếng Việt (`Badge`)
Dạng: chữ 12/600, padding `2px 8px`, bo 6px, chấm tròn 6px trước chữ, nền `*-soft`, chữ màu ngữ nghĩa. Mã gốc đặt trong `title`.

| Sắc thái | Nhãn chuẩn | Mã gốc ví dụ |
|---|---|---|
| Thành công (xanh lá) | Hoạt động · Đã xác nhận · Đã phân loại · Đã gắn · Thành công · Đã thanh toán · Sống | `ACTIVE`, `CONFIRMED`, `SOURCE_ROWS_CLASSIFIED`, `SUCCESS`, `PAID`, `LIVE` |
| Cảnh báo (cam) | Cần kiểm tra · Một phần · Chờ xử lý · Chưa thanh toán · Đã thay thế | `NEEDS_REVIEW`, `PARTIAL`, `PENDING`, `UNPAID`, `REPLACED` |
| Nguy hiểm (đỏ) | Lỗi · Bị hạn chế · Ngừng dùng · Chết · Số dư âm · Lỗi nguồn | `ERROR/FAILED`, `RESTRICTED`, `DEAD`, `DIE`, `SOURCE_ERROR` |
| Thông tin (xanh) | Đang chạy · Mới · Đang đồng bộ | `RUNNING`, `NEW`, `SYNCING` |
| Trung tính (xám) | Tạm dừng · Chưa gắn khách · Chưa có dữ liệu · Đã kết thúc | `PAUSED`, `UNASSIGNED`, `NO_DATA`, `ENDED` |

Bảng ánh xạ duy nhất đặt ở `lib/status-labels.mjs` (gộp `ui.tsx` `TAG_STYLES`, `sheets-ui` `statusBadge`, `materials` `badgeTone`); mã lạ → hiển thị nguyên văn, sắc thái cảnh báo, và ghi nhận để bổ sung vào bảng.

### 7.8 Điều hướng & khung
- Sidebar trắng, rộng 240 (thu gọn 64), viền phải `--border`; nhóm có nhãn 12px `--text-muted`; mục thường chữ `--text-2`; hover `--surface-2`; **mục đang chọn: nền `--accent-soft`, chữ `--accent`, vạch trái 3px `--accent`** (không gradient). Logo VEX TECH giữ nguyên.
- Header trên 56px, nền trắng, viền dưới `--border`: breadcrumb · tìm kiếm toàn cục · thông báo · tài khoản.
- Tab trang con (vd. `/materials`): gạch chân 2px `--accent` cho tab chọn, không pill gradient.
- Thông báo toast: 4 loại (thành công/lỗi/cảnh báo/thông tin) dùng token ngữ nghĩa, tự đóng 4 giây (giữ như hiện tại).

## 8. Ngoại lệ có chủ đích
- `/ads/create` mô phỏng giao diện Meta (`--amc-*`): giữ bố cục riêng; chỉ chuẩn hoá nút/ô nhập dùng chung nếu không phá mô phỏng.
- `/adscheck` workspace (`--ws-*`): giữ bố cục (sidebar con, drawer, bảng tài sản) nhưng đổi token `--ws-*` thành bí danh của token chung và bỏ pill/gradient.
- `/portal/[token]` (khách xem): cùng token, ưu tiên in/đọc trên điện thoại.

## 9. Điểm cần bạn quyết (mặc định tôi đề xuất, ghi sẵn)
1. **Màu nhấn**: `#0B6BCB` (UI, đạt AA) thay vì xanh logo `#0185ED` (3,76:1). *Đề xuất: dùng `#0B6BCB`, giữ `#0185ED` cho logo/focus.*
2. **Dark mode**: hiện có công tắc sáng/tối và 331 chỗ `dark:`. *Đề xuất: chuẩn chính là sáng; dark vẫn chạy qua bộ token tối nhưng **không** thiết kế lại trong 4 PR; nếu muốn bỏ hẳn, ta xoá công tắc ở PR1 để giảm việc.*
3. **Mật độ mặc định**: hàng bảng 36px (dày) thay vì ~48px hiện tại. *Đề xuất: 36px mặc định, có công tắc "Thoáng" (44px) ở thanh lọc trang nặng dữ liệu.*
4. **Cỡ chữ dữ liệu 13px** (bảng/form) thay vì 10–12px hiện tại.
5. **Pill (bo tròn) cho nút**: bỏ hoàn toàn (hiện 157 `rounded-full`, ADS Check dùng pill). *Đề xuất: bỏ, chỉ giữ cho avatar/chip.*

## 10. Cách triển khai kỹ thuật (để PR1 không tái phạm lỗi cũ)

```css
/* app/globals.css */
@layer theme, base, components, legacy, utilities;
@import "tailwindcss";            /* theme+utilities nằm trong cùng thứ tự layer ở trên */
@import "./tokens.css";           /* :root { --bg … } — một nguồn token duy nhất */
```
- `@layer base`: luật cho thẻ trần (`h1–h4`, `table`, `th`, `td`, `input`, `select`, `textarea`, `button` reset) **chỉ đọc token**; độ đặc hiệu thấp nên utility ghi đè được.
- `@layer components`: `.btn`, `.badge`, `.card`, `.panel`, `.table`, `.input`, `.modal`, `.page-header`… định nghĩa **một lần**.
- `@layer legacy`: `admin.css`/`vibrant.css` còn lại (trước khi sạch gradient/tím) và 284 vá `[class*=]` — **thấp hơn utilities** nên không thể đè class mới; xoá dần theo từng PR, hết ở PR4.
- `tokens.css` cũng khai báo bí danh để mã cũ chạy tiếp: `--page→--bg`, `--ink→--text`, `--muted→--text-muted`, `--line→--border`, `--surface-2` giữ tên; `--ux-*`, `--spotify-*`, `--vb-*` bị xoá.
- Component React: `components/ui/{Button,Badge,Card,KpiCard,DataTable,Modal,Field,PageHeader,FilterBar,Notice}.tsx`; trang chỉ truyền props, không tự ghép màu.
- Kiểm tra tự động (thêm ở PR1, nâng chuẩn ở PR4): test Node quét `app/**/*.tsx` và `*.css` — cấm `gradient`, `violet|purple|fuchsia`, hex cứng ngoài `tokens.css`/danh sách ngoại lệ §8, `text-[9|10|11px]`; Playwright chụp trước/sau 1440×900, kiểm không tràn ngang và không lỗi JS.
