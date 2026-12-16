# DECISIONS.md — Quyết định đã duyệt

> Quy tắc: thay đổi quy tắc kinh doanh/đối soát phải được **chủ dự án phê duyệt rồi mới ghi vào đây**. Agent KHÔNG TỰ sửa mục đã duyệt, KHÔNG TỰ chuyển NEEDS_CONFIRMATION thành "đã duyệt".

## Đã duyệt — 2026-12-14: Thu thập mọi nhóm và AI bóc bill chuyển tiền chờ duyệt

| Mã | Quyết định |
|---|---|
| D-099 | VXNQR yêu cầu ghi thụ động tin nhắn, caption và media (`media_type`, `telegram_file_id`; không lưu byte, không lộ BOT_TOKEN) của MỌI nhóm bot thấy, kể cả nhóm chưa gắn Customer/Team (tự tạo `telegram_groups`, `customer_id` NULL; chỉ Admin đọc nhóm chưa gắn). Ảnh bill/tin báo chuyển khoản được xếp hàng `bill_scan_status=QUEUED` và AI Vision (Gemini) bóc ở tác vụ nền sau khi webhook đã trả 200: chỉ tạo `topup_submissions` `PENDING` (`source=AI_GROUP`; unique `(group_chat_id, telegram_message_id)`; cảnh báo trùng `transaction_ref`/TXID), không bao giờ tự cộng số dư. Admin duyệt trên Web `/telegram` tab 6 (sửa số/khách; trùng mã cần xác nhận) mới tạo `LedgerTransaction` DEPOSIT idempotent qua luồng prepaid sẵn có (Decimal ROUND_HALF_UP, audit); Staff nhận 403. Giữ D-081/D-097: không gửi gì vào nhóm; bot chỉ báo chat riêng Admin khi bật env `ADSOS_TELEGRAM_AI_BILL_ADMIN_NOTIFY`. Ghi sổ vẫn bị `prepaid.writable()` giới hạn `APP_ENV=local`; ngoài local, duyệt trả 409 và giữ PENDING (xem NEEDS_CONFIRMATION). |
| D-100 | VXNQR đồng ý cho ghi sổ ngân sách khi Admin bấm Duyệt bill AI (D-099) ở môi trường thật. `prepaid.writable()`, `process_approved_transactions` và job prepaid dùng chung `ledger_writes_allowed()`: luôn cho phép ở `APP_ENV=local`; ngoài local chỉ khi env `ADSOS_ALLOW_PREPAID_WRITES=true` do Ubuntu bật chủ động (mặc định tắt, kể cả staging; không có trong form Cài đặt). Cờ áp dụng cho toàn bộ ghi sổ prepaid, không riêng bill AI. Vẫn cần Admin duyệt từng phiếu, Decimal ROUND_HALF_UP, idempotent, audit. |
| D-101 | VXNQR yêu cầu AI đọc bill cho nhóm có 3-4 Trưởng phòng chuyển thay nhiều nhân viên/khách: người gửi KHÔNG quyết định khách. Lưu tin được reply (`reply_to_*`); worker gom caption, tin reply, tối đa 5 tin ±2 phút cùng nhóm và danh sách khách thuộc Team/nhóm (cả khách active nếu nhóm chưa gắn, kèm nhân viên phụ trách) cho AI Vision đối chiếu với `transfer_content`. Kết quả chỉ là gợi ý (`suggested_customer_id`, `suggested_confidence` high/medium/low, `match_reason`), tách khỏi `customer_id`: không tự khóa khách, không tự cộng tiền, luôn `PENDING`. Backend loại ID ngoài danh sách và hạ gợi ý về `low` nếu tên khách không xuất hiện ở bất kỳ nguồn văn bản nào. Phiếu Leader cũ được AI làm giàu chuyển sang đường duyệt Web có ghi sổ. Tab 6 hiển thị người gửi, reply, khách gợi ý + lý do + badge, điền sẵn ô chọn khách và xếp khách của Team lên đầu. |
| D-102 | VXNQR yêu cầu Live Chat 2 chiều `/inbox` trên Web CRM để Admin và Staff có `can_send_telegram` đọc/trả lời khách (khách vẫn dùng Telegram qua Bot). Backend: `telegram_messages` thêm `sent_by_user_id`, `status` (SENT/FAILED), `send_error`, `read_at`, `read_by_user_id` (migration `b8a9b0c1d2e3`); API `/api/v1/inbox/*` (danh sách, lịch sử phân trang, gửi text/ảnh/reply, đánh dấu đọc, đếm chưa đọc, proxy ảnh, thẻ khách, SSE `/inbox/stream`). Phạm vi Staff dùng cùng quy tắc D-098 (`resolve_staff_scope`; nhóm chỉ khi mọi khách trong nhóm thuộc phạm vi; chat riêng chỉ khi khách thuộc phạm vi; chat chưa gắn chỉ Admin) và được kiểm lại ở mọi route + luồng SSE; ngoài phạm vi → 403. Gửi tin ghi OUTBOUND kèm `sent_by_user_id`, `telegram_message_id` từ phản hồi Telegram, AuditLog + StaffAuditLog; lỗi Telegram lưu `FAILED` và trả 502 (không mock fallback). Trạng thái đọc dùng chung toàn hộp thư (`is_read`), trả lời = đã xử lý tin khách. Realtime: broker asyncio trong tiến trình, **yêu cầu `adsos-api` chạy 1 worker uvicorn** (Dockerfile hiện vậy, APScheduler cũng cần); chạy nhiều worker phải chuyển sang PostgreSQL LISTEN/NOTIFY — CHƯA triển khai. Không đổi D-081: bot vẫn im lặng trong nhóm; ghi tin vào hộp thư không gửi gì lên Telegram. |
| D-103 | VXNQR yêu cầu sau khi deploy PR #80: (1) Bot TUYỆT ĐỐI không dùng Trợ lý AI trả lời khách/nhóm. Tin tự do (text/ảnh/tệp) của khách ở chat riêng và trong nhóm chỉ được lưu DB và đẩy SSE `/inbox` để nhân viên tự trả lời. AI Copilot trên Telegram chỉ trả lời đúng Admin đã xác thực (`admin_chat_id`) nhắn riêng 1-1; lệnh `/ai`, `/copilot`, `/hoi` ngoài trường hợp đó bị bỏ qua im lặng. Lệnh cố định (`/start`, `/myid`, `/balance`, `/accounts`, `/tk`, `/baocao`, `/stopads`, `/menu`...) theo Ma trận Quyền và 4 loại việc có sẵn của bộ điều phối (thêm mail BM, thêm TKQC, tất toán, nạp) giữ nguyên; các phản hồi cố định cũ (Chat ID cho khách chưa liên kết, từ chối khi chưa bật `allow_bot_inbox`) giữ nguyên. Mọi tin chat riêng của khách (kể cả khách chưa liên kết; ảnh/tệp lưu `telegram_file_id`) đều được lưu, chỉ Staff trong phạm vi/Admin đọc được. (2) Thứ tự xử lý: lưu → `commit()` → đẩy SSE ngay; chuyển tiếp thông báo Telegram phụ chạy nền sau khi trả 200 (`process_update(..., defer_notifications=True)` + `run_deferred`); AI Vision bóc bill vẫn nền. Mỗi dòng tin chỉ phát SSE một lần. |
| D-104 | VXNQR yêu cầu bỏ 2 phản hồi tự động cản trở hội thoại ở tin tự do (không bắt đầu bằng `/`) của khách ở chat riêng: nhắn Chat ID cho khách chưa liên kết và câu từ chối khi chưa bật `allow_bot_inbox` (cả thông báo thiếu quyền `inbound_inbox`). Bot im lặng, tin vẫn lưu và đẩy SSE `/inbox` để nhân viên nói chuyện trực tiếp; chỉ lệnh `/` có sẵn (vd `/myid`) được bot trả lời. Chuyển tiếp Telegram cho Admin/Nhân viên chỉ còn với khách đã liên kết và bật `allow_bot_inbox`. Bổ sung D-103. |
| D-110 | VXNQR yêu cầu nút tải `.zip` của extension `smit-crm-bridge` trên `/adscheck`. `GET /api/v1/adscheck/smit-bridge-extension/download`: bắt buộc Bearer (không đăng nhập → 401, không phải OWNER/ADMIN → 403; không dùng local bypass/Key Extension), nén tại chỗ vào bộ nhớ với thư mục gốc `smit-crm-bridge/`, loại `tests/`, `*.test.mjs`, `node_modules`, `.DS_Store`, `__pycache__`, `build-bundle.mjs`; tên file `smit-crm-bridge-v{version}.zip` lấy từ `manifest.json`; thiếu thư mục → 404, manifest hỏng → 500 (tiếng Việt). Docker: context của image API là `apps/api` nên `extensions/` KHÔNG có trong container; dùng bản chép `apps/api/app/static/smit-crm-bridge/` (tạo bằng `node extensions/smit-crm-bridge/build-bundle.mjs`, có test chống lệch), ưu tiên thư mục nguồn khi có (dev). Không đổi `Dockerfile`/compose để khỏi ảnh hưởng triển khai Railway. Nút chỉ hiện cho OWNER/ADMIN; không lộ `ADSOS_SMIT_BRIDGE_TOKEN`. | Đã duyệt |
| D-109 | VXNQR yêu cầu Extension `smit-crm-bridge` (v1.1.0) chạy ngầm, bỏ thanh nổi: `MutationObserver` + debounce 3000ms, bỏ qua bảng 0 dòng, chống gửi trùng bằng hash ổn định (sắp theo `account_id`, lưu `lastSyncedHash` trong `chrome.storage.local`, chỉ nhớ khi gửi thành công), công tắc `autoSyncEnabled` (mặc định bật), `FORCE_SYNC` từ Popup bỏ qua hash/công tắc, badge icon (`...`/số/`!`/`OFF`) và `lastSyncResult`. Quyền manifest giữ nguyên: chỉ `storage` + SMIT + CRM, không `tabs`/`cookies`/Facebook; backend không đổi. | Đã duyệt |
| D-108 | VXNQR yêu cầu đồng bộ TKQC từ SMIT Ads Check V6 qua Chrome Extension cầu nối riêng `extensions/smit-crm-bridge` (quyền chỉ `adscheckv6.smit.vn`, `api.vextech.vn`, `localhost:8000`; không đụng facebook.com/VIA). Endpoint `POST /api/v1/adscheck/smit-sync` xác thực bằng `X-Bridge-Token` khớp env tùy chọn `ADSOS_SMIT_BRIDGE_TOKEN` (so sánh constant-time) hoặc Bearer OWNER/ADMIN; Key Extension của khách/nhân viên và token Bridge VIA cũ KHÔNG đủ quyền. Khớp theo `synced_ad_accounts.act_id` (không có `act_`); chỉ cập nhật status_dot/account_status, balance, total_spend+amount_spent, spend_cap (Không giới hạn = 0), threshold, ad_trust_dsl, currency, disable_reason; không đổi customer_id, via_profile_id, holder VIA, service_fee_rate. Số tiền parse bằng Decimal ROUND_HALF_UP; thiếu/không hiểu → giữ giá trị cũ. TK chưa có trong CRM: bỏ qua (`NOT_IN_CRM`), không tạo vì `via_profile_id` bắt buộc; cần chủ dự án quyết định có tạo VIA giữ chỗ hay không (xem NEEDS_CONFIRMATION). Có Audit Log `SMIT_SYNC` (chỉ số đếm, không chứa token). | Đã duyệt |
| D-107 | VXNQR yêu cầu nâng cấp cột phải `/inbox` thành Customer Context Sidebar. `GET /inbox/conversations/{chat_id}` trả thêm: Team/nhân viên phụ trách (`StaffCustomerAssignment`), `allow_bot_inbox`, `bot_started` (có tin INBOUND ở chat riêng; không phải bằng chứng /start tuyệt đối), danh sách kênh Telegram (chat riêng chính+phụ, nhóm) đã lọc theo `ChatAccess`, số dư từng tiền tệ, phí tháng, Chi tiêu Meta/báo cáo lấy từ cache đối soát tháng hiện tại (không tự tính, thiếu → `null` hiển thị `—`), `customer_sheet_url`=`public_sheet_url`, `internal_sheet_url` (giống `/customers`: Staff trong phạm vi đều thấy), 3 bill gần nhất (`TopupSubmission`, kèm bill chỉ có gợi ý AI nhưng gắn `suggested`), TKQC LIVE lên đầu kèm `account_id`, `spend_today`, `total_spend`, `spend_cap`(0 = không giới hạn), phần còn lại. Thêm cột `customers.internal_note` (migration `d0c1d2e3f4a5`) và `PATCH /inbox/customers/{id}/note`: Admin mọi khách, Staff chỉ khách trong `resolve_staff_scope` (403), có Audit Log + StaffAuditLog, chỉ lưu DB, không gửi Telegram. | Đã duyệt |
| D-106 | VXNQR yêu cầu PWA + Web Push (VAPID) cho `/inbox`. Push chỉ khi tin INBOUND của khách (riêng/nhóm), không push tin outbound/hệ thống; Admin nhận mọi hội thoại, Staff chỉ trong `resolve_staff_scope`/`can_send_telegram`. Payload tối thiểu `{title, body≤100, chat_id, url, tag}`, ảnh → `[Hình ảnh]`. Gửi bất đồng bộ (ThreadPoolExecutor), 404/410 → `is_active=False`. Thu hồi subscription khi đăng xuất (client gọi unsubscribe trước khi xoá phiên), khoá/vô hiệu/xoá/đổi mật khẩu (listener `before_flush` + `token_version` dự phòng). Env tuỳ chọn `ADSOS_VAPID_PUBLIC_KEY/PRIVATE_KEY/SUBJECT`; thiếu khoá → `enabled:false`, không lỗi. `?next=` chỉ nhận đường dẫn nội bộ để giữ `?chat_id=` qua `/login`. Migration `c9b0c1d2e3f4` (bảng `push_subscriptions`). | Đã duyệt |
| D-105 | VXNQR yêu cầu Danh bạ trong `/inbox` để chủ động nhắn mở đầu cho khách đã liên kết Telegram. `GET /api/v1/inbox/contacts` trả khách (chat riêng từ `telegram_chat_id` + liên hệ phụ) và nhóm gắn khách/Team, kể cả chưa có tin nào (`has_messages`), lọc theo `resolve_staff_scope` (cùng quy tắc `/inbox`); khách chưa liên kết Telegram không có trong danh bạ. Mở chi tiết/lịch sử/gửi tin tới chat trong danh bạ không còn lỗi dù chưa có bản ghi; chat lạ hoặc ngoài phạm vi: Staff 403, Admin 404. Lỗi Telegram (khách chưa `/start`, chặn bot, chat không tồn tại, bot bị xóa khỏi nhóm) được dịch sang tiếng Việt, trả 409 và lưu `FAILED`; lỗi khác giữ 502. Web: nút "+ Nhắn mới" ở cột trái; gửi thành công thì hội thoại hiện đầu danh sách chính. |

