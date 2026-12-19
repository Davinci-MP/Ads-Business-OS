# UI_AUDIT.md — Audit giao diện `apps/web` (chờ duyệt)

Ngày: 2026-12-18 · Phạm vi: chỉ đọc mã + đo trong trình duyệt. **Chưa sửa mã giao diện nào.**
Đề xuất thiết kế đi kèm: [`DESIGN.md`](DESIGN.md). Lộ trình PR: cuối tài liệu này.

Quy ước: **[Đo]** = số liệu đếm từ mã/trình duyệt trong phiên này; **[Suy ra]** = kết luận từ số liệu; **[Đề xuất]** = ý kiến, cần bạn duyệt.

---

## 1. Tóm tắt (đọc phần này nếu ít thời gian)

1. **Nguyên nhân gốc của giao diện "lệch": CSS toàn cục không nằm trong `@layer`, còn Tailwind v4 đặt mọi utility trong `@layer utilities`.** Theo quy tắc cascade, CSS không-layer luôn thắng CSS trong layer, bất kể độ đặc hiệu. Hệ quả **[Đo]** trên `/materials` (Playwright, 1440×900):

   | Class viết trong mã | Kỳ vọng | Thực tế đang hiển thị | Bị đè bởi |
   |---|---|---|---|
   | `td` `px-2 py-1.5` | 8px / 6px | **18px / 12px** | `admin.css` `td{padding:12px 18px}` |
   | `th` `px-2 py-2` | 8px / 8px | **18px / 12px**, chữ HOA 10.5px | `admin.css` + `vibrant.css` |
   | `input`/`select` `px-2 py-1 rounded` | 8/4px, bo 4px | **12/9px, bo 10px** | `admin.css` + `vibrant.css` |
   | `h1` `text-lg` | 18px | **28px** | `admin.css` `h1{font-size:28px}` |
   | `.btn.primary` | nút đặc 1 màu | **gradient tím→xanh + glow tím** | `vibrant.css` |
   | mục sidebar đang chọn | — | gradient tím + glow | `vibrant.css` |

   → Mọi lần ta "chỉnh class Tailwind" cho bảng/ô nhập/tiêu đề đều **không có tác dụng**, nên các trang khó đồng nhất và mật độ dữ liệu bị phình (hàng bảng cao 12+12px padding).

2. **Có 3 bộ token màu cạnh tranh** (`globals.css` kiểu Spotify tối; `admin.css` `--page/--surface/...`; `vibrant.css` `--vb-*` tím). **[Đo]** `--spotify-*`, `--ux-*`, palette `spotify`/`brand` trong `tailwind.config.js` có **0 chỗ dùng** trong `.tsx` → mã chết.

3. **Trang viết "dark-first" rồi bị vá lúc chạy**: `admin.css` + `vibrant.css` chứa **284 selector thuộc tính `[class*="…"]`** (260 + 24) để đổi màu Tailwind tối (`bg-slate-900`, `text-white`, `bg-indigo-600`…) sang token sáng. Ví dụ `text-white`/`text-slate-200` bị ép thành `var(--ink)` trên toàn `.app-content`, nên phải vá tiếp `bg-indigo-600 {color:#fff}`. Đây là bẫy dễ vỡ: đổi 1 class là kết quả đổi theo.

4. **Giao diện loè loẹt là do `vibrant.css` (194 dòng, 13 gradient)**: banner `PageHeading` gradient tím + bóng sáng, nút chính gradient, mục sidebar gradient, icon KPI gradient 4 màu, hover thẻ nảy lên. Đồng thời mã trang dùng **170 lần** class `violet/purple/fuchsia` và **45+65 lần** `bg-indigo-*`/`text-indigo-*`.

5. **Component dùng chung rất mỏng và bị nhân bản**: `components/admin-ui.tsx` (7 export) và `components/ui.tsx` (`Tag`) là hết. Mỗi trang tự viết lại Badge/Notice/Pager/Modal/Card (xem §4).

