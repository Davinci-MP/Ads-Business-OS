# Thử ghi đồng bộ Sheet khách → Sheet nội bộ trên bản sao (D-133)

Script `apps/api/scripts/sheet_sync_copy_test.py` dùng đúng writer của ứng dụng để ghi vào **bản sao** Sheet nội bộ, rồi tự so ảnh trước và sau.

- Dùng SQLite tạm cho mọi dữ liệu thử. DB của ứng dụng chỉ được mở khi có `--credentials-from-app-settings`, ở chế độ chỉ đọc, và chỉ lấy một dòng khóa Service Account. Không cần bật `ADSOS_INTERNAL_SHEET_SYNC_WRITES_ENABLED` trên máy chủ.
- Mặc định chỉ xem trước. Chỉ `--apply` mới ghi, và chỉ ghi được vào ID bản sao.
- `--deny-sheet-id` (bắt buộc) là Sheet nội bộ thật. Trùng ID với bản sao thì dừng với mã 3 trước khi đọc bất cứ gì. `ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID` nếu có cũng bị cấm ghi.
- Sheet khách chỉ được đọc.

## Chuẩn bị

1. Deploy bản có script này (script nằm trong image `api`).
2. Service Account có quyền **Người chỉnh sửa** trên bản sao và quyền **Người xem** trên Sheet khách của các tab cần thử.
3. Lấy link Sheet khách của từng tab trong trang khách hàng.

## Chạy trên máy chủ

Trong thư mục `infra/server`. Bước 1, xem trước (thay ba phần viết hoa):

```bash
docker compose exec api python -m scripts.sheet_sync_copy_test \
  --copy-sheet-id 'ID_BẢN_SAO' \
  --deny-sheet-id 'ID_SHEET_NỘI_BỘ_THẬT' \
  --from 2026-12-20 --to 2026-12-27 \
  --tab 'SAGA=LINK_SHEET_KHÁCH_SAGA' \
  --tab 'BOWL=LINK_SHEET_KHÁCH_BOWL' \
  --tab 'NIKA=LINK_SHEET_KHÁCH_NIKA' \
  --include-unticked \
  --credentials-from-app-settings
```

Bước 2: danh sách `[x]` đúng ý thì chạy lại nguyên lệnh đó, thêm `--apply`.

`--include-unticked` chọn cả dòng "Lệch số tiền" và khách theo dõi Chênh. Bỏ cờ này thì chỉ thử các dòng "Thêm mới" được tích sẵn.

### Service Account lấy từ đâu

- `--credentials-from-app-settings`: khóa đã lưu ở Cài đặt → Tích hợp. Script giải mã bằng `ADSOS_EXCHANGE_MASTER_KEY` có sẵn trong container, giữ trong bộ nhớ của tiến trình, không in ra và không ghi thành tệp. Khi có cờ này, `ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON`/`_FILE` trong env bị bỏ qua.
- Không có cờ: dùng hai biến env đó như ứng dụng.

Chốt `--deny-sheet-id` luôn được kiểm tra trước khi mở DB.

## Đọc kết quả

Dòng `ADD` có `[ ]` kèm "Sheet nội bộ có dòng không có trên Sheet khách" là dòng bị chặn: ID TK hai bên có thể đang lệch. Sửa Sheet cho khớp rồi chạy lại, script không thêm hàng cho ngày đó.

Mỗi tab in `ĐẠT` hoặc `SAI` kèm tọa độ cho 7 mục: công thức `G:H`; `F = E×I` của dòng USD; cột từ `J` trở đi (PEDRI, LOCK, TOMMY, HUNTER chỉ đọc tới `L`, các tab khác tới `P`); dòng `A:I` đã có; vùng gộp ô; màu dòng phân cách; ô lỗi mới phát sinh. Cuối cùng script quét lại, các dòng vừa ghi phải khớp Sheet khách.

| Mã thoát | Ý nghĩa |
|---|---|
| 0 | Đạt |
| 1 | Có mục SAI, hoặc Google từ chối/không rõ kết quả: chưa bật ghi thật |
| 2 | Không có dòng nào để ghi, chưa kiểm tra được gì |
| 3 | Bị chốt an toàn chặn, sai tham số, hoặc không đọc được Sheet |

Muốn thử lại từ đầu: khôi phục bản sao bằng Lịch sử phiên bản của Google Sheets. Kết quả in ra có số tiền của khách, không gửi ra ngoài.