## Đã duyệt — 2026-12-13: Lịch sử hội thoại nhóm cho Copilot

| Mã | Quyết định |
|---|---|
| D-098 | VXNQR yêu cầu ghi hội thoại nhóm đang theo dõi từ khách/nhân viên/Admin, lưu danh tính/vai trò và giờ gốc, chống trùng theo ID tin Telegram. Copilot Web và chat riêng đọc cả đã đọc/chưa đọc, gồm tin chưa gắn khách, lọc nhóm/khách/thời gian/từ khóa với giới hạn an toàn. Backend kiểm tra quyền Admin hoặc `resolve_staff_scope`; không lộ hội thoại nhóm/khách khác. Nhóm chung chỉ mở toàn bộ lịch sử khi Staff có quyền toàn bộ phạm vi nhóm; nhóm chỉ theo dõi chưa liên kết chỉ Admin đọc. Giữ D-081: lưu thụ động không sinh phản hồi/AI trong nhóm. |

## Đã duyệt — 2026-12-13: Tin nhắn nhóm chỉ ghi nhận thụ động (D-097)

| Mã | Quyết định |
|---|---|
| D-097 | VXNQR yêu cầu nhóm im lặng với tin nhắn thường, không echo `received:` hoặc sao chép nguyên văn tin khách ra Telegram gây spam. Tắt chuyển tiếp tự động nội dung nhóm tới Admin/nhân viên, chỉ giữ Inbox DB và ghi nhận thành viên. Không thêm cấu hình tự bật; không đổi luồng tin riêng của khách đã được cấp quyền, lệnh hợp lệ, phiếu bill hoặc yêu cầu share BM có quy trình riêng. Đây là yêu cầu bổ sung cho D-081: ghi DB thụ động không được ngầm kích hoạt gửi Telegram. Sau khi xác thực Tailscale SSH, VXNQR yêu cầu sửa nguồn runtime: vô hiệu hóa poller echo độc lập `/opt/telegram-bot` dùng cùng bot với CRM, giữ mặc định không chạy lại và khôi phục webhook CRM bằng secret hiện có. |

## Đã duyệt — 2026-12-12: Tối ưu server tự host

| Mã | Quyết định |
|---|---|
| D-096 | VXNQR yêu cầu tối ưu server `vextechsv`. Đo thực tế: tải thấp (load 0,2; RAM dùng 1,5/7,2 GB; Postgres 48 MB, cache hit 99,98%; SSD), nên chỉ làm các chỉnh sửa an toàn, không đổi hành vi ứng dụng: (1) giới hạn log Docker mỗi container 10 MB x 5 file (mặc định json-file không giới hạn, sẽ đầy đĩa theo tháng); (2) giới hạn RAM container (api 1 GB, web 512 MB, postgres 1,5 GB) để không ảnh hưởng shop-bot và hệ điều hành; (3) Postgres: `shared_buffers=384MB`, `effective_cache_size=3GB`, `work_mem=8MB`, `maintenance_work_mem=128MB`, `random_page_cost=1.1` (SSD), `max_wal_size=2GB`; (4) web chạy thẳng `node .../next start` thay vì `npx` (bớt tiến trình, nhận SIGTERM đúng) và có healthcheck; (5) dọn build cache Docker cũ (~875 MB). Đã sao lưu DB trước khi deploy và kiểm tra `healthy`, `/health` ok, `crm` 200. Việc cần quyền root chưa làm, để VXNQR quyết: bật `ufw` (hiện tắt), `vm.swappiness=10`, tắt đăng nhập SSH bằng mật khẩu, gỡ `ssh.vextech.vn` khi đã dùng Tailscale ổn định. |

## Đã duyệt — 2026-12-11: Tự host toàn bộ trên server Ubuntu (thay Railway + Vercel)

| Mã | Quyết định |
|---|---|
| D-095 | VXNQR yêu cầu đưa toàn bộ dự án lên server Ubuntu mới (`vextechsv`, IP LAN `192.168.8.40`, Ubuntu 26.04, 4 core/7 GB) và chuyển nguyên dữ liệu. Kiến trúc: Docker Compose `infra/server/docker-compose.yml` gồm `postgres:18-alpine` (cùng major với Railway Postgres 18.7 để `pg_restore` không lỗi phiên bản), `api` (Dockerfile sẵn có, chạy `alembic upgrade head` rồi uvicorn) và `web` (`apps/web/Dockerfile.prod`, `next build` + `next start`, nhúng `NEXT_PUBLIC_API_URL` lúc build). Mọi cổng chỉ bind `127.0.0.1` (API 8000, web 3100 vì 3000 đã thuộc shop-bot); ra Internet qua Cloudflare Tunnel đã có trên server (`api.vextech.vn`→8000, `crm.vextech.vn`→3100, DNS CNAME proxied tới tunnel) thay cho Caddy/NAT vì server chỉ có IP nội bộ. Secret nằm ở `infra/server/.env` (chmod 600, không commit) sao từ biến Railway, thêm `POSTGRES_PASSWORD` mới và `FRONTEND_URL`. Deploy bằng `infra/server/deploy.sh` (gửi `git archive` qua SSH, build tại server, không cần quyền GitHub trên server). `docker-compose.dryrun.yml` tắt mọi scheduler/polling/keepalive để chạy thử song song mà không tranh bot Telegram hay gửi trùng báo cáo. Cắt chuyển 2026-12-11: dừng backend Railway (`railway down`, deployment `80fa33b7` để khôi phục), dump cuối (sha256 khớp), restore và đối chiếu số dòng 83/83 bảng khớp, bật chế độ thật, đổi DNS. Backup: `infra/server/backup.sh` (pg_dump hằng ngày, giữ 14 ngày, kiểm tra bằng `pg_restore --list`). Railway Postgres và project Vercel giữ nguyên làm phương án quay lui. |

## Đã duyệt — 2026-12-06: Gộp request đọc Google Sheets theo workbook, retry/pacing 429, cache dashboard

| Mã | Quyết định |
|---|---|
| D-094 | VXNQR báo production vẫn gặp "429 vượt giới hạn lượt đọc/quota" khi bấm đối soát (34+ khách vượt ~60 lượt đọc/phút/Service Account) và yêu cầu dùng `spreadsheets.values.batchGet` để mỗi file Sheet chỉ tốn 1 request. Kiểm chứng code: luồng đối soát KHÔNG gọi `values.get` mà gọi `read_sheet_detail` = `spreadsheets.get` + `includeGridData` + `ranges=<tab>` cho từng khách (D-089 chỉ gom `list_sheets`), và `_build_customer_report` tiêu thụ công thức (`formula`), định dạng ô (`number_format.type == "DATE"` để đổi serial → ngày; `sheets_structure` dùng `nf_type/nf_pattern`/`bg`/`note`/`formatted`), vùng `merges` và `locale` — `values:batchGet` chỉ trả giá trị thuần nên KHÔNG thay được mà không làm sai kết quả đối soát. Quyết định: giữ nguyên đường đọc đầy đủ nhưng GỘP nhiều tab của cùng workbook vào một `spreadsheets.get` (nhiều tham số `ranges`), chia chunk `DETAIL_PREFETCH_CHUNK = 10` tab/lần (kèm lưới ô nên nhỏ hơn mức 25–30 của values-only): `GoogleSheetsConnector.prefetch_sheet_details`, `customer_sheets.prefetch_direct_sheet_tabs` (gom theo `spreadsheet_id`, dùng chung `_resolve_direct_target_meta` với đọc lẻ), kết quả nằm trong cache của `sheets_read_batch` rồi `read_sheet_detail` đọc từ đó. 5 khách chung 1 workbook = 1 `spreadsheets.get` metadata + 1 `spreadsheets.get` gộp (không `values.get`); 23 khách = 1 + 3. Áp dụng cho: đối soát tháng (`reconcile_customers_for_month`), đối chiếu nạp tiền (`topup_reconciliation._sheet_figures`), đồng bộ nguồn Sheets/cron (`build_sheets_source_report`) và dashboard. Lỗi cô lập: 401/403/429 của request gộp dùng chung cho mọi tab chưa nạp (không bắn thêm request đọc lẻ); lỗi khác (vd 400 do một tab) thì từng tab tự đọc lẻ. Retry 429: tối đa 6 lần, backoff mũ 2/4/8/16/20s + jitter 25%, tôn trọng `Retry-After` (không thấp hơn backoff, trần 65s), chỉ ngủ khi còn deadline (mặc định ngân sách 75s; caller đặt `deadline` thì là trần cứng) — thay hành vi D-089 "backoff ngắn, bỏ cuộc ngay nếu Retry-After > 2s". Pacing toàn tiến trình: giãn cách 0.25s giữa hai request ra Google và "cooldown" dùng chung sau 429 để cron/dashboard/đối soát không dồn vào quota đang quá tải. Dashboard `/dashboard/customer-finance`: khách không có snapshot DB vẫn đọc Sheet trực tiếp nhưng nay có cache bộ nhớ theo (khách, kỳ, link, tab, tên) — đọc tốt giữ 5 phút, lỗi/không hợp lệ giữ 2 phút, lượt đọc chưa xong trước deadline không cache — nên F5 không bắn lại request; cộng nạp trước theo workbook. Giới hạn: cache theo từng tiến trình (mất khi deploy/khởi động lại), số Sheet của dashboard có thể trễ tối đa 5 phút so với lúc Sheet đổi. Không đổi công thức, mapping, quyền hay ghi Sheet. Khôi phục 2026-12-07 sau khi PR #70 bị revert (PR #72); đánh lại số D-094 vì D-093 đã thuộc quyết định TKQC chạy chung (PR #71). Bổ sung: đối soát tháng nạp trước cả tab Sheet Nội bộ (`internal_sheet_url`) trong cùng lượt gộp với Sheet khách. |

## Đã duyệt — 2026-12-06: TKQC chạy chung và ba nguồn chi tiêu độc lập

| Mã | Quyết định |
|---|---|
| D-093 | VXNQR cho phép TKQC có khách chính và khách chạy chung. Campaign chỉ so tên/tên Sheet của các khách được gắn trên chính TKQC, không phân biệt hoa thường, theo ranh giới ký tự phân tách. Khớp duy nhất thì gán khách đó; không khớp thì về khách chính; khớp nhiều khách thì chưa xác định. Admin được ghi đè và trả về tự động. Chi tiêu TKQC chạy chung lấy Campaign theo ngày/kỳ Meta đã xác minh, không cộng snapshot lặp hoặc tổng TKQC sang từng khách; lỗi giữ dữ liệu đã xác minh và báo thiếu dữ liệu. Phí phần chi tiêu dùng mức riêng từng khách, mặc định 4% (chủ dự án xác nhận trong chat). Giữ phạm vi Staff/khách, không lộ Campaign của khách chạy chung. `/customers` tách Meta, báo cáo từ Sheet khách ở Công ty & Team, và bảng nội bộ từ nguồn nội bộ; thiếu/lỗi nguồn nào hiện rõ nguồn đó, không thay thế lẫn nhau. Không thay công thức đối soát, phí nguồn Sheet, ghi Sheet hay dữ liệu production. Quy tắc này thay yêu cầu cũ mỗi TKQC chỉ gắn một khách cho phạm vi được yêu cầu. |

## Đã duyệt — 2026-12-06: Thay logo ADS OS bằng VEX TECH (web + extension) và màn chờ phiên

| Mã | Quyết định |
|---|---|
| D-092 | VXNQR yêu cầu thay màn "Đang kiểm tra phiên đăng nhập…" bằng logo VEX TECH và thay toàn bộ logo ADS OS (`a.`) trên Web lẫn Chrome Extension. Nguồn logo: `vextech-brand-assets.zip` (8 file `vextech-icon-{512,192,128,48,32,16}.png`, `vextech-logo-512.png`, `favicon.ico`; thư mục `assets-vextech` chưa được giải nén). Web: copy 7 PNG vào `apps/web/public/`, `app/favicon.ico` + `app/icon.png` (192px, convention App Router). `app/shell.tsx` — thay hai `<p>` chữ trơn (một nhánh trong `/adscheck` là mã chết) bằng `SessionLoading`: overlay `position:fixed` phủ viewport, logo 512px hiển thị 112px, pulse nhẹ, chữ nhỏ mờ giữ lại, trễ fade-in ~150ms (CSS `animation-delay`) để kiểm tra phiên nhanh khi chuyển tab/route không chớp, tôn trọng `prefers-reduced-motion`; KHÔNG đổi luồng xác minh quyền (vẫn chỉ render children sau khi `verifiedWorkspacePath === pathname`). Thay `a.` ở Sidebar (mở rộng + thu gọn, kể cả dark theme qua `.brand-mark-logo`), trang Login, header workspace `/adscheck`; đổi nhãn sidebar/breadcrumb/tiêu đề login/"Quay về" và tên workspace từ ADSOS/ADSOS BUSINESS OS/AdsOS/FBP ADS sang VEX TECH (giữ "Phiên bản 2.5", giữ `<title>` "Ads Business OS" và tên extension `metaOs`). **`middleware.ts` matcher** loại trừ `icon.png` và `vextech-*.png` (chỉ đúng các file này, không mở rộng theo đuôi file) — nếu không, middleware chuyển ảnh về `/login` khi chưa đăng nhập nên logo ở màn login/màn chờ bị vỡ. Extension: ghi đè `img/icon-{16,48,128}.png` ở nguồn `extensions/adsos-check-bridge` và `extensions/dist/adsos-ads-extension` (manifest giữ nguyên đường dẫn nên không đổi; popup/overlay dùng chính các file này) và thay `img/LOGO.svg` (không được tham chiếu) bằng SVG bọc PNG VEX TECH. Hai gói zip (`extensions/dist/adsos-ads-extension.zip` và `apps/api/app/static/extension/adsos-ads-extension.zip` — bản bot Telegram gửi) được đóng gói lại chỉ thay 4 entry ảnh, các entry còn lại (JS đã obfuscate, manifest v2.3.4) giữ nguyên từng byte; KHÔNG build lại JS, KHÔNG tăng version extension. |