6. **Mật độ chữ quá nhỏ**: **339** chỗ `text-[9px|10px|11px]`, `th` ép 10.5px chữ HOA; `--muted` light `#666` trên `#fafafa` đạt 5.5:1 nhưng chữ 10px vẫn khó đọc.

7. **528 `style={{…}}` và 1.322 mã hex cứng trong `.tsx`** (nhiều nhất: `telegram/page.tsx` 117 hex/173 style, `vias/maxcare` 96/102, `sheets/page.tsx` 96) — màu nằm ngoài token nên không đổi theo theme.

---

## 2. Kiến trúc CSS hiện tại

Thứ tự nạp (`app/layout.tsx`): `globals.css` → `admin.css` → `vibrant.css`; thêm `workspace.css` (ADS Check), `adcreate.css` (`/ads/create`), `integrations.css`, `wallets.module.css`. Theme: `<html data-theme="light">` luôn có thuộc tính → mọi selector `:root[data-theme] …` của `vibrant.css` **áp cho cả sáng lẫn tối**.

| File | Dòng / KB | `!important` | Hex | Gradient | Tím/indigo | `@layer`? | Vai trò thực tế |
|---|---|---|---|---|---|---|---|
| `globals.css` | 339 / 6 | 0 | 73 | 0 | 0 | có (chỉ `@layer base` h1–h3) | Tailwind import + **bộ Spotify tối còn sót** (`table`, `th`, `td`, `.card`, `.tag`, `.toolbar button`, `.status-form`…) |
| `admin.css` | 374 / 49 (dòng minify rất dài) | 24 | 164 | 0 | 46 | **không** | Token chính `--page/--surface/--ink/--line/--accent`, `.btn`, `.panel`, bảng, form, sidebar, modal + **260 vá `[class*=]`** |
| `vibrant.css` | 194 / 13 | 0 | 83 | **13** | 11 | **không** | Lớp "sinh động": đè lại nút, thẻ, sidebar, banner, trạng thái bằng gradient tím + **24 vá `[class*=]`** |
| `workspace.css` | 307 / 26 | 1 | 119 | 3 | 7 | không | ADS Check (`.ws-*`), token riêng `--ws-*`, nút `.ws-top-tabs` pill trắng-trên-xanh |
| `adcreate.css` | 274 / 20 | 0 | 47 | 1 | 0 | không | `/ads/create` mô phỏng Meta (`--amc-*`) — **cố ý** giữ giao diện kiểu Meta |
| `integrations.css` | 27 / 2 | 0 | 0 | 0 | 0 | không | Nhỏ, ổn |
| `wallets.module.css` | 13 / 3 | 0 | 44 | 0 | 0 | CSS Module | Màu cứng riêng cho `/config/wallets` |

**[Đo]** Số selector nhắm thẳng thẻ trần (`button`, `input`, `select`, `table`, `th`, `td`, `h1–h3`, `p`, `a`, `label`…): globals 22, **admin 112**, vibrant 13, workspace 71 (đa số đã scope `.ws-root`), adcreate 28 (scope `.amc-*`).

### 2.1 Mọi chỗ style toàn cục đang ghi đè class Tailwind

Nhóm A — **Thẻ trần không scope** (ảnh hưởng toàn app, thắng mọi utility):

