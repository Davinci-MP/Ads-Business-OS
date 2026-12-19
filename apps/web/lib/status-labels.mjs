/** Bảng nhãn trạng thái tiếng Việt DUY NHẤT (DESIGN.md §7.7). Mã gốc luôn giữ trong `code` để đặt vào `title`. Chỉ trình bày. */
export const TONES = ["success", "warning", "danger", "info", "neutral"];

const STATUS = {
  // thành công
  SUCCESS: ["Thành công", "success"], ACTIVE: ["Hoạt động", "success"], CONFIRMED: ["Đã xác nhận", "success"],
  SOURCE_ROWS_CLASSIFIED: ["Đã phân loại", "success"], VALID: ["Hợp lệ", "success"], READY: ["Sẵn sàng", "success"],
  PAID: ["Đã thanh toán", "success"], LIVE: ["Sống", "success"], DONE: ["Hoàn tất", "success"],
  // cảnh báo
  CONFIRMED_PARTIAL: ["Xác nhận một phần", "warning"], NEEDS_REVIEW: ["Cần kiểm tra", "warning"], NEEDS_CONFIRMATION: ["Cần xác nhận", "warning"],
  PARTIAL: ["Một phần", "warning"], PENDING: ["Chờ xử lý", "warning"], UNPAID: ["Chưa thanh toán", "warning"],
  REPLACED: ["Đã thay thế", "warning"], UNRECOGNIZED: ["Cần kiểm tra", "warning"], UNVERIFIED: ["Chưa xác minh", "warning"],
  // nguy hiểm
  SOURCE_ERROR: ["Lỗi nguồn", "danger"], STRUCTURE_ERROR: ["Lỗi cấu trúc", "danger"], FAILED: ["Thất bại", "danger"], ERROR: ["Lỗi", "danger"],
  RESTRICTED: ["Bị hạn chế", "danger"], DEAD: ["Ngừng dùng", "danger"], DIE: ["Chết", "danger"],
  // thông tin
  RUNNING: ["Đang chạy", "info"], NEW: ["Mới", "info"], SYNCING: ["Đang đồng bộ", "info"],
  // trung tính
  PAUSED: ["Tạm dừng", "neutral"], ENDED: ["Đã kết thúc", "neutral"], UNASSIGNED: ["Chưa gắn khách", "neutral"], NO_DATA: ["Chưa có dữ liệu", "neutral"],
};

/** Mã thô → { label tiếng Việt, tone, code gốc }. Mã lạ: hiện nguyên văn, sắc thái cảnh báo (mã chứa ERROR/FAIL → "Lỗi"/danger). */
export function statusInfo(code) {
  const raw = String(code ?? "").trim();
  if (!raw) return { label: "Chưa rõ", tone: "neutral", code: "" };
  const hit = STATUS[raw.toUpperCase()];
  if (hit) return { label: hit[0], tone: hit[1], code: raw };
  const bad = /ERROR|FAIL/i.test(raw);
  return { label: bad ? "Lỗi" : raw, tone: bad ? "danger" : "warning", code: raw };
}

export const KNOWN_STATUS_CODES = Object.keys(STATUS);