## Đã duyệt — 2026-12-06: Quét TKQC trong BM và 3 bộ lọc kết hợp /adscheck

| Mã | Quyết định |
|---|---|
| D-091 | VXNQR yêu cầu quét đủ TKQC nằm trong BM (kể cả TK chưa gắn quyền cho VIA) và 3 bộ lọc kết hợp trên bảng `/adscheck`. Đọc code: `meta_scan.fetch_via_assets` đã gọi `/{bm}/owned_ad_accounts` + `/{bm}/client_ad_accounts` có theo `paging.next`, nhưng gộp theo "bản nhiều trường hơn" nên MẤT quan hệ BM (không phân biệt BM sở hữu / BM client) và không biết TK nào VIA chưa có quyền. Sửa: hàm thuần `services/bm_account_merge.py` (`merge_accounts`) gộp `/me/adaccounts` + owned + client, khử trùng theo `act_id`, ghi `owner_bm_id/name` (BM sở hữu) và `linked_bm_id/name` (BM client; để trống nếu cùng BM đã sở hữu), `bm_id` chính = owner hoặc client; cột mới nullable `synced_ad_accounts.via_has_access` (migration `w3b4c5d6e7f8`): True = có trong `/me/adaccounts`, False = chỉ thấy qua BM (VIA chưa gắn quyền, UI hiện `⚠ chưa gắn quyền cho VIA`), NULL = không xác minh được (lấy `/me/adaccounts` lỗi — không khẳng định). Nếu owned/client của BM bị Meta từ chối → cảnh báo "VIA có thể chỉ là Employee/thiếu quyền Admin BM"; lưu ý Meta trả 200 + rỗng cho Employee thì KHÔNG phân biệt được với BM thật sự không có TK. Chỉ Graph API chính thức. Luồng đồng bộ khác (`via_manager` sync / extension Bridge) CHƯA đổi — chúng đã gọi owned+client nhưng chưa ghi `via_has_access`. Frontend (`lib/account-filters.ts`, hàm thuần): 3 bộ lọc AND với ô tìm kiếm + bộ lọc sẵn có: (1) ID BM khớp BM sở hữu/client/`bm_id`, nút Bỏ lọc; (2) List ID (chuẩn hóa bỏ `act_`, tách dòng/phẩy/`;`/khoảng trắng, khử trùng) với công tắc Loại trừ (đảo kết quả) và Tự động tích chọn (bấm Lọc → tick toàn bộ dòng khớp), nút Lọc + Bỏ lọc; (3) tick nhiều trạng thái (Hoạt động / Cần thanh toán / Đang xét duyệt / Vô hiệu hóa) kèm số đếm (N) tính trên tập đã qua BM + List ID, nút Bỏ lọc. Lọc chạy client-side trên các TK đã tải ở trang hiện tại (như các bộ lọc nhanh sẵn có). |


## Đã duyệt — 2026-12-06: Lỗi Sheets rõ nguyên nhân và cache trong lượt đối soát

| Mã | Quyết định |
|---|---|
| D-090 | VXNQR báo sau khi hoàn tất OAuth cấp quyền VIA trên production, backend redirect về `http://localhost:3000/vias?success=true` thay vì domain web thật. Nguyên nhân (đọc code `apps/api/app/api/v1/oauth.py`): origin redirect được chọn ở bước `/facebook/login` qua `_frontend_origin(request)` (dùng header `Origin` do trình duyệt đặt), ký vào `state` (HMAC-SHA256) và validate lại ở callback; nhưng allowlist chỉ lấy từ `ADSOS_EXCHANGE_UI_ORIGINS` (mặc định chỉ localhost) và **fallback cứng về `http://localhost:3000`** khi Origin không khớp. Sửa: (1) thêm config `FRONTEND_URL` (alias `WEB_URL`, mặc định `http://localhost:3000`) làm domain mặc định khi không có Origin hợp lệ, và `OAUTH_FRONTEND_ORIGINS` (allowlist, mặc định gồm `crm.vextech.vn`, `app.vextech.vn`, `ads.vextech.vn`, `ads-business-os.vercel.app`). (2) `_allowed_frontend_origins` gộp localhost + `FRONTEND_URL` + `OAUTH_FRONTEND_ORIGINS` + `EXCHANGE_UI_ORIGINS` (tương thích ngược). (3) Fallback đổi từ localhost cứng sang `FRONTEND_URL`; khi `APP_ENV` không phải local thì TUYỆT ĐỐI không fallback localhost mà chọn origin https thật trong allowlist. (4) Giữ chống open-redirect: state ký HMAC + validate origin ∈ allowlist ở cả login và callback (origin lạ → 400). **Biến môi trường cần đặt trên Railway: `FRONTEND_URL=https://crm.vextech.vn`.** |
| D-089 | VXNQR yêu cầu giữ HTTP status/lý do cụ thể của Google Sheets trong `sheet_error` và `problems`, phân biệt 403 thiếu quyền, 404 không tìm thấy file và 429 quota. Trong cùng lượt `reconcile-month`, dùng chung metadata/dữ liệu cần đọc của từng workbook, tránh GET lặp theo khách, và thêm retry/backoff ngắn cho 429. Cache chỉ có hiệu lực trong lượt đó, không dùng dữ liệu/lỗi cũ qua lượt sau; không thay công thức, quyền truy cập, mapping, ghi Sheet hoặc sổ tài chính. |

## Đã duyệt — 2026-12-06: Bỏ qua khách chưa có Sheet khi gửi báo cáo ngày

| Mã | Quyết định |
|---|---|
| D-086 | VXNQR yêu cầu danh sách đủ điều kiện và cron báo cáo chi tiêu ngày chỉ nhận khách có Telegram hợp lệ **và** đã có nguồn Sheet. Theo renderer hiện có, nguồn là `public_sheet_url`/`sheet_url` riêng hoặc liên kết Customer–tab đang active của nguồn Sheets mà báo cáo đang dùng; `internal_sheet_url` đơn lẻ không phải nguồn renderer đọc. Khách chưa có nguồn bị bỏ qua trước khi đọc/gửi, không tạo outbox/audit gửi hoặc cảnh báo thiếu link; UI không liệt kê/đếm khách này và bỏ nhãn cảnh báo đỏ. Khách có link nhưng lỗi đọc/quyền Sheet vẫn giữ xử lý cũ. Không thay luồng `daily-broadcast` thông báo/chúc mừng, không coi thiếu Sheet là chứng minh số tiền chi tiêu bằng 0, không thay dữ liệu tài chính hay gửi tin thật khi kiểm thử. |

## Đã duyệt — 2026-12-06: Gửi ngay tin khách hàng trên /telegram

| Mã | Quyết định |
|---|---|
| D-085 | VXNQR yêu cầu thêm nút **Gửi ngay** cạnh **Xem trước** ở form gửi tin khách hàng `/telegram`, cho cả Báo cáo ngày, Nhắc nạp tiền và Tin nhắn văn bản. Gửi ngay gọi thẳng `/telegram/customer-messages/send`, server tự render từ nguồn chuẩn; xem trước vẫn tùy chọn và xác nhận bản xem trước vẫn kiểm tra digest. Nút gửi kiểm tra khách có liên kết Telegram, nội dung văn bản hợp lệ và khóa chống bấm đúp; mọi kết quả gửi làm mới lịch sử. Giữ nguyên quyền `can_send_telegram`, phạm vi khách (403), chat ID lấy từ DB và từ chối payload `chat_id`, cooldown 60 giây theo khách + loại tin, audit/CSV. Không thay công thức tài chính hoặc tự gửi tin thật khi kiểm thử. |

## Đã duyệt — 2026-10-26 (khởi tạo dự án)

| # | Quyết định |
|---|---|
| D-001 | Stack: frontend Next.js + React; backend Python FastAPI; database PostgreSQL; automation Cron/Cloud Scheduler |
| D-002 | Đang quản lý 31 khách hàng; 1 khách dùng nhiều ad account; account bị hạn chế và thay thế thường xuyên; giữ nguyên lịch sử account/campaign cũ |
| D-003 | Sử dụng nhiều Facebook cá nhân + nhiều Business Manager; khách liên hệ qua Telegram |
| D-004 | Dữ liệu chi tiêu/công nợ hiện quản lý bằng Google Sheets; giữ nguyên cấu trúc + công thức bảng đang vận hành |
| D-005 | Thanh toán: USDT TRC20 vào một ví chung hoặc chuyển khoản ngân hàng |
| D-006 | Tên campaign theo ngày: mã dạng `1025`, `2510` kết hợp tên khách; nhận diện theo Campaign ID + tên + khách + kỳ báo cáo |
| D-007 | Ad account thuộc nhiều múi giờ: UTC+7, UTC-7, UTC+3, UTC+5; truy vấn thời gian phải theo múi giờ account |
| D-008 | Chi tiêu lấy là tổng tích lũy từ khi campaign bắt đầu; không cộng trùng; chỉ append snapshot |
| D-009 | Lưu mốc chi tiêu buổi sáng 09:00 giờ Việt Nam; tự cập nhật tổng tích lũy mỗi giờ |
| D-010 | Theo dõi tiền trôi phát sinh sau khi campaign dừng; không xoá lịch sử |
| D-011 | Dữ liệu API lỗi/chưa chắc chắn không ghi đè số đã xác nhận; gắn cờ `UNVERIFIED` |
| D-012 | Quản lý riêng biệt: chi tiêu thực, đối soát theo hợp đồng, phí tài khoản, phí thẻ, lợi nhuận |
| D-013 | Hỗ trợ tỷ giá USDT/VND và tỷ giá thanh toán theo cấu hình |
| D-014 | Hỗ trợ công thức phí 4% và chia chênh lệch 30/70 theo thỏa thuận từng khách **— bị thay thế một phần bởi D-021 và D-022 (2026-10-26)** |
| D-015 | Theo dõi USDT TRC20 trên ví chung; không cộng tiền nạp khi chưa xác định giao dịch thuộc khách nào |
| D-016 | Mọi giao dịch có lịch sử + chống ghi trùng; hành động thanh toán tiền thật yêu cầu phê duyệt + integration có quyền hợp lệ |
| D-017 | Theo dõi công nợ + cảnh báo số dư gần hết |
| D-018 | Hệ thống chạy local (hot reload), có Local/Staging/Production; Staging đọc dữ liệu thật quyền hợp lệ nhưng không ghi bảng thật |
| D-019 | Không lưu secret trong mã nguồn; ưu tiên API chính thức + quyền hợp lệ |
| D-020 | 7 phân hệ: quản lý khách/account, sync campaign & chi tiêu, Google Sheets, USDT/công nợ, Telegram bot, phân tích, dashboard |

## Đã duyệt — 2026-10-26 (cập nhật #2: quy tắc tài chính)

| # | Quyết định |
|---|---|
| D-021 | Phí dịch vụ mặc định **4% cho khách chưa có mức riêng được xác nhận**, tính trên chi tiêu quảng cáo thực tế đã đối soát. D-043 cập nhật cơ sở tiền tệ/cách quy đổi: USD → VND theo kỳ tỷ giá, sau đó áp mức phí đã xác nhận của khách; công thức cũ trong quyết định này không được dùng để bỏ qua tỷ giá USD/VND. Phí là **khoản riêng**, không gộp vào chi tiêu Meta. Mức riêng của khách không bị ghi đè bởi mặc định. |
| D-022 | Chế độ chia lợi nhuận 30/70 là **chế độ đặc biệt, mặc định TẮT**; chỉ bật khi chủ dự án cấu hình cho khách được chọn. Số liệu điều chỉnh được chủ dự án **nhập tay**, lưu bảng riêng có nhật ký + phê duyệt; KHÔNG tự tạo/suy diễn điều chỉnh từ Meta; KHÔNG tự thay đổi chi tiêu thực; KHÔNG áp dụng cho khách thông thường; công thức chia chỉ áp dụng sau khi chủ dự án xác nhận cách tính chính thức |
| D-023 | `Tiền trôi = Chi tiêu hiện tại − Chi tiêu mốc 09:00` (giờ Việt Nam, cùng kỳ đối soát). Tiếp tục sync tích lũy mỗi giờ; mốc 09:00 cố định; chi tiêu hiện tại theo Meta mới nhất; không cộng trùng; phí 4% tính lại trên chi tiêu hiện hành; Meta điều chỉnh muộn → cập nhật khoản tạm tính, giữ lịch sử đã chốt |
| D-024 | Google Sheets: giữ nguyên công thức/cấu trúc đang vận hành; tách biệt chi tiêu thực, phí dịch vụ 4%, số liệu điều chỉnh thủ công, công nợ; không ghi bảng thật khi chưa phê duyệt; thử nghiệm chức năng mới trên bản sao; mỗi cập nhật có lịch sử + chống ghi trùng |
| D-025 | Database phải hỗ trợ **2 chế độ đối soát**: (1) khách thông thường — phí dịch vụ 4% trên chi tiêu thực; (2) khách chế độ điều chỉnh thủ công — số liệu điều chỉnh nhập tay riêng; công thức chia 30/70 chờ xác nhận chính thức |

## Đã duyệt — 2026-10-26 (cập nhật #3: campaign naming + S3 Meta connector + Sheets module đọc)