| Selector (file) | Thuộc tính gây đè | Class Tailwind bị vô hiệu |
|---|---|---|
| `table`, `th`, `td` (`globals.css`) | nền `#181818`, chữ trắng, viền `#282828`, bóng, `th` HOA 11px letter-spacing 1.4px, `white-space:nowrap` | `bg-*`, `text-*`, `p-*`, `whitespace-*`, `shadow-*` trên bảng |
| `table`, `th`, `td`, `tr:hover td` (`admin.css`) | nền `--surface`, `th` nền `--surface-2` không HOA, **`td/th{padding:12px 18px}`**, hover `--accent-soft` | `px-*`, `py-*`, `text-*` ở `th/td`, `hover:bg-*` ở `tr` |
| `input:not([checkbox/radio])`, `select`, `textarea` (`admin.css`) | `border`, `background`, `color`, **`border-radius:8px`, `padding:9px 12px`**, min-height | `px-*`, `py-*`, `rounded*`, `border-*`, `bg-*`, `text-*` |
| `:is(input,select,textarea)` (`vibrant.css`) | `border-radius:10px`; `:focus` shadow 3px `--accent-soft` | `rounded*`, `focus:ring-*` |
| `h1,h2,h3,h4` (`admin.css` + `globals.css` `@layer base`) | `h1:28px/700`, `h2:17px/650`, `h3:15px`, `letter-spacing:-.035em`, màu `--ink` | `text-lg`, `text-sm`, `font-*`, `tracking-*`, `text-*` màu |
| `p{margin-top:.4em}` (`admin.css`) | margin-top | `mt-0`, `space-y-*` có thể lệch 0.4em |
| `button{cursor/opacity}`, `button:disabled{opacity:.5}` (`admin.css`) | hợp lý, ít hại | — |
| `*{transition:none!important;animation:none!important}` trong `prefers-reduced-motion` | đúng chủ đích (a11y) | giữ nguyên |
| `body{font-size:14px;line-height:1.55}` + `html,body{background:#fff}` (`globals.css`) | hai nguồn nền body (`#fff` vs `--page`) | — |

Nhóm B — **Class component toàn cục** (`.btn`, `.panel`, `.card`, `.pill`, `.status`, `.tag`, `.toolbar button`, `.status-form button`): **[Đo]** `.btn` dùng 326 lần, `.panel` 55, `.card` 38, `.pill` 38, `.status` 36. Định nghĩa **ba lần** (`globals` Spotify → `admin` trung tính → `vibrant` gradient), file nạp sau thắng. Hiện kết quả cuối là của `vibrant.css`.

Nhóm C — **Vá theo tên class Tailwind (`[class*=…]`) — 284 selector**:
- `admin.css:41–62, 116–117`: map `bg-slate-800/900/950`, `bg-gray-*`, `bg-[#111827]`…`bg-[#1A1B2E]` → `--surface/--surface-2`; `border-slate-700/800` → `--line`; `text-white|slate-100|200` → `--ink` (!); `text-slate-400|300` → `--muted`; `rounded-2xl|3xl` → 12px; `button[class*="rounded-full"]` → 8px; `bg-indigo-600|emerald-600|purple-600|blue-600` → `color:#fff`.
- `admin.css:350–358`: ở theme sáng, đảo `bg-emerald/green/teal/rose/red/amber/yellow/blue/sky/cyan-800…950` và `text-*-100…400` (về màu tối/đậm).
- `vibrant.css:131–137`: nút Tailwind `bg-indigo-6/7`, `bg-blue-6/7`, `violet/purple-6`, và `bg-black|neutral-9|zinc-9|slate-9|gray-9` (theme sáng) → **gradient tím**.
- `vibrant.css:145–157`: nút/nhãn trong `.page-heading` → kính mờ; nút chính → trắng chữ `#4f46e5`.

Nhóm D — **Tín hiệu mã chết**: `tailwind.config.js` palette `spotify.*` (0 dùng), `brand.*` (0), `--spotify-*` (0), `--ux-*` (0); `adsos.*` còn dùng 29 chỗ (giữ, ánh xạ sang token mới).

Nhóm E — **Lỗi cụ thể đã thấy**
- `globals.css` `.page h1{color:#fff}`, `.card{background:#181818}` (tối) — 19 file dùng `.page`, 38 dùng `.card`: chỉ "đúng" nhờ bị `vibrant/admin` đè; nếu gỡ lớp đè sẽ chữ trắng trên nền trắng.
- `globals.css` có `@import "tailwindcss"` **sau** khối `:root{…}` (PostCSS của Tailwind xử lý được, nhưng sai thứ tự chuẩn).
- `workspace.css` đặt `outline:2px solid #5daaff` cho `a,input,select,textarea`, nhưng `.ws-search input:focus-visible{outline:0!important}` — focus ẩn ở ô tìm kiếm ADS Check (a11y).
- 24 `!important` trong `admin.css` rải ở `.global-search input`, `.via-search/.via-edit input` (ép chiều cao/padding ô nhập), `.mobile-menu`, `.icon-btn`, vài luật ép màu tối (`#202024`, `#3a3a42`, `#d1d5db`) và khối `prefers-reduced-motion` (khối này đúng chủ đích).

