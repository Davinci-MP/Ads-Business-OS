// Chuyển `detail` của FastAPI thành câu tiếng Việt. Không bao giờ đưa `input` người dùng gửi vào thông báo.
const FIELD_LABELS = {
  username: "Tên đăng nhập", password: "Mật khẩu", full_name: "Họ tên", email: "Email", name: "Tên",
  text: "Nội dung tin nhắn", customer_id: "Khách hàng", commission_rate: "Tỷ lệ hoa hồng",
  report_date: "Ngày báo cáo", assigned_customer_ids: "Khách hàng phụ trách", team_ids: "Team", role: "Vai trò",
};
const USERNAME_RULE = "chỉ gồm chữ không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang (không có khoảng trắng)";
export const USERNAME_PATTERN = /^[A-Za-z0-9_.-]+$/;

/** Thông báo cho ô Tên đăng nhập; chuỗi rỗng nếu hợp lệ hoặc chưa nhập. */
export function usernameProblem(value) {
  if (!value) return "";
  if (!USERNAME_PATTERN.test(value)) return `Tên đăng nhập ${USERNAME_RULE}.`;
  if (value.length < 3) return "Tên đăng nhập cần ít nhất 3 ký tự.";
  return value.length > 120 ? "Tên đăng nhập tối đa 120 ký tự." : "";
}

function problem(item, field) {
  const ctx = item.ctx || {};
  switch (item.type) {
    case "missing": return "bắt buộc nhập";
    case "string_too_short": return `cần ít nhất ${ctx.min_length} ký tự`;
    case "string_too_long": return `tối đa ${ctx.max_length} ký tự`;
    case "string_pattern_mismatch": return field === "username" ? USERNAME_RULE : "sai định dạng";
    case "int_parsing": case "float_parsing": case "decimal_parsing": return "phải là số";
    case "greater_than": return `phải lớn hơn ${ctx.gt}`;
    case "greater_than_equal": return `không được nhỏ hơn ${ctx.ge}`;
    case "less_than_equal": return `không được lớn hơn ${ctx.le}`;
    case "literal_error": return "không nằm trong các lựa chọn cho phép";
    case "extra_forbidden": return "không được phép gửi";
    default: {
      // Chỉ giữ câu do máy chủ viết bằng tiếng Việt (value_error tự định nghĩa).
      const msg = typeof item.msg === "string" ? item.msg.replace(/^Value error, /, "") : "";
      return item.type === "value_error" && /[à-ỹđ]/iu.test(msg) ? msg : "không hợp lệ";
    }
  }
}

/** Trả về null nếu không trích được lỗi theo từng ô. */
export function formatValidationDetail(detail) {
  if (!Array.isArray(detail)) return null;
  const lines = detail.slice(0, 5).flatMap((item) => {
    if (!item || typeof item !== "object" || !Array.isArray(item.loc) || typeof item.type !== "string") return [];
    const parts = item.loc.slice(1);
    const field = String(parts.find((part) => typeof part === "string") ?? "");
    return [`${FIELD_LABELS[field] || field || "Dữ liệu gửi lên"}: ${problem(item, field)}`];
  });
  return lines.length ? lines.join(" · ") : null;
}

export function formatApiError(status, body) {
  const detail = body && typeof body === "object" ? body.detail : null;
  if (typeof detail === "string" && detail.trim()) return detail;
  const validation = formatValidationDetail(detail);
  if (validation) return validation;
  for (const key of ["error", "message"]) {
    if (detail && typeof detail === "object" && typeof detail[key] === "string") return detail[key];
  }
  return status === 422 ? "Thông tin nhập chưa hợp lệ." : `Yêu cầu thất bại (HTTP ${status}).`;
}