| # | Quyết định |
|---|---|
| D-026 | Nhận diện campaign (giải quyết Q-001): hỗ trợ **cả hai định dạng mã ngày MMDD và DDMM** trong tên campaign — ví dụ `1025` (MMDD) và `2510` (DDMM) đều tương ứng ngày 25/10. Phải đối chiếu đủ: **tên khách + Ad Account ID + Campaign ID + kỳ báo cáo**. KHÔNG tự ghép campaign khi: trùng tên, sai khách, hoặc không xác định được ngày (mã 4 số có 2 cách đọc hợp lệ và khác nhau → `UNRECOGNIZED` chờ xác nhận). Campaign ID chỉ được lưu gán khách **sau khi xác nhận** đủ các điều kiện trên |
| D-027 | ~~S3 Meta Connector được phê duyệt triển khai...~~ **BỊ THAY THẾ VÀ VÔ HIỆU HÓA BỞI D-065 (2026-11-10)**: Cho phép kết nối đầy đủ API Token + Session Cloud Hub (trích xuất và đồng bộ session cookie, EAAG, EAAB, fb_dtsg từ browser profile VIA được mã hóa Fernet); cho phép toàn bộ Graph API v26.0 và GraphQL read/write mutations; trạng thái campaign/boost có thể cấu hình ACTIVE hoặc PAUSED. |
| D-028 | Google Sheets (giải quyết một phần Q-007): cho phép **xây module đọc + phân tích cấu trúc bảng + cấu hình mapping**; ghi chỉ được kiểm thử trên **bản sao** Google Sheets; **KHÔNG sửa hoặc ghi vào bảng Production**. Cấu trúc thực của bảng hiện hành vẫn chờ xác nhận (Q-007 tiếp tục mở) |

## Đã duyệt — 2026-10-26 (cập nhật #4: Q-013 grace + Telegram admin + S5 dashboard)

| # | Quyết định |
|---|---|
| D-029 | Q-013 ĐÃ DUYỆT: `ADSOS_CHECKPOINT_GRACE_MINUTES = 15`. Checkpoint trong cửa sổ grace phải lưu **thời điểm lấy dữ liệu thực tế** (snapshot_at = giờ fetch thật, không gán cứng 09:00). KHÔNG dùng dữ liệu lấy sau để tạo checkpoint giả 09:00; bỏ lỡ cửa sổ → `MISSED_CHECKPOINT`, không tự tạo checkpoint giả |
| D-030 | S4 được duyệt kèm ràng buộc chống trùng lặp: 09:00 hai job cùng chạy → chạy đúng MỘT lượt fetch Meta (job sau bỏ qua khi checkpoint/sync gần nhất đã hoàn thành); single-flight lock chống chạy đồng thời cùng campaign/kỳ; scheduler 1-instance qua port-lock (nhiều uvicorn worker → chỉ 1 worker chạy scheduler); idempotency job retry giữ nguyên |
| D-031 | Telegram admin module ĐƯỢC DUYỆT: bot token + admin chat id **chỉ qua biến môi trường/Secret Manager**; không hardcode, không log secret, không gửi token vào hội thoại. Nếu Telegram lỗi, kết quả đồng bộ KHÔNG mất — lỗi gửi ghi vào outbox để gửi lại ở lần chạy sau |
| D-032 | S5 Dashboard (Next.js, chạy localhost): màn hình Tổng quan khách hàng, Campaign, Tài khoản, Giám sát hệ thống; dữ liệu lấy từ backend DB, không dùng dữ liệu giả làm dữ liệu thật; giao diện tiếng Việt; không ghi Google Sheets Production; không deploy Production |

## Đã duyệt — 2026-10-26 (cập nhật #5: S6+ kiểm thử cấu trúc Google Sheets thật — chỉ đọc)

| # | Quyết định |
|---|---|
| D-033 | S6+ kiểm thử cấu trúc Google Sheets **CHỈ ĐỌC** (mở rộng D-024/D-028): (1) giữ nguyên toàn bộ dữ liệu + công thức bảng hiện hành; (2) nhập **Spreadsheet URL hoặc ID** từ màn hình quản trị `/sheets`; (3) đọc metadata chi tiết qua `spreadsheets.get` (GET-only): tab, số dòng/cột, **merged cells, công thức, numberFormat, locale, màu nền**; (4) phân tích định dạng số **ưu tiên numberFormat + locale + effectiveValue chuẩn**, KHÔNG chỉ dựa dấu phẩy/chấm — ô dạng text-số mơ hồ (grouping đơn 1 dấu + đuôi 3 chữ số; ngày cả 2 phần ≤12) → **NEEDS_CONFIRMATION (Q-007)**, không tự xác nhận; (5) preview mapping **nguồn→đích** trên màn hình, lưu mapping chỉ sau khi chủ dự án xác nhận (PROPOSED → CONFIRMED, có audit log); (6) đọc bảng thật chỉ khi có access token **chỉ đọc** qua env (`ADSOS_GOOGLE_SHEETS_ACCESS_TOKEN`, scope `sheets.readonly` hoặc service account reader); (7) thứ tự kiểm thử: **bảng khách hàng trước, bảng tổng công ty sau**; (8) KHÔNG ghi gì vào Google Sheets Production — ghi có kiểm soát là giai đoạn riêng cần phê duyệt. Token/credentials không nằm trong mã nguồn, log hay hội thoại (Q-009) |

## Đã duyệt — 2026-10-26 (cập nhật #6: S6+ live read-only với service account)

| # | Quyết định |
|---|---|
| D-034 | S6+ **live read-only ĐƯỢC PHÊ DUYỆT** — tuyệt đối **chưa phê duyệt ghi** vào bảng đang vận hành: (1) connector bổ sung xác thực **Google service account (google-auth)**: scope cố định `https://www.googleapis.com/auth/spreadsheets.readonly`, service account được share bảng với quyền **Viewer**; access token do google-auth quản lý và **tự làm mới ~1h/lần**; vẫn hỗ trợ access token tĩnh qua env cho test nhanh; (2) key JSON service account nằm **NGOÀI repo**, trỏ qua env (`ADSOS_GOOGLE_SERVICE_ACCOUNT_FILE` hoặc `ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON`, fallback chuẩn `GOOGLE_APPLICATION_CREDENTIALS`); không hardcode, không log, không commit credentials; (3) KHÔNG tạo endpoint cập nhật/xoá/thay đổi dữ liệu Google Sheets thật; (4) thứ tự kiểm thử giữ nguyên: bảng khách hàng trước, bảng tổng công ty sau — chủ dự án tự cấu hình quyền + nhập URL ở `/sheets`, mapping cần chủ dự án xác nhận từng sheet; (5) KHÔNG dùng dữ liệu giả báo cáo là đã kết nối thật — mock luôn được gắn nhãn rõ; giữ nguyên mọi quy tắc đối soát đã duyệt (D-008/D-009/D-021/D-022/D-023/D-026) |

## Đã duyệt — 2026-10-27 (cập nhật #7: Q-007 chuyển luồng Meta Campaign nghiêm ngặt + đối chiếu)