---

## 3. Màu & nhận diện

- **Brand VEX TECH** (`public/vextech-logo-512.png`): xanh điện (≈ `#0185ED`, trung vị mẫu `rgb(1,133,237)`) + bạc trên nền đen. **Không có tím** trong logo.
- Màu nhấn đang dùng: tím `#6c5ce7`→`#4f7df9` (gradient), `#4f46e5` (indigo), `#0070f3`/`#3291ff` (token `--accent`), `#1ed760` (Spotify xanh lá, mã chết), `#0e73dd`/`#0754c3` (workspace). **5+ màu nhấn khác nhau.**
- Tương phản **[Đo]**: `#0185ED` trên trắng = **3,76:1** (không đạt AA 4,5:1 cho chữ nhỏ/nút chữ trắng). `#0B6BCB` = 5,28:1 (đạt). → DESIGN.md đề xuất dùng `#0B6BCB` làm màu nhấn UI, `#0185ED` chỉ cho logo/viền focus/trang trí lớn.
- Trạng thái: tồn tại 3 hệ (`.status`+`--st-*`, `.pill/.tag`, Tailwind `emerald/rose/amber` từng trang) với nhãn lẫn lộn Anh/Việt (`LIVE`, `DIE`, `PARTIAL`…).

## 4. Component dùng chung & bản sao

| Nhu cầu | Bản "dùng chung" | Bản sao tự viết (ví dụ) |
|---|---|---|
| Nút | class `.btn(.primary/.danger/.sm/.icon)` (326 chỗ) | nút Tailwind `bg-indigo-600 rounded-full…` (vá bằng `vibrant.css`), `.toolbar button`, `.status-form button`, `.ws-primary` |
| Badge/Tag | `ui.tsx` `Tag` (8 mã Meta), `.pill/.status/.tag` | `materials/shared.tsx` `Badge`, `sheets-ui` `TONE_CLASS`, `reports/sheets-source-report` `StatusBadge`, `analytics` `Badge` |
| Thẻ/KPI | `admin-ui` `Metric`, `.metric-card`, `.panel`, `.card` | `operations-overview` `Card`, `reports/sheets-source-report` `Card`, `ads/create/ui` `Card`, `DashboardKpiCard` |
| Bảng | **không có component**; `<table>` 93 chỗ viết tay | `materials/shared` (`tableCls/thCls/tdCls`), `.ws-table`, `wallets.module.css .table` |
| Modal | `admin-ui` `Modal` (`<dialog>` native) | **25** `fixed inset-0` tự dựng, `materials` `FormModal`, `vias/maxcare` `Modal`, `.staff-form-modal`, `.ws-*` drawer; z-index lẫn `z-50` ×25, `z-[9999]`, `z-[60]` |
| Ô nhập/Select | không có (style theo thẻ trần) | `materials/shared` `inputCls`; 175 `<select>` viết tay; `Field` chỉ ở `/ads/create` |
| Phân trang | `admin-ui` `Pagination` | `materials/shared` `Pager` |
| Thông báo | `useToast`, `ErrorNotice`, `.notice`, `.error-box` | `materials/shared` `Notice` |
| Trống | `admin-ui` `Empty` | `reports/page` `Empty` |
| Tiêu đề trang | `admin-ui` `PageHeading` (chỉ **9** nơi dùng) | `<h1 className="text-lg font-bold">` tự do ở phần lớn trang (materials, sheets, telegram…) |

`PageHeading` hiện render **banner gradient tím bo 20px** + nút kính mờ (từ `vibrant.css`) — trái với tiêu chí "sáng, sạch, 1 màu nhấn".

## 5. Kiểm kê trang (121 file `.tsx`, kích thước ≈ rủi ro khi sửa)

| Nhóm | Trang (dòng) | Ghi chú cấu trúc |
|---|---|---|
| Tổng quan | `/dashboard` 1299, `unified-overview`, `operations-overview`, `legacy-overview` | dùng `PageHeading`, `.metric-card`, bảng viết tay |
| Khách hàng | `/customers` 551, `/customers/[id]` 1607, `/clients` 356, `/balances` 829, `/reports` 923, `/portal/[token]` 292 | `/customers/[id]` 7 bảng, 23 nút `.btn` |
| Sheets | `/sheets` 2477 | đã gọn ở D-121; 96 hex, 39 `text-[1xpx]` |
| Kho nguyên liệu | `/materials` (63 + 11 file con) | `shared.tsx` là bộ mini-UI tốt nhất hiện có |
| ADS Check | `/adscheck` 1699 (`.ws-*`, token riêng), `/ads-check` 24 | giao diện riêng, nút pill xanh |
| Tài sản QC | `/accounts` 1345, `/bms` 203, `/vias` 945, `/vias/maxcare` 959, `/inventory` 692, `/vcc-risk` 612, `/risk` 32, `/campaigns` 597, `/auto-set-camp` 14, `/ads/create` 410 | `/ads/create` cố ý giao diện Meta |
| Giao tiếp | `/inbox` (10 + `inbox-client`, `inbox-context`), `/telegram` 1718 (117 hex, 173 style inline), `/analytics` 54 | `/telegram` là trang "nặng style inline" nhất |
| Hệ thống | `/tasks` 1066, `/staff` 313, `/staff/[id]` 793, `/teams` 733, `/config` 687, `/config/wallets` 661, `/settings`, `/system`, `/reviews` 431, `/login` 266 | `/tasks` 32 lớp tím, 40 chữ ≤11px |

Khung: `shell.tsx` 281 dòng + `sidebar.tsx` 187 dòng + `admin.css` (sidebar/header).

## 6. Rủi ro của việc dọn CSS (cần biết trước khi duyệt)

1. **Gỡ/đưa vào `@layer` các luật thẻ trần sẽ làm các class Tailwind đang "chết" bỗng có hiệu lực** (vd. `td px-2 py-1.5` thật sự thành 8/6px). Bảng sẽ gọn hơn — đúng ý — nhưng **mọi trang đổi diện mạo cùng lúc**. Cần ảnh chụp trước/sau.
2. **284 vá `[class*=…]` đang giữ trang tối-viết-sáng-chạy được.** Không xoá ở PR1; chuyển vào layer tương thích (`@layer legacy`) rồi xoá dần khi từng trang được migrate, xoá hẳn ở cuối PR4.
3. Một số trang (nhất là `/telegram`, `/vias/maxcare`, `/sheets`) có hàng trăm màu hex/inline → chỉ chuẩn hoá được bằng cách sửa từng trang (PR2–4), không bằng CSS.
4. Hiện **chưa có bộ ảnh chụp chuẩn / test hồi quy giao diện**; phải tạo (Playwright + API giả) trước khi sửa. Mock hiện có chỉ phủ `/materials`, `/sheets`, `/analytics`, `/inbox`, `/telegram` (một phần).
5. Dark mode: 331 `dark:` + chuyển `data-theme` đang chạy. Chuẩn "tông sáng sạch" không nói rõ số phận dark → **cần bạn quyết** (DESIGN.md §9).

---

## 7. Lộ trình đề xuất: 4 PR (mỗi PR chỉ giao diện, không đổi API/nghiệp vụ/backend/migration)

> Bạn đã nêu 4 nhóm. Tôi **gán thêm** các trang chưa nằm trong 4 nhóm đó (in nghiêng) để không bỏ sót. Nếu PR3/PR4 quá lớn, tôi tách tiếp (3a/3b…), sẽ báo trước.