| # | Quyết định |
|---|---|
| D-035 | **KHÔNG tính chi tiêu dựa đơn thuần trên Ad Account ID + ngày Meta.** Quy trình bắt buộc theo trình tự: (1) khách hàng → ngày báo cáo → ad accounts thuộc khách trong kỳ đó (khóa: ngày + customer + ad account); (2) campaign của các accounts theo chuẩn mã ngày cả 2 dạng MMDD/DDMM (D-026) + tên khách + ngày báo cáo; (3) Campaign ID phải đúng định dạng (nếu entry không hợp lệ → không giữ/c xác nhận, cần ID đầy đủ); (4) tính chi tiêu giai đoạn đó theo từng customer/ad account/ngày báo cáo riêng — KHÔNG gộp trừ; (5) checkpoint điển hình 09:00 (grace 15' D-029) + sync hằng giờ — giao cuối ngày có thể lặp nhiều lần trong 1 ngày → tính tiền trôi = chênh lệch cột Trôi (KHÔNG tính trùng); (6) copie Sheets đối chiếu bằng Meta API nhưng đối chiếu MAPPING CONFIRMED (Q-007) mới đối chiếu, chưa đủ → NEEDS_CONFIRMATION. File workbook sẽ theo đúng cấu trúc tổng + tab khách (điều nhất cố: TỔNG T10 là bảng tông, sheet nhóm riêng cha của tổng: `SUMMARY` + `TEMPLATE` + `UNCLASSIFIED` (tab ALL / OLD) — KHÔNG tự đồng bộ dòng khách từ 3 tab này |
| D-036 | Q-007 chuyển luồng nghiêm ngặt. Chi tiêu Sheets phải so khớp theo CẶP (campaign khi được xác nhận giữa Sheets + Meta campaign đối chiếu: id khách + ngày + account + khoản Phí/Tổng/NS nhận riêng của bảng khách hàng như sau; nếu chưa khớp → NEEDS_CONFIRMATION— không tự tính tỷ giá. **الات đối chiếu mapping Q-007 đã CONFIRMED** mới chạy báo cáo so với DB; báo cáo chỉ đối chiếu chi tiêu ngày (max snapshot tích lũy cum(ngày) − cum(ngày trước), snapshot VERIFIED — D-008/D-011); sheet VND vs Meta USD → NEEDS_CONFIRMATION (chờ tỷ giá Q-005, không tự đổi tiền). Mọi báo cáo chỉ đọc — KHÔNG ghi/ngoài Sheets/DB |
| D-037 | Mapping Q-007 phải chủ dự án xác nhận rõ từng tab: bảng khách + 1 ngày khách (fusion all) — mapping được tự động + là 4 loại tab khách; mục 4: 5 tabs riêng tổng (T forms và T10 tổng + tab MẪU: TỔNG tổng). Phí theo khách: từng tab có công thức riêng (vd LUNA 5%) — mặc định giữ 4% D-021; chủ dự án xác nhận fee rate từng khách trước khi dùng cho tính tiền tự động; chưa xác nhận → ghi chú `fee_confirmed=False`, không tự tính fee |
| D-038 | **Sửa D-036 — cùng ngày duyệt (2026-10-27): KHÔNG dùng `cum(day) − cum(day−1)` theo ngày Meta làm cơ sở đối soát mặc định.** Chi tiêu đối chiếu = **tổng tích lũy từ khi campaign bắt đầu đến thời điểm kiểm tra** (snapshot VERIFIED mới nhất, D-008). Đối chiếu theo **Customer ID + Business Report Date + Ad Account ID**; ngày nghiệp vụ xác định bằng **mã ngày trong tên campaign (MMDD/DDMM, D-026)** khớp ngày trên Sheets — KHÔNG dùng ngày Meta làm căn cứ duy nhất. Nhiều campaign CONFIRMED cùng account + cùng ngày nghiệp vụ → cộng tổng tích lũy, mỗi Campaign ID đếm một lần; Campaign UNRECOGNIZED không vào đối soát. Tolerance cấu hình **theo đơn vị tiền** (`ADSOS_COMPARE_TOLERANCE_USD` = 0.01; `ADSOS_COMPARE_TOLERANCE_VND` = 1 đ). Checkpoint 9h nguyên tắc giữ nguyên (D-009/D-023/D-029); drift = Latest − Checkpoint; Meta lỗi không thay số đã xác nhận; checkpoint bỏ lỡ không giả lập. Chế độ 30/70 không ảnh hưởng chi tiêu thực (D-022) |

## Đã duyệt — 2026-10-27 (cập nhật #8: phiên #15 — hoàn thiện live comparison)

| # | Quyết định |
|---|---|
| D-039 | Hoàn thiện nhận diện + đối soát trước khi CONFIRM mapping (chi chỉ đạo chủ dự án phiên #15): (1) mã ngày campaign hỗ trợ **4 dạng**: `1025` (MMDD), `2510` (DDMM), `10/25` (MM/DD), `25/10` (DD/MM); KHÔNG nhận số 4 chữ số nằm giữa chuỗi số khác (mã TK/KH 6 chữ số, 2/2 có số liền kề); tên mơ hồ → không tự xác nhận; Campaign ID chỉ lưu gán khách sau khi xác minh đủ (đã duyệt; mặc định chỉ đối soát `recognition_status=CONFIRMED`). (2) Đối soát bắt buộc theo **Customer ID + Ad Account ID + Campaign ID + Business Report Date**; account từng chuyển giao giữa các khách / campaign cùng account+ngày thuộc nhiều khách → `NEEDS_CONFIRMATION`, KHÔNG tự gán số tiền khi thiếu căn cứ kỳ sử dụng; account REPLACED vẫn theo dõi campaign cũ. (3) Tiền tệ: **USD ↔ USD so trực tiếp, VND ↔ VND chỉ khi Meta cũng VND (hiện Meta là USD → luôn cần tỷ giá duyệt)**; GBP/EUR nhận diện riêng (`£`/`€`) — KHÔNG mặc định USD/VND; chỉ quy đổi khi đơn vị khác và có tỷ giá đã duyệt; giữ nguyên công thức Sheets; fee mặc định 4%, khách khác chỉ khi chủ dự án duyệt. (4) Mapping: cùng ID tài khoản xuất hiện nhiều lần trong cùng ngày nghiệp vụ mà chưa rõ quy tắc phân bổ → `NEEDS_CONFIRMATION`; KHÔNG tự chuyển mapping sang CONFIRMED khi còn xung đột. (5) **Live comparison chỉ chạy khi đủ: mapping CONFIRMED + campaign CONFIRMED + Customer/Account ID hợp lệ + dữ liệu Meta VERIFIED + tỷ giá duyệt (nếu cần quy đổi); chưa có Meta Access Token hợp lệ → báo `NO_LIVE_META_DATA`, KHÔNG dùng mock/dữ liệu cũ trong DB để khẳng định MATCH.** (6) Serial ngày Google Sheets: origin 1899-12-30, `46296` = 01/10/2026, `46320` = 25/10/2026, `46321` = 26/10/2026 — không lệch một ngày; test chống lệch ngày bắt buộc |

## Đã duyệt — 2026-10-27 (cập nhật #9: phiên #16 — S16 Meta Live Integration đọc-only)

| # | Quyết định |
|---|---|
| D-040 | S16 Meta Live Read-only ĐƯỢC PHÊ DUYỆT CHUẨN BỊ (đối chiếu với Google Sheets thật, ưu tiên JOKER): (1) **KHÔNG tiếp tục phụ thuộc Marketing API v21.0 đã hết hỗ trợ** — connector mặc định **v26.0**, configur qua env `ADSOS_META_API_VERSION` (thay đổi khi Meta cập nhật; tham số khởi tạo vẫn thắng env); (2) **Access token chỉ qua biến môi trường** (`ADSOS_META_ACCESS_TOKEN` / `ADSOS_META_TOKEN_MAP` theo BM/ad account) — KHÔNG dán token vào hội thoại, KHÔNG lấy từ cookie/phiên Facebook, không log/commit token; **KHÔNG tự chuyển live→mock khi lỗi** (MetaAuthError → giữ nguyên live, báo lỗi); chỉ GET, không tạo/sửa quảng cáo; `GET /api/v1/meta-sync/check` kiểm tra token hiệu lực + quyền `ads_read` + account truy cập được (mock → 400, không fallback); (3) **Không dùng snapshot Mock trong kết quả Live**: dữ liệu chỉ VERIFIED khi lấy từ Meta thật; mapping phải chủ dự án CONFIRM; chưa đủ điều → NO_LIVE_META_DATA / NEEDS_MAPPING / NEEDS_CONFIRMATION, KHÔNG báo MATCH giả; (4) Regex nhận diện campaign dùng \d{4} mờ 4 dạng (D-026/D-039); (?![0-9/]) địa chỉ biên số; Campaign ID unique, mỗi campaign chỉ đếm một lần; test chống lệch serial Sheets 46321 = 26/10; (5) đánh dấu checkpoint 09:00 PKT riêng khỏi Latest Spend; drift không cộng trùng; (6) số 3-5 campaign COMFIRMED đối chiếu từng dòng (Campaign ID, ngày nghiệp vụ, tiền tệ, chi tiêu tích lũy, chênh lệch); không deploy Production |

> Cập nhật bởi D-063 và D-065: D-027, D-040, D-063 và D-064 đã bị thay thế và vô hiệu hóa bởi D-065. Cho phép trích xuất session cookies, EAAG, EAAB, fb_dtsg (mã hóa Fernet) và thực hiện đầy đủ read/write mutations.

## Đã duyệt — 2026-10-27 (cập nhật #10: phiên #17 — báo cáo + đối chiếu thủ công không cần Meta token)

| # | Quyết định |
|---|---|
| D-041 | Đối chiếu thủ công ĐƯỢC DUYỆT — hoạt động KHÔNG cần Meta token, dùng khi pipeline Meta chưa có token hoặc campaign chỉ kiểm bằng mắt trong Ads Manager: (1) bảng `manual_reviews` unique `(customer_id, ad_account_meta_id, campaign_meta_id, business_date)` — idempotent + audit log, chỉ đổi trạng thái KHÔNG xoá lịch sử; (2) `MANUAL_REVIEWED` = chủ dự án nhập **số quan sát tay** (tổng tích lũy Ads Manager) → so với baseline Sheets → `MATCH`/`DIFF` theo tolerance theo đơn vị tiền (D-038); `VISUALLY_REVIEWED` = chỉ kiểm bằng mắt KHÔNG nhập số → `VISUAL_ONLY`, **KHÔNG được tự coi là MATCH**; không có giá trị Sheets → `NEEDS_SHEET_BASELINE` (chỉ tổng quan sát); (3) snapshot `META_API_VERIFIED` từ Meta **không bao giờ bị đổi nhãn** bởi review; review KHÔNG cộng trùng vào tổng billing; (4) bộ máy báo cáo dùng chung Manual + Meta (daily/KPI/customer) — dữ liệu thiếu → `None` + "CHƯA ĐỦ DỮ LIỆU" (KHÔNG 0 giả), phân biệt TẠM TÍNH/ĐÃ CHỐT; fee theo `customer.fee_rate` (D-021, khoản riêng); USDT giữ đơn vị riêng KHÔNG cộng VND; công nợ ≠ profit ≠ cash flow; profit tạm tính = fee − account costs, KHÔNG tự thêm nguồn chi phí; (5) không ghi Google Sheets, không auto-confirm mapping/fee/tỷ giá; không deploy Production |

## Đã duyệt — 2026-10-27 (cập nhật #11: phiên #17.1 — nghiệm thu + sửa lỗi F1–F6)

| # | Quyết định |
|---|---|
| D-042 | S17.1 nghiệm thu đối chiếu thủ công + báo cáo: (1) **Lịch sử quan sát append-only** — bảng `manual_review_observations`: mỗi lần kiểm tra hợp lệ = 1 dòng; `idempotency_key` UNIQUE (retry cùng request → trả kết quả cũ, không ghi thêm; không có key → suy ra từ nội dung hash); có `observed_at` (thời điểm quan sát THỰC TẾ, không phải lúc ghi) + `recorded_at`; quan sát đến muộn (`observed_at` < hiện hành) vẫn lưu lịch sử nhưng **KHÔNG ghi đè** hiện hành; ghi observation + update hiện hành trong 1 transaction; quan sát tay KHÔNG BAO GIỜ thành checkpoint 09:00 hay nhãn `META_API_VERIFIED`; nhiều lần nhập cùng campaign KHÔNG cộng dồn thành tổng mới (tổng nhóm luôn tính lại từ từng dòng hiện hành). (2) **MATCH/DIFF kết luận ở mức Customer + Account + Business Date + Currency**: điều kiện — mapping CONFIRMED (baseline không phải preview) + baseline hợp lệ + đúng khách/account/ngày + người dùng xác nhận đã đủ tập campaign (`campaign_set_complete`) + cùng currency (USD/VND có tolerance theo D-038; GBP/EUR thiếu tỷ giá duyệt → `NEEDS_CONFIRMATION`) + không xung đột phân bổ tài khoản; thiếu bất kỳ điều kiện nào → `INCOMPLETE` / `NEEDS_CONFIRMATION` / `NEEDS_SHEET_BASELINE`, KHÔNG tự phán; tổng tích lũy các campaign (mỗi Campaign ID 1 lần) so với baseline account+ngày tính MỘT lần (không cộng theo campaign). (3) **Báo cáo không trộn tiền tệ**: USD/VND/GBP/EUR/USDT KHÔNG cộng chéo; nhóm theo currency (`*_by_currency`); phí dịch vụ tính riêng từng currency (khách VND vẫn vào doanh thu phí theo đơn vị VND); không quy đổi khi thiếu tỷ giá duyệt (Q-005); profit tạm tính chỉ tính phần USD đã có nguồn; KPI gắn `company_data_state` (MỘT PHẦN / ĐẦY ĐỦ / CHƯA ĐỦ DỮ LIỆU) + `coverage` — mock mode/không đủ khách có dữ liệu → KHÔNG được gọi ĐẦY ĐỦ. (4) **Sheets preview**: đọc Sheets không cần Meta Token; mapping chưa CONFIRMED → preview, `sheet_baseline_confirmed=False` → verdict `NEEDS_CONFIRMATION` (không chốt baseline); `NO_LIVE_META_DATA` KHÔNG chặn đối chiếu thủ công. (5) UI `/reviews`: badge trạng thái baseline (CHỐT/PREVIEW), checkbox xác nhận đủ tập campaign, xem lịch sử quan sát từng review; UI `/reports` + `/customers/[id]` hiển thị tiền theo đơn vị riêng |

## Đã duyệt — 2026-10-27 (cập nhật #12: ngân sách VND, phân bổ khoản nhận và bàn giao TKQC)

| # | Quyết định |
|---|---|
| D-043 | Ngân sách quảng cáo khách theo dõi bằng VND. Tách hai tỷ giá độc lập: USDT/VND nhận tiền và USD/VND tính chi tiêu; tỷ giá có ngày hiệu lực, không hồi tố, mỗi phát sinh lưu tỷ giá áp dụng. Khoản USDT ghi có ngân sách = phần USDT phân bổ ngân sách × tỷ giá nhận USDT/VND. Chi tiêu TKQC: USD × tỷ giá USD/VND theo kỳ → chi tiêu VND; phí = chi tiêu VND × mức phí đã xác nhận trong hồ sơ khách; tổng trừ ngân sách = chi tiêu VND + phí. Mức mặc định 4% D-021 vẫn dùng khi khách chưa có mức riêng; không ghi cứng đè mức đã xác nhận riêng. Số dư có thể âm; tách số dư thanh toán khỏi khả năng chi Meta sau phí, không làm mất giá trị/currency nguồn. Công thức phân tách lifetime spend giữa các kỳ tỷ giá chưa được duyệt (Q-014); D-021 được điều chỉnh cơ sở quy đổi từ quyết định này, không bị xóa lịch sử. |
| D-044 | Một khoản nhận USDT có thể được chia thành `AD_BUDGET`, `PRE_HANDOFF_AD_DEBT`, `AD_ACCOUNT_FUNDS` và `UNALLOCATED`. Lưu giao dịch nhận và từng phân bổ riêng; tổng phân bổ không vượt tiền thực nhận; phần chưa phân bổ không ghi có ngân sách. Lưu bằng chứng, thời điểm, người xác nhận, lịch sử điều chỉnh và khóa chống trùng. Luồng thủ công được hỗ trợ, không phụ thuộc Telegram. |
| D-045 | Mỗi lần cấp TKQC ghi khách, ID TKQC, currency, BM, thời điểm bàn giao, dư nợ trước bàn giao, khoản USDT chốt thu hộ dư nợ, tiền TKQC USDT và trạng thái/số còn phải thu theo từng khoản. Dư nợ trước bàn giao do khách chịu; dư nợ bàn giao và tiền TKQC không chịu phí dịch vụ quảng cáo và không vào ngân sách chạy. Bảng giá 0–1 triệu: 25 USDT; 1–2 triệu: 20 USDT; 2–3 triệu: 15 USDT là mức tham khảo do người vận hành chọn/nhập, không tự suy diễn tại biên hoặc trên 3 triệu (Q-015). Ví dụ 2.590.000 VND tại 25.900 VND/USDT → thu hộ 100 USDT + tiền TKQC 15 USDT = phải thu 115 USDT, không ghi vào ngân sách. Giá TKQC USD/USDT chỉ áp dụng nghiệp vụ báo giá này. Giữ lịch sử bàn giao; không tính trùng dư nợ với lifetime spend trước bàn giao; tách giá thu khách khỏi chi phí mua thực tế, không kết luận lợi nhuận khi thiếu cost. |

## Đã xác nhận phạm vi hẹp — 2026-10-28

| # | Xác nhận |
|---|---|
| D-046 | Xác nhận phạm vi hẹp cho preview tab `JOKER`: (1) `JOKER!J1` là ngân sách còn lại chuyển từ tháng trước, tức số dư đầu kỳ VND; không phân loại là tiền nạp mới, doanh thu hoặc lợi nhuận. UI đọc giá trị hiện hành trực tiếp từ Sheets, hiển thị một lần ở cấp khách/kỳ, không lặp theo ngày, TKQC hoặc dòng nhận tiền và không tự tính lại hoặc làm tròn số dư cuối kỳ từ công thức nguồn. Chỉ ô tổng hợp `TỔNG T10!C2` khi công thức trực tiếp tham chiếu `JOKER!J1` được gắn cùng ý nghĩa. (2) Cột D của JOKER hiện không có dữ liệu nghiệp vụ và chưa có mục đích sử dụng; bỏ qua, không coi là trường thiếu. Không suy rộng hai xác nhận này sang tab khác; chúng không xác nhận mapping tổng thể, không đổi trạng thái Q-007 và không cho phép lưu mapping CONFIRMED hay ghi dữ liệu tài chính vào DB. |
| D-047 | Chủ dự án xác nhận mapping báo cáo nguồn Sheets cho các tab khách có cấu trúc phù hợp: `J1` số dư đầu kỳ VND, `K1` ngân sách nạp trong kỳ VND, `F1` chi tiêu VND, `G1` phí VND, `H1` tổng chi tiêu gồm phí VND, `L1` số dư hiện tại VND; khoản USDT từ cột J phần chi tiết, loại tổng/trùng. `L1` và tỷ giá tại L của dòng chi tiết khác vai trò. Lợi nhuận **theo quy ước báo cáo Sheets** bằng `G1`, không phải lợi nhuận ròng và không cộng thêm vào phí; không thay `profit_provisional`/`profit_final` của báo cáo hệ thống. Số nguồn giữ nguyên, hiển thị VND nguyên theo ROUND_HALF_UP; tab ẩn không đọc ô. Xác nhận này không duyệt các mapping khác, không cho phép ghi Sheets hoặc sổ. Chi phí TKQC và trạng thái sự cố nhập thủ công; tỷ lệ sự cố chưa chốt tử số, chủ dự án cho biết mẫu số là toàn bộ TKQC được giao và thời điểm tính là hiện tại. |
| D-048 | Chủ dự án cho phép lưu cấu hình nguồn Sheets theo tháng, phiên bản mapping, snapshot báo cáo chỉ đọc và lịch sử đồng bộ trong DB nội bộ; tự đồng bộ mỗi 15 phút khi backend chạy và cập nhật thủ công. Chốt kỳ là thao tác chủ động chọn snapshot, kể cả bản PARTIAL chỉ sau khi người vận hành xem và xác nhận giới hạn. Bản chốt bất biến; đối chiếu `L1` bản chốt kỳ trước với `J1` kỳ mới chỉ theo định danh khách được liên kết xác nhận và tolerance VND hiện có. Không tự chuyển số dư, không ghi Sheets, tạo giao dịch hay ghi sổ ngân sách từ snapshot. |
| D-049 | Đối với bốn tab JACK, VKL, SONA, VIKTOR của nguồn Sheets hiện hành, chủ dự án xác nhận mapping chuẩn D-047, bao gồm `J1` là ngân sách kỳ trước, `J3` là tiêu đề USDT và `J4:J` là khoản nhận USDT. Header `J3` trống không bác bỏ mapping đã xác nhận; tiêu đề hoặc dữ liệu mâu thuẫn vẫn cần cảnh báo. VKL, SONA, VIKTOR được xác nhận chưa hoạt động **riêng kỳ 2026-10**; vẫn giữ ngân sách nguồn, tiếp tục đọc dữ liệu mới và cảnh báo khi có bằng chứng có thể mâu thuẫn. Không suy rộng xác nhận sang nguồn/tab khác hoặc kỳ sau. |
| D-050 | Chủ dự án yêu cầu tổng báo cáo Sheets theo khách của cùng nguồn/kỳ/snapshot: cộng chính xác J1/K1/F1/G1/H1/L1 riêng từng chỉ tiêu, giữ số âm và độ phủ; USDT hợp lệ tách riêng, không cộng trùng hoặc tự gán kỳ cho khoản chưa rõ ngày. JACK dòng 6/9 và VIKTOR dòng 6 được xác nhận là vùng phân cách cho nguồn kỳ hiện tại, nhưng nội dung có ID, tiền hoặc nghiệp vụ phải được giữ và cảnh báo khi xung đột; không áp dụng quy tắc số dòng hoặc màu cho nguồn khác. Bảng chi tiêu TKQC giữ từng dòng nguồn và tiền tệ gốc, chi phí/trạng thái thủ công không biến thành lịch sử ngày hoặc cộng lặp. |
| D-051 | Chủ dự án làm rõ phần phân cách D-050 thuộc **vùng A**, không phải toàn bộ dòng. A:H là chi tiết TKQC, I theo mapping tỷ giá chi tiêu hiện hữu; J:L độc lập là USDT, giá trị VND và tỷ giá nhận. Có dữ liệu J:L cùng hàng không phải xung đột phân cách và không bị loại; dữ liệu TKQC thực vẫn được xử lý. JACK J6/J9 giữ nguyên, không suy ngày hoặc kỳ từ phân cách; ghi chú VIKTOR M6 xử lý riêng, không mặc định là lỗi tài chính. Không suy ngày nhận từ ngày TKQC trước/sau, không áp quy tắc số dòng hay màu toàn cục; chưa đủ căn cứ kỳ thì giữ riêng và không tự cộng vào tổng kỳ. |
| D-052 | Chủ dự án yêu cầu tổng Sheets ở tab Tổng trang khách hàng và tổng hợp năm từ đúng một bản mỗi tháng: bản chốt nếu có (kể cả bản chốt của nguồn đã được thay), nếu không là bản hiện hành tạm tính của nguồn hoạt động. Cộng riêng phát sinh K1/F1/G1/H1 và USDT đủ căn cứ kỳ; không cộng số dư qua các tháng, số dư đầu năm lấy J1 tháng 1, cuối năm lấy L1 tháng 12, nếu chưa có tháng 12 chỉ ghi số dư đến kỳ dữ liệu mới nhất. Tháng hoặc khách thiếu không xem là 0; hiển thị độ phủ. Không ghép khách xuyên tháng khi chưa liên kết ID xác nhận, không ghi Sheets hay tạo giao dịch. |
| D-053 | Chủ dự án xác nhận tiếp tục dùng số nguồn Sheets làm nguồn có thẩm quyền cho số dư báo cáo; giao dịch nội bộ chỉ dùng để đối chiếu, không cộng thêm vào K1/L1. Xác nhận này không tự bật phân bổ hay ghi sổ, không cho phép ghi Sheets hoặc tạo giao dịch; việc chuyển nguồn trong tương lai cần quyết định và đối chiếu riêng. |
| D-054 | Chủ dự án chọn chuyển cùng TKQC giữa khách chỉ có hiệu lực tại thời điểm xác nhận thao tác; không ghi lùi hoặc hẹn chuyển trong tương lai. Lưu và giữ lịch sử phân công, không thay đổi campaign đã xác nhận trước đó. |

## NEEDS_CONFIRMATION — đang chờ

### Phạm vi triển khai được yêu cầu ngày 2026-10-30

| # | Quyết định |
|---|---|
| D-057 | Chủ dự án yêu cầu đặc cách TKQC theo từng tài khoản (mặc định tắt); giám sát trạng thái/nợ, cảnh báo Telegram và khóa khẩn cấp qua `/khoatkn`/UI; sổ trả trước và khấu trừ có lịch sử. Cho phép triển khai mã nguồn, kiểm thử và vòng migration trên SQLite local có sao lưu; chưa thực thi giao dịch thật hoặc deploy production. Giữ công thức D-043, nguồn số dư báo cáo D-053 và các câu hỏi nghiệp vụ chưa được giải quyết. |

| # | Câu hỏi bổ sung | Ảnh hưởng | Trạng thái |
|---|---|---|---|
| Q-021 | Cơ sở và lịch tính phí thuê; mốc “chạy chiến dịch thành công” dùng để tính phí; xử lý điều chỉnh/hoàn tác khoản đã trừ. Yêu cầu tự động hóa chưa cung cấp số tiền hoặc công thức mới. | Không tự khấu trừ từ ngân sách ngày hoặc toàn bộ lifetime spend. Hiện chỉ thực thi đề nghị đã duyệt, khớp khoản nguồn FINAL bằng VND. | NEEDS_CONFIRMATION |

| # | Câu hỏi | Ảnh hưởng | Trạng thái |
|---|---|---|---|
| Q-001 | ~~Định dạng mã ngày của từng khách~~ **ĐÃ DUYỆT: hỗ trợ cả MMDD và DDMM (`1025` MMDD và `2510` DDMM đều = 25/10), đối chiếu đủ tên khách + Ad Account ID + Campaign ID + kỳ báo cáo (D-026)** | Parser nhận diện campaign | giải quyết (D-026) |
| Q-002 | ~~Tiền trôi: công thức tính chính xác~~ **ĐÃ DUYỆT: Tiền trôi = Chi tiêu hiện tại − Chi tiêu mốc 09:00 (D-023)**; campaign dừng vẫn tiếp tục poll theo D-010 | Job tiền trôi | giải quyết (D-023) |
| Q-003 | ~~Phí 4% tính trên gì~~ **ĐÃ DUYỆT: 4% trên chi tiêu thực tế từ Meta Ads đã đối soát, tính lại trên chi tiêu hiện hành (D-021)** | Config tài chính | giải quyết (D-021) |
| Q-004 | Công thức chia lợi nhuận 30/70 chính thức: "chênh lệch" giữa cái gì? Ai nhận 70? (cơ chế lưu/duyệt điều chỉnh đã duyệt tại D-022; chủ dự án tái khẳng định: KHÔNG tự triển khai công thức chia khi chưa duyệt) | Công thức chia, chỉ áp dụng sau xác nhận | đang chờ |
| Q-005 | Nguồn/loại bằng chứng cho tỷ giá USDT/VND nhận tiền và USD/VND tính chi tiêu; ai chọn/xác nhận nguồn theo từng giao dịch/kỳ. Việc nhập thủ công và tách hai loại tỷ giá đã duyệt tại D-043. | Quy đổi nhận tiền và chi tiêu sang ngân sách VND | đang chờ |
| Q-006 | Giao dịch USDT: số confirm tối thiểu? Cách match khách (bot khai báo? memo? số tiền unique?) | Pool UNMATCHED | đang chờ |
| Q-007 | Cấu trúc Google Sheets hiện hành: URL, tên sheet, các cột, công thức nào chỉ đọc không ghi. **ĐÃ DUYỆT một phần (D-028, D-033): được phép xây module đọc + phân tích cấu trúc + mapping (kể cả metadata chi tiết); ghi chỉ test trên bản sao, KHÔNG ghi/sửa bảng Production — cấu trúc bảng thực tế vẫn chờ chủ dự án cung cấp URL + cấp quyền đọc để chạy phân tích thật** | Sheets connector + đối soát | một phần (D-028/D-033) |
| Q-008 | Ngưỡng cảnh báo số dư gần hết theo từng khách | Alert Telegram/dashboard | đang chờ |
| Q-009 | Quyền truy cập: Meta system user/app chuẩn bị? Service account Google (email, scope)? Token Telegram? | Setup connectors | đang chờ |
| Q-010 | "Kỳ báo cáo" định nghĩa: theo ngày Việt Nam hay theo ngày account (múi giờ)? | Đối soát kỳ | đang chờ |
| Q-011 | Git flow chuẩn: branch/PR/release (chưa xác nhận nhóm làm) | Quy trình commit | đang chờ |
| Q-012 | Thời điểm mở dashboard cho khách (V1 chỉ nội bộ?) | Phân hệ 7 | đang chờ |
| Q-013 | ~~Cửa sổ grace cho checkpoint 09:00~~ **ĐÃ DUYỆT (D-029): `ADSOS_CHECKPOINT_GRACE_MINUTES = 15`; checkpoint lưu thời điểm fetch thực tế; quá cửa sổ → MISSED_CHECKPOINT, không giả snapshot** | Job checkpoint S4 | giải quyết (D-029) |
| Q-014 | Cách phân tách lifetime spend Meta thành phần chi tiêu theo từng ngày/kỳ hiệu lực USD/VND; cách xử lý snapshot hồi tố/điều chỉnh muộn và mốc thời gian/múi giờ hiệu lực. Không dùng toàn bộ lifetime spend nhân tỷ giá mới khi chưa có quy tắc này. | Tính chi tiêu VND, phí và số trừ ngân sách đúng kỳ | đang chờ |
| Q-015 | Quy tắc chọn giá TKQC tại biên 1/2 triệu VND và khi dư nợ trên 3 triệu; hiện giá chỉ là tham khảo và người vận hành nhập/chọn thủ công. | Tự động gợi ý/áp giá khi bàn giao | đang chờ |
| Q-016 | Xác minh API Meta và quyền thực tế hỗ trợ các trường Ads Check Pro cần hiển thị; phân biệt owner BM, shared BM, quyền account Facebook, khách gán nội bộ và trạng thái cấp quyền thực tế. | Read-only Ads Check Pro trước khi cam kết tính năng | đang chờ |
| Q-017 | Định nghĩa sự cố và mẫu số/tập account trong tỷ lệ account gặp sự cố; tiêu chí đủ dữ liệu và thời điểm chốt báo cáo tháng. | Báo cáo khách/tháng và chất lượng vận hành | đang chờ |
| Q-018 | Quy trình điều chỉnh/thu hồi phân bổ, hoàn tiền, giao dịch thiếu hoặc bị đảo; không sửa/xóa lịch sử tài chính trực tiếp. | Sổ nhận tiền và phân bổ audit được | đang chờ |
| Q-019 | Cách xác thực và quyền API khả dụng cho đúng sản phẩm/tài khoản PingPong, Payoneer và các nền tảng dự kiến; nền tảng chưa kiểm chứng phải hiển thị chưa hỗ trợ. | Tab cấu hình kết nối và đồng bộ | đang chờ |
| Q-020 | Bố cục phân cách đã được làm rõ tại D-051; vẫn chưa có căn cứ xác định ngày/kỳ của JACK!J6/J9 hoặc ý nghĩa chi tiết ghi chú VIKTOR!M6. Giữ giá trị và ghi chú, không tự phân bổ hay diễn giải. | Ngày/kỳ nhận USDT và nội dung ghi chú | đang chờ |

## Quy trình cập nhật

1. Chủ dự án trả lời một câu hỏi trong bảng NEEDS_CONFIRMATION → khi được xác nhận rõ ràng, agent chuyển nội dung sang bảng **Đã duyệt** (mục mới, ghi ngày).
2. Nếu quyết định mới thay đổi quyết định cũ → ghi quyết định mới, giữ quyết định cũ với ghi chú "bị thay đổi bởi D-xxx".
3. Agent không tự nghĩ thêm quy tắc kinh doanh; phát hiện quy tắc chưa ghi → thêm câu hỏi mới vào NEEDS_CONFIRMATION.


## D-056 — Kết nối tài khoản sàn chỉ đọc
Chủ dự án yêu cầu trang kết nối Binance trước, mở rộng OKX/MEXC sau. Triển khai theo docs/BINANCE_CONNECTION.md: credentials mã hóa phía backend, master key ngoài repo qua env; xác thực quản trị local; Spot/Funding riêng; không giao dịch hoặc tự đối soát Sheets. Cấu hình ví TRC20 hiện tại là địa chỉ nạp Binance, không đại diện số dư tài khoản sàn. OKX/MEXC chưa triển khai. Không coi việc hoàn thiện mã là đã nghiệm thu live bằng khóa thật.

## Đã duyệt — 2026-11-03: nguồn tổng công ty theo dòng Tổng động

| # | Quyết định |
|---|---|
| D-058 | Chủ dự án xác nhận tổng công ty lấy trực tiếp từ dòng Tổng trên tab tổng của kỳ: B = tiền đã bank trong tháng VND, C = số dư tháng trước VND, D = chi tiêu quảng cáo tháng VND, E = phí khách hàng theo nguồn, F = tổng chi tiêu gồm phí theo nguồn, G = số tiền còn lại của toàn bộ khách hàng. Dòng Tổng có thể chuyển từ 35 sang 30/40 hoặc hàng khác khi số khách thay đổi; nhận diện theo nhãn Tổng và cấu trúc header B:G, không cố định số hàng. Cập nhật cơ sở tổng công ty tại D-050/D-052; tổng tab khách giữ riêng để đối chiếu chênh lệch. Đọc số nguồn, không tự tính lại phí 4%, không sửa công thức/ghi Sheets; USDT giữ riêng theo quy tắc hiện hữu. Không tìm thấy hoặc có nhiều dòng Tổng phù hợp thì cần xác nhận, không suy số hoặc thay bằng 0. |

## Đã duyệt — 2026-11-03: dữ liệu kiểm tra theo ngày

| # | Quyết định |
|---|---|
| D-059 | Chủ dự án yêu cầu sửa Daily Profit Inspector theo dữ liệu ngày thực: ngày chưa nhập không tự lấy snapshot tài khoản hoặc chia tổng tháng để bù; khi Sheet có dữ liệu đúng ngày, cập nhật chi tiêu/phí và thống kê tương ứng. Phí dùng giá trị nguồn theo ngày, không tự áp 4% khi thiếu phí nguồn; đây là phí dịch vụ theo quy ước Sheets, không phải lợi nhuận ròng. Giữ quy tắc chi tiêu tích lũy/không cộng snapshot D-008/D-038 và phí riêng D-021. |

## Đã duyệt — 2026-11-03: chọn bộ API PingPong

| # | Quyết định |
|---|---|
| D-060 | Chủ dự án xác nhận API PingPong đang dùng là **Issuing 2.7.1 (thẻ VCC)** theo developer.pingpongx.com/apiDocs/main. Triển khai connector theo đúng bộ này cho luồng đọc số dư và danh sách thẻ; không suy sang Currentz/Flowmore/Checkout. Không cho phép giao dịch/tạo thẻ hoặc ghi dữ liệu tiền thật. Xác nhận này không chứng minh quyền của khóa, whitelist IP hoặc kết nối live đã thành công. |

## Đã duyệt — 2026-11-07: giao diện quản trị AdsOS

| # | Quyết định |
|---|---|
| D-061 | Chủ dự án yêu cầu refactor UX/UI apps/web theo SaaS Admin, tám nhóm điều hướng AdsOS, sáng/tối, responsive, filter/phân trang/CSV/copy/modal/thông báo và biểu đồ từ API hiện hữu. Giữ FastAPI + Next.js, toàn bộ nghiệp vụ quảng cáo, mức phí mặc định 4% và mức riêng của khách; cho phép form tạo/sửa thông tin khách và cấu hình phí theo khách có validation/audit. Yêu cầu không cho phép tạo dữ liệu bán lẻ, giao dịch tiền thật, ghi Sheets production, suy số thực thu hoặc triển khai công thức tài chính chưa duyệt. Q-005/Q-014/Q-017 và các câu hỏi nguồn dữ liệu khác vẫn giữ trạng thái hiện hành. |

## Đã duyệt — 2026-11-09: ánh xạ tài khoản BM và dư nợ Meta đã gán

| # | Quyết định |
|---|---|
| D-062 | Chủ dự án yêu cầu mọi tài khoản quảng cáo thuộc `owned_ad_accounts` hoặc `client_ad_accounts` phải được liên kết với BM cha trong dữ liệu đồng bộ, kể cả tài khoản đã xuất hiện qua VIA hay `/me/adaccounts`. Trên trang `/accounts`, chỉ tổng hợp `balance` của tài khoản đã gán khách hàng (`customer_id` khác rỗng), giữ VND và USD thành hai tổng riêng; không quy đổi hoặc cộng chéo tiền tệ. Đây là chỉ số hiển thị từ số dư Meta hiện có, không tạo giao dịch hay công thức đối soát mới. |

## ~~Đã duyệt — 2026-11-10: xác thực VIA bằng Meta OAuth 2.0 chính thức~~ (BỊ THAY THẾ BỞI D-065)

| # | Quyết định |
|---|---|
| D-063 | Chủ dự án yêu cầu cấp quyền VIA qua OAuth 2.0 chính thức của Meta, đổi authorization code thành long-lived token và lưu mã hóa phía backend. Quyết định này mở ngoại lệ hẹp cho quy tắc “token chỉ qua env” của D-040 đối với token OAuth riêng từng VIA; token connector chung và token map vẫn qua env. Luồng OAuth phải ký và giới hạn thời gian `state`, đối chiếu `/me` với UID VIA trước khi lưu, giữ App Secret ngoài frontend/log và chỉ xin quyền đọc tối thiểu (`ads_read`, `business_management`, `pages_show_list`). Không dùng cookie, DOM/CDP, headless browser, không tự gia hạn token và không cho phép thao tác ghi Meta; lỗi hoặc người dùng từ chối phải giữ nguyên token cũ. |

## ~~Đã duyệt — 2026-11-10: hàng đợi lệnh campaign qua Chrome Extension~~ (BỊ THAY THẾ BỞI D-065)

| # | Quyết định |
|---|---|
| D-064 | Chủ dự án yêu cầu mọi thao tác tạo hoặc đổi trạng thái campaign phải được backend ghi vào `remote_via_commands`; backend không gọi Meta write API và không được giả lập kết quả thành công. Chrome Extension là thành phần duy nhất nhận lệnh, gọi Graph API v26 và báo kết quả. Campaign mới bắt buộc tạo ở trạng thái `PAUSED`. Lệnh Telegram `/setcamp` chỉ được xếp sau khi `telegram_chat_id` liên kết khách hàng và TKQC thuộc đúng khách; Extension Client Key có `client_id` chỉ được nhận/báo cáo lệnh của khách đó. |

## Đã duyệt — 2026-11-27: Turso/libSQL cho production và kiến trúc deploy Vercel

| # | Quyết định |
|---|---|
| D-066 | Chủ dự án chọn **Turso (libSQL, họ SQLite)** làm database production qua `ADSOS_DATABASE_URL=sqlite+libsql://...` (driver `sqlalchemy-libsql`), nới quy tắc "production bắt buộc Postgres" trong AGENTS.md/PROJECT_ARCHITECTURE §5 — Postgres vẫn được hỗ trợ. Lý do: quy mô một người vận hành/31 khách phù hợp mô hình đơn-writer của libSQL, và trùng khớp baseline test SQLite hiện có. Ràng buộc giữ nguyên: tiền bằng `Decimal`/`ROUND_HALF_UP`, append-only + unique key chống ghi trùng, migration reversible phải chạy thử trên một DB Turso riêng trước khi áp production. Kiến trúc deploy: **frontend Next.js trên Vercel**, **backend FastAPI trên server riêng (vextech)** vì cần tiến trình thường trực cho APScheduler/WebSocket (không chạy được trên serverless), **DB Turso**. OAuth redirect URI dùng domain backend HTTPS thật; `ADSOS_EXCHANGE_UI_ORIGINS` thêm domain frontend. Chưa bật ghi tiền thật (`ADSOS_META_WRITES_ENABLED=0`, `customer_sheets_writes_enabled` tắt) cho tới khi các câu hỏi nghiệp vụ còn treo được chốt; giai đoạn đầu chạy `APP_ENV=staging`. |

## Đã duyệt — 2026-11-28: đổi DB production Turso → Railway Postgres

| # | Quyết định |
|---|---|
| D-067 | Chủ dự án chuyển DB production từ **Turso/libSQL (D-066)** sang **PostgreSQL trên Railway** (plugin Postgres cùng project). Lý do: driver `sqlalchemy-libsql` thiếu ổn định và khó vận hành trên Railway (token không tới driver, builder Railpack vs Dockerfile); `psycopg` + Postgres là đường chuẩn, ổn định. D-066 (Turso) bị thay thế cho production; code vẫn giữ nhánh libsql dự phòng. `db.py` tự chuẩn hóa `postgres://`/`postgresql://` → `postgresql+psycopg://`. Dockerfile cài `requirements-postgres.txt`. Giữ nguyên các ràng buộc tài chính và `APP_ENV=staging` + chưa ghi tiền thật tới khi chốt nghiệp vụ. |

## Đã duyệt — 2026-11-29: cấu hình tích hợp nhập trên web (ngoại lệ secrets qua env)

| # | Quyết định |
|---|---|
| D-068 | Chủ dự án yêu cầu cấu hình tích hợp **ngay trên web** thay vì đặt từng biến môi trường. OWNER đăng nhập nhập Facebook App (ID/Secret/Redirect URI), Google Sheets (Service Account JSON + Spreadsheet), ví TRON, Gemini API Key, chế độ chạy server của ví/sàn tại Cài đặt → Tích hợp. Giá trị lưu bảng `app_settings`, **mã hóa Fernet** bằng `ADSOS_EXCHANGE_MASTER_KEY`; API không bao giờ trả lại bí mật (chỉ trạng thái, 4 ký tự cuối, email service account); mỗi lần đổi ghi `staff_audit_logs` (chỉ tên khóa). Giá trị trong DB ưu tiên hơn biến môi trường; xóa → quay về env. Ngoại lệ của quy tắc "secrets chỉ qua env" giống ngoại lệ khóa sàn (BINANCE_CONNECTION). **Vẫn bắt buộc env:** `ADSOS_DATABASE_URL`, `ADSOS_EXCHANGE_MASTER_KEY`, `ADSOS_STAFF_AUTH_SECRET`, `APP_ENV`, `ADSOS_DEFAULT_OWNER_PASSWORD` (cần có trước khi hệ thống chạy). **Không đưa vào form:** `ADSOS_META_WRITES_ENABLED` và `ADSOS_CUSTOMER_SHEETS_WRITES_ENABLED` — bật ghi thật lên Meta/Google Sheets phải là quyết định riêng qua approval flow, không qua form. Telegram giữ form riêng (đã mã hóa trong DB từ trước). |

## Đã duyệt — 2026-11-29: xác thực khách hàng qua Telegram

| # | Quyết định |
|---|---|
| D-069 | Admin lưu Chat ID cá nhân và username Telegram hiện tại trong hồ sơ khách hàng. Bot chỉ xác thực khách qua tin nhắn riêng khi ID người gửi và username cùng khớp một hồ sơ đang hoạt động. So khớp username không phân biệt hoa thường và chấp nhận hồ sơ có tiền tố `@`. Mỗi Chat ID liên kết tối đa một khách đang hoạt động. Bot không tự điền các trường liên kết từ tin nhắn. `/tk` chỉ trả TKQC đang gán cho khách đã xác thực. |

## Đã duyệt — 2026-11-30: phát hành mặc định qua PR

| Mã | Quyết định |
|---|---|
| D-070 | Chủ dự án duyệt tự động commit, push, merge PR và deploy cho phiên hiện tại và các phiên triển khai mã sau này trong Ads-Business-OS. Quy trình tại `AGENTS.md` giữ các bước kiểm thử, Vercel Preview, pilot staging, sao lưu trước production và xác minh triển khai. Tác vụ ghi Meta/Sheets, giao dịch và thay đổi dữ liệu thật vẫn theo phê duyệt riêng hiện hành. |

## Đã duyệt — 2026-12-03: quy trình Share TKQC cho khách qua BM

| Mã | Quyết định |
|---|---|
| D-071 | Chủ dự án yêu cầu bổ sung Email BM song song Partner BM ID: lưu lịch sử, mời EMPLOYEE nếu chưa có người/lời mời, kiểm tra Accept mỗi hai phút và hết hạn sau 72 giờ. Chỉ tự gán TKQC cho khách trong CRM sau khi Meta xác nhận cấp quyền; tái sử dụng quy tắc phí tháng hiện hành khi chưa có phí riêng. Có kiểm tra/thu hồi và thông báo Telegram cô lập theo khách. Giữ nguyên manual Token, API/TOKEN toggle, Extension và Access Tier. Phê duyệt triển khai mã không tự bật cờ ghi Meta/Sheets hay cho phép gửi lời mời thật khi kiểm thử. |

## Đã duyệt — 2026-12-03: giới hạn ghi Meta bằng allowlist

| Mã | Quyết định |
|---|---|
| D-072 | Chủ dự án yêu cầu guard môi trường/cờ ghi dùng chung cho PR #45, PR #47, Spend Cap cũ, batch ghi và metaOs edit. `ADSOS_META_WRITE_ALLOWLIST_IDS` rỗng giữ hành vi cũ; có ID chỉ cho ghi khi TKQC hoặc BM đích khớp, chuẩn hóa ID số bỏ act_. ID khác trả 403, worker không thực hiện yêu cầu ngoài phạm vi. Giữ Token/Extension backup, Decimal/ROUND_HALF_UP và VND offset 1. Không tự bật cờ ghi thật khi triển khai mã. |

## Đã duyệt — 2026-12-03: Share Email BM từ nhóm khách qua Admin/Leader

| Mã | Quyết định |
|---|---|
| D-073 | Chủ dự án yêu cầu bot tiếp nhận email/ID TKQC trong nhóm map duy nhất một khách active, chỉ giữ tài khoản hợp lệ đang gán đúng khách, lưu đề xuất chờ duyệt và gửi thẻ Admin 1-click. Xác nhận bổ sung: Leader phải có hồ sơ nhân viên CRM active liên kết tài khoản vận hành active, phụ trách đúng Team với quyền quản lý toàn Team; OWNER/ADMIN duyệt toàn bộ. Không dùng danh sách Leader đối tác gửi bill làm quyền duyệt. Callback xác thực from.id, chống bấm đúp, gọi service Email BM PR #47 và tuân thủ guard PR #48; không bật ghi thật khi deploy hoặc gửi lời mời thật trong kiểm thử. Giữ Token/Extension backup và ID hiển thị số thuần. |

## Đã duyệt — 2026-12-03: pre-check Share BM chỉ cảnh báo trạng thái/quyền

| Mã | Quyết định |
|---|---|
| D-074 | Chủ dự án yêu cầu trên nền PR #51: TKQC thuộc owned_ad_accounts hoặc client_ad_accounts của BM nguồn vẫn được gửi lệnh share khi Meta thiếu user_tasks/MANAGE hoặc account_status khác 1 (kể cả Cần thanh toán/DIE). Những trường này chỉ là metadata/cảnh báo; Meta quyết định quyền khi thực thi. Giữ quan hệ client/BM quản lý, owner_bm_id tách riêng. OAuth bị từ chối quyền được dùng Token dự phòng hoặc trả tùy chọn Extension backup kèm lỗi gốc. Không tự bật ghi thật, không đổi guard môi trường/allowlist hoặc quy tắc phân công khách trong CRM. |

## Đã duyệt — 2026-12-03: nhiều khách nhận quyền Meta trên cùng TKQC

| Mã | Quyết định |
|---|---|
| D-075 | Chủ dự án yêu cầu cho phép cùng TKQC share cho nhiều khách/email/Partner BM, bỏ giữ chỗ độc quyền theo ad_account_id. Chỉ chống trùng cặp TKQC + email/Partner BM cùng loại đang PENDING_ACCEPT còn hạn 72h (và bảo vệ lượt đang xử lý); trạng thái hoàn tất/lỗi/hết hạn được tạo yêu cầu mới, giữ lịch sử. Share thành công trên TKQC đã có customer_id hoặc assignment hiện hành chỉ cấp quyền Meta và lưu lịch sử, không thay chủ công nợ, phí hoặc assignment; chuyển chủ dùng thao tác CRM riêng có xác nhận. TKQC chưa có cả chủ lẫn assignment giữ tự gán sau khi Meta xác nhận theo D-071. Telegram báo cấp quyền truy cập, không suy quyền truy cập là quyền sở hữu công nợ. Không bật ghi thật hoặc thay đổi dữ liệu production khi kiểm thử. |

## Đã duyệt — 2026-12-04: Staff Dashboard dùng chung giao diện Admin

| Mã | Quyết định |
|---|---|
| D-076 | Chủ dự án yêu cầu tiếp tục nhánh codex/staff-dashboard-rbac từ main 2bda3ee: Staff dùng chung UI /dashboard của Admin, dữ liệu giới hạn theo Team/Customer được giao, backend và middleware trả 403 cho tuyến ngoài quyền, không trả raw Meta Token và hoàn thiện quản lý nhân viên tại /staff. Sau khi test liên quan và build đạt, commit, merge main và push origin/main trực tiếp theo yêu cầu phiên này. Không tự bật ghi Meta/Sheets hoặc thay dữ liệu production khi kiểm thử. |

## Đã duyệt — 2026-12-04: Đồng bộ hồ sơ CRM và tài khoản nhân viên

| Mã | Quyết định |
|---|---|
| D-077 | Chủ dự án yêu cầu liên kết hồ sơ CRM hiện có với login để tránh tạo bản ghi rời trùng lặp, kế thừa họ tên/Team/Khách đang quản lý và đồng bộ khách phụ trách khi sửa phân quyền. Các bộ chọn nhiều khách/team dùng danh sách thu gọn có tìm kiếm, chọn tất cả/bỏ chọn; modal tạo/sửa có header/footer cố định, chỉ thân cuộn và chống autofill nhầm. Giữ cấu hình hoa hồng và lịch sử phân công hiện hữu, không tạo công thức tài chính mới hoặc tự sửa dữ liệu production. Chạy test/build rồi commit và push trực tiếp main theo yêu cầu phiên này. |

## Đã duyệt — 2026-12-05: Đồng bộ Telegram từ Tab Nhóm công ty

| Mã | Quyết định |
|---|---|
| D-078 | Chủ dự án yêu cầu giữ 4 API quản lý nhóm, thêm 3 API Admin để xem hàng đợi /unsynced + yêu cầu /myid, nhắc tiếp theo theo đúng cooldown của Bot và duyệt gắn ID chính/liên hệ phụ/bỏ qua. Admin được duyệt thành viên bot đã thấy trên Web; không ghi đè ID chính đang có và không gắn một ID cho hai khách. Dùng chung xử lý với Bot, cập nhật/khóa các thẻ duyệt có lưu vị trí; thay bảng theo dõi cũ bằng bảng nhóm và hàng đợi duyệt, dùng API/auth helper hiện có. Không tự sửa dữ liệu production hoặc gửi Telegram thật khi kiểm thử. |

## Đã duyệt — 2026-12-05: Ngoại lệ backup khi merge PR #56

| Mã | Quyết định |
|---|---|
| D-079 | VXNQR yêu cầu ghi ngoại lệ checklist D-070: "Railway Free/Hobby không hỗ trợ snapshot; migration PR #56 chỉ thêm bảng/cột mới không phá hủy dữ liệu và đã chạy qua grp_admin_20261204 (head) an toàn", rồi merge PR #56 ngay. Miễn bước xác minh backup chỉ cho lần phát hành này; không đổi chính sách backup chung hoặc cho phép ghi dữ liệu thật ngoài phạm vi. Đối chiếu thực tế: PR #56 không thêm revision migration; các revision Telegram hiện có chỉ thêm bảng/cột ở chiều upgrade, head grp_admin_20261204 đã được kiểm chứng bằng DB test trong full suite 1.461 pass, 2 skip, 0 fail. Pilot staging local đã đạt; chưa tạo/xác minh backup production mới do giới hạn gói Railway và SSH chưa kết nối được. |

## Đã duyệt — 2026-12-05: Nhận diện khách Telegram bằng chat_id (nới username)

| Mã | Quyết định |
|---|---|
| D-080 | VXNQR yêu cầu: khách không đặt @username Telegram vẫn phải nhận diện được. `get_verified_customer` đổi từ "bắt buộc khớp CẢ chat_id lẫn username" sang "chat_id là khóa định danh" (Telegram không cho giả mạo id người gửi): chat_id phải khớp đúng MỘT hồ sơ khách đang hoạt động; username chỉ còn dùng để **chống nhầm** — nếu tin kèm username mà username đó thuộc MỘT khách KHÁC thì từ chối. Username vắng/lạ/thuộc chính khách → nhận theo chat_id. Vẫn giữ nguyên các chốt ở `process_update`: chỉ chat riêng, `from.id == chat.id`, và không nhận diện khi chat_id trùng ở nhiều hồ sơ. `match_or_create_customer` kế thừa hành vi này; vẫn KHÔNG nhận diện bằng username đơn lẻ với chat_id lạ (chống dùng username của người khác từ máy lạ). |

## Đã duyệt — 2026-12-06: Năm ô ngân sách và đối soát trên dashboard

| Mã | Quyết định |
|---|---|
| D-087 | VXNQR yêu cầu hàng 5 ô ngay trước Action Queue, thẳng cột với KPI: tổng số dư, tổng chi tiêu báo cáo, Top 3 nợ, Top 3 dư và Top 3 lệch theo trị tuyệt đối (hiển thị dấu Meta − báo cáo). VXNQR chọn **L1 của tháng chứa ngày kết thúc**, có nhãn tháng, và **chỉ khách đang hoạt động như KPI vận hành**. Chi tiêu/lệch phải theo đúng khoảng ngày; tổng tháng không thay thế được chi tiết ngày. Dùng nguồn Sheet/DB và snapshot Meta đã xác minh, Decimal/ROUND_HALF_UP, giữ riêng tiền tệ; chưa có dữ liệu/tỷ giá/ngày thì báo thiếu độ phủ, không bịa 0. Staff chỉ tính các khách từ resolve_staff_scope, lọc trước khi đọc nguồn. Không cộng dồn L1 qua các tháng, không tạo công thức tài chính, ghi Sheet hay thay giao dịch. |

## Đã duyệt — 2026-12-06: Im lặng tuyệt đối trong nhóm Telegram

| Mã | Quyết định |
|---|---|
| D-081 | Trong `chat.type in ("group","supergroup")`, bot TUYỆT ĐỐI không gọi AI Copilot và không gửi tin trả lời cho bất kỳ tin nhắn văn bản/media thông thường nào (không phải lệnh `/...`), áp dụng cho MỌI vai trò (Admin/Staff/Khách), kể cả reply/mention. Chỉ lệnh `/...` hợp lệ theo chế độ nhóm mới được xử lý tiếp (vẫn ẩn lệnh Admin khỏi nhóm); quan sát thụ động (ghi inbox/forward Admin ở chat riêng) được phép, không `sendMessage` vào nhóm. AI Copilot chỉ hoạt động ở chat riêng 1-1. Lý do: trước đây khi nhóm chưa đăng ký Team/Customer (hoặc tin không khớp mẫu bill/hỗ trợ) và người gửi là Staff/Admin, luồng rơi xuống nhánh free-text gọi AIOrchestrator → bot trả lời trong nhóm, spam 429 và lộ thông tin vận hành nội bộ trước mặt khách. |

## Đã duyệt — 2026-12-06: Tự xoá tin nhắc đồng bộ trong nhóm Telegram

| Mã | Quyết định |
|---|---|
| D-082 | VXNQR báo: tin nhắc đồng bộ của bot trong nhóm ("🔔 Chào @..., hệ thống chưa ghi nhận Chat ID...") không tự xoá sau khi khách đã đồng bộ. Nguyên nhân: (1) `AUTO_DELETE_AFTER` cũ là 10 phút, không phải 1 phút; (2) chỉ xoá qua `TelegramGroupMember.reminder_message_id` + mốc `last_reminded_at`, gắn với vòng nhắc và chỉ chạy khi còn `get_config` → tin mồ côi không được quét; (3) không có xoá NGAY khi khách đồng bộ xong ở chat riêng. Sửa dứt điểm: thêm bảng bền vững `telegram_pending_deletions (chat_id, message_id, telegram_user_id, delete_at, reason)` — mỗi tin nhắc nhóm bot gửi được hẹn `delete_at = now + 1 phút`; job `telegram_sync_reminder` (mỗi 1 phút) gọi `delete_due_reminders` KHÔNG điều kiện (kể cả khi hết cấu hình nhóm) nên vẫn quét xoá chắc chắn sau khi Railway restart. Khi khách bấm "Gửi cho Admin" ở chat riêng (`request_sync` thành công) → `delete_user_group_reminders` xoá NGAY các tin nhắc đang chờ của chính user đó. Chỉ lưu và xoá `message_id` do CHÍNH bot gửi → tuyệt đối không đụng tin của khách. Migration `v2a3b4c5d6e7` (down_revision `grp_admin_20261204`) tạo bảng + index, chỉ thêm bảng mới, không phá dữ liệu. |

## Đã duyệt — 2026-12-06: Lọc khách theo trạng thái liên kết Telegram ở /customers

| Mã | Quyết định |
|---|---|
| D-083 | VXNQR yêu cầu lọc khách "chưa/đã liên kết Telegram" ngay trên Web Admin `/customers`. Backend `GET /customers` (dashboard.py) thêm `telegram_linked: bool | None`: `false` chỉ trả khách CHƯA liên kết, `true` chỉ trả khách ĐÃ liên kết, bỏ trống → tất cả như cũ; giữ nguyên RBAC scope (`resolve_staff_scope`) và tham số `month`, mỗi dòng trả thêm cờ `telegram_linked`. "Đã liên kết" = có ÍT NHẤT MỘT `chat_id` (chính hoặc liên hệ phụ hợp lệ), chuẩn hóa qua helper dùng chung `customer_has_telegram_link` (bọc `get_customer_telegram_contacts`); liên hệ phụ chỉ có @username (thiếu chat_id) KHÔNG tính là đã liên kết — nhất quán D-080 (bot chỉ nhắn/nhận diện được bằng chat_id). Frontend `/customers` lọc client-side trên danh sách đã tải (để đếm số mỗi nhóm theo ô tìm kiếm hiện tại): segmented 3 lựa chọn Tất cả/Chưa liên kết/Đã liên kết kèm số đếm, đổi lọc reset về trang 1, kết hợp với tìm kiếm sẵn có; dòng/thẻ khách chưa liên kết hiện badge `⚠ Chưa liên kết` bấm mở Sửa để gán Chat ID. |
| D-088 | VXNQR báo cột "CHI TIÊU BÁO CÁO" không cập nhật khi bấm "Đối soát tháng đang chọn" (vd MESSI #17 giữ 0 đ). Nguyên nhân (đọc code): `POST /customers/reconcile-month` (dashboard.py) nuốt lỗi — chỉ đếm `matched/mismatch/no_data` rồi vứt bỏ `sheet_error` của từng khách; `reconcile_customer_sheet_vs_meta` bắt exception khi đọc Google Sheet (thiếu tab tháng khớp tên khách, Service Account thiếu quyền, sai cột chi tiêu) và trả `discrepancy_status="NO_DATA"` với chi tiêu = 0 nhưng `sheet_error` không được lưu cache (`save_cache`) cũng không lộ qua `GET /customers`; toast frontend chỉ in matched/mismatch. KHÔNG có lọc bỏ khách `TKQC=0`/`Chưa đặt giờ` — endpoint đối soát mọi khách `is_active`. Sửa: (1) endpoint trả mảng `problems[{customer_id,name,status,sheet_source,reason}]`, phân loại lý do (lỗi đọc Sheet thực tế / không tìm thấy tab tháng khớp tên khách hoặc thiếu cột chi tiêu / chưa gắn link Sheet). (2) `reconcile_customer_sheet_vs_meta` lưu `sheet_error` vào cache; `GET /customers` lộ `sheet_error` từng dòng. (3) `/customers/page.tsx` hiện bảng lý do (admin) sau khi đối soát + toast báo số khách lỗi. Giữ nguyên read-only Staff (D-084). |
| D-084 | VXNQR yêu cầu mở trang `/customers` cho Staff (chỉ xem đúng khách được phân công, ẩn thao tác Admin). Kiểm chứng: backend `GET /customers` và `GET /dashboard/accounts` đã lọc sẵn theo `resolve_staff_scope` và nằm trong allowlist của `authorize_staff_route`; mọi thao tác quản trị đã 403 sẵn qua `require_local_admin_or_owner` (tạo/sửa/xóa khách, đối soát tháng, đồng bộ Sheet nội bộ, gán TKQC) và qua default-deny của `authorize_staff_route` (định tuyến BM `/customers|/clients/bm-options`, tổng tài chính `/sheets/sources/year-summary`, kể cả `customer_id` ngoài phạm vi). ⇒ KHÔNG đổi backend, chỉ bổ sung test. Frontend: (1) `rbac.ts` `canAccessPath` cho phép CHÍNH XÁC `pathname === "/customers"` với Staff (KHÔNG mở `/customers/finance` hay `/customers/{id}` — vẫn admin-only) ⇒ mục "Khách hàng" hiện trên sidebar và route guard không còn đá Staff về `/dashboard`. (2) `/customers/page.tsx` nhận biết `isAdmin` qua `readStoredAuthUser()`; Staff ở chế độ CHỈ XEM: ẩn `+ Thêm khách hàng`, `Sửa`/`Xóa`, `Phê duyệt lịch`, checkbox chọn + thanh phí hàng loạt, `↻ Đối soát tháng`, `↻ Tự đồng bộ Link Sheet Nội bộ`, `Tổng tài chính ↗`, `Định tuyến BM`, link Sheet `Nội bộ` (giữ `Khách xem`); tên khách và pill đối soát thành text thường (không dẫn vào trang chi tiết admin-only); badge `⚠ Chưa liên kết` thành nhãn tĩnh. KPI "TKQC đã gán" + cột TKQC của Staff đếm từ `/dashboard/accounts` (đã lọc scope) thay vì adscheck (admin-only); lỗi 403 của adscheck/BM/VIA từ provider được lọc khỏi thông báo cho Staff. Mở cho MỌI Staff đang hoạt động (nhất quán `/dashboard` là màn mặc định), không thêm cờ quyền riêng. |