### PR1 — Nền tảng: dọn CSS + token + component gốc + layout
- Tạo `app/tokens.css` (toàn bộ biến theo DESIGN.md) và khai báo `@layer theme, base, components, legacy, utilities` — luật thẻ trần chuyển vào `@layer base`, class `.btn/.panel/.card/.pill/.status` định nghĩa lại **một lần** trong `@layer components` từ token; `admin.css`/`vibrant.css` chuyển vào `@layer legacy` (nằm dưới utilities) sau khi **gỡ gradient, glow, banner tím, hover nảy**.
- Xoá mã chết: bộ Spotify trong `globals.css`, palette `spotify`/`brand` và token `--spotify-*`/`--ux-*`.
- Component gốc `components/ui/`: `Button`, `Badge` (map trạng thái tiếng Việt), `Card`/`KpiCard`, `DataTable` (+ `Th`/`Td` số căn phải), `Modal` (gộp `FormModal`/`Modal` các nơi), `Field`/`Input`/`Select`, `PageHeader` (thay banner), `FilterBar`, `Notice`.
- Layout: sidebar (active = nền `--accent-soft` + chữ accent, bỏ gradient), header, khoảng cách `app-content`; logo giữ nguyên.
- Tiêu chí xong: ảnh chụp 1440×900 của ~12 trang chính trước/sau; không tràn ngang; `node --test` + `npm run build` đạt; `grep -c gradient` ở CSS chung = 0; không còn `violet|purple|fuchsia` trong CSS chung.
- Rủi ro cao nhất (đổi diện mạo toàn cục). Mitigation: giữ `@layer legacy` để trang chưa migrate không vỡ.

### PR2 — Tổng quan / Khách hàng / Sheets
- `/dashboard`, `unified-overview`, `operations-overview`, `/sheets`, `/customers`, `/customers/[id]`, *`/clients`, `/balances`, `/reports`, `/portal/[token]`*.
- Áp `PageHeader` (1 nút chính + `Tác vụ nâng cao ▾`), `DataTable`, `Badge` Việt hoá, KPI đồng bộ, bỏ lớp tím/hex cứng/inline lặp; cột tiền căn phải `tabular-nums`.

### PR3 — Kho nguyên liệu / ADS Check
- `/materials` (dùng lại `shared.tsx` làm gốc rồi thay bằng component PR1), `/adscheck`+`/ads-check` (đưa `--ws-*` về token chung nhưng giữ bố cục workspace), *`/accounts`, `/bms`, `/vias`, `/vias/maxcare`, `/inventory`, `/vcc-risk`, `/risk`, `/campaigns`, `/auto-set-camp`*. `/ads/create` giữ giao diện mô phỏng Meta (chỉ chỉnh nút/ô nhập chung nếu cần).

### PR4 — Hộp thư / Telegram / Phân tích (+ phần còn lại) + dọn cuối
- `/inbox`, `/telegram` (nặng nhất: 173 inline style), `/analytics`, *`/tasks`, `/staff`, `/staff/[id]`, `/teams`, `/config`, `/config/wallets`, `/settings`, `/system`, `/reviews`, `/login`*.
- Commit cuối: xoá `@layer legacy` (284 vá `[class*=]`), `vibrant.css`, `wallets.module.css` màu cứng; thêm test quét mã (không `violet|purple|fuchsia`, không `bg-gradient`, không `text-[9-11px]` ngoài badge).

Quy trình mỗi PR: nhánh riêng từ `main` → `node --test` → `npm run build` → Playwright trước/sau 1440×900 → ghi `docs/PROJECT_STATUS.md` → mở PR, **không tự merge**.

## Tổng kết 4 PR (2026-12-19)

| PR | Phạm vi | Trạng thái |
|---|---|---|
| #101 (PR1) | Nền CSS: token, `@layer`, `components/ui/*`, `/ui-preview` | Đã merge |
| #102 (PR2) | /dashboard, /customers, /sheets | Đã merge |
| #103 (PR3) | /materials, /adscheck, workspace, 3 modal | Đã merge |
| PR4 | /inbox, /telegram, /analytics, topbar ≥12px, bỏ gradient, đổi tên `ui.tsx` → `api-hooks.tsx` | Mở, chờ duyệt |

Việc còn lại sau PR4: chuẩn hoá các trang phụ (tasks, inventory, portal, staff, clients, vcc-risk, accounts, reports…) rồi gỡ nốt `legacy-remap.css` (114 selector đang còn dùng); thiết kế lại dark mode.
