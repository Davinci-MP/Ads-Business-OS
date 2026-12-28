import { formatBalanceVnd } from "./vnd.mjs";

type Tone = "success" | "warning" | "danger" | "info" | "neutral";

export type DailyCheckRow = {
  customer_id: number;
  name: string;
  sheet_status: "OK" | "NO_SHEET" | "NO_MONTH_TAB" | "READ_ERROR" | "STRUCTURE_ERROR";
  yesterday_row_missing: boolean;
  yesterday_spend: string | null;
  currency: string;
  yesterday_totals: Record<string, string>;
  balance: string | null;
  balance_currency: string;
  already_sent_today: boolean;
  matches_filter: boolean;
  will_send: boolean;
  /** D-132: đủ điều kiện nhận tin nhưng nghi thiếu dòng hôm qua nên bot giữ lại chờ nhập. */
  held_for_input?: boolean;
  error_detail: string | null;
  /** D-132: đối chiếu nội bộ khi Sheet thiếu dòng hôm qua; chỉ là nhãn, không có số tiền. */
  missing_input_check?: "POSSIBLE_MISSING_INPUT" | "NO_SPEND" | "UNKNOWN" | null;
};

export type DailyCheckResult = {
  report_date: string;
  spend_date: string;
  checked_at: string;
  counts: { total: number; with_spend: number; zero_spend: number; already_sent: number; pending_send: number; resendable: number; issues: number; possible_missing_input?: number };
  customers: DailyCheckRow[];
};

export type DailyResendResult = DailyCheckResult & {
  sent: number;
  skipped: number;
  errors: number;
  delivery_failed: number;
  admin_summary: "SENT" | "QUEUED" | "NO_ADMIN" | "EMPTY";
};

export function moneyText(value: string | null, currency: string): string {
  if (value === null) return "—";
  if (currency === "VND") return `${formatBalanceVnd(value)} đ`;
  return `${Number(value).toLocaleString("vi-VN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency}`;
}

/** Nhiều tiền tệ thì liệt kê riêng, không cộng chéo. */
export function spendText(row: DailyCheckRow): string {
  const totals = Object.entries(row.yesterday_totals);
  return totals.length > 1 ? totals.map(([code, value]) => moneyText(value, code)).join(" · ") : moneyText(row.yesterday_spend, row.currency);
}

export function statusLabel(row: DailyCheckRow): { text: string; tone: Tone } {
  switch (row.sheet_status) {
    case "NO_SHEET": return { text: "Chưa gắn Sheet", tone: "warning" };
    case "NO_MONTH_TAB": return { text: "Thiếu tab tháng", tone: "danger" };
    case "READ_ERROR": return { text: "Lỗi đọc Sheet", tone: "danger" };
    case "STRUCTURE_ERROR": return { text: "Lỗi cấu trúc Sheet", tone: "danger" };
    default:
      if (row.yesterday_row_missing && row.missing_input_check === "POSSIBLE_MISSING_INPUT") return { text: "Nghi quên nhập (SMIT có tiêu)", tone: "warning" };
      return row.yesterday_row_missing ? { text: "Không có dòng hôm qua", tone: "neutral" } : { text: "Đã có số liệu", tone: "success" };
  }
}

/** Ghi chú phụ dưới nhãn trạng thái: nói rõ khi không có dữ liệu để đối chiếu. */
export function crossCheckNote(row: DailyCheckRow): string | null {
  return row.sheet_status === "OK" && row.yesterday_row_missing && row.missing_input_check === "UNKNOWN" ? "Chưa đối chiếu được SMIT" : null;
}

export function rowState(row: DailyCheckRow): { text: string; tone: Tone } {
  if (row.already_sent_today) return { text: "Đã gửi", tone: "success" };
  if (row.held_for_input) return { text: "Giữ lại chờ nhập", tone: "warning" };
  if (row.will_send) return { text: "Sẽ gửi", tone: "info" };
  return { text: row.sheet_status === "OK" ? "Không cần gửi" : "Chưa gửi được", tone: "neutral" };
}

const ADMIN_SUMMARY = {
  SENT: "Đã gửi báo cáo tổng hợp về bot Admin",
  QUEUED: "Báo cáo tổng hợp chưa gửi được, hệ thống sẽ tự thử lại",
  NO_ADMIN: "Chưa cấu hình chat Admin nên không gửi báo cáo tổng hợp",
  EMPTY: "Chưa có số liệu để gửi báo cáo tổng hợp",
};

export function resendSummary(res: Pick<DailyResendResult, "sent" | "skipped" | "errors" | "admin_summary">): { ok: boolean; text: string } {
  return {
    ok: res.errors === 0 && res.admin_summary === "SENT",
    text: `Đã gửi ${res.sent} khách · Bỏ qua ${res.skipped} · Lỗi ${res.errors} · ${ADMIN_SUMMARY[res.admin_summary]}`,
  };
}

/** Giờ tổng kết Admin sớm hơn giờ gửi khách (hay gặp: chọn 12:00 SA = 00:00) làm tin tổng kết bắn ngay sau lượt sáng. */
export function summaryTimeWarning(summaryTime: string, sendTime: string): string | null {
  if (!summaryTime || !sendTime || summaryTime >= sendTime) return null;
  const midnight = summaryTime.startsWith("00:") ? ` ${summaryTime} là nửa đêm (12 giờ SA); nếu muốn buổi trưa hãy chọn 12:${summaryTime.slice(3)} (CH/PM).` : "";
  return `Giờ tổng kết Admin (${summaryTime}) sớm hơn giờ gửi khách (${sendTime}): tin tổng kết sẽ gửi ngay sau lượt sáng, chưa gồm số liệu nhập trễ.${midnight}`;
}

/** D-131: kiểm tra ô ngưỡng tạm hoãn và Chat ID nhóm nhân viên trước khi lưu. */
export function holdSettingsError(ratio: string, staffChatId: string, reminderOn = false, reminderTime = "08:50"): string | null {
  if (!/^\d{1,3}$/.test(ratio.trim()) || Number(ratio) > 100) return "Ngưỡng tạm hoãn phải là số nguyên từ 0 đến 100.";
  if (staffChatId.trim() && !/^-?[1-9]\d{0,19}$/.test(staffChatId.trim())) return "Chat ID nhóm nhân viên phải là số (ví dụ -1001234567890) hoặc để trống.";
  if (reminderOn && !staffChatId.trim()) return "Cần nhập Chat ID nhóm nhân viên trước khi bật nhắc nhân viên.";
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(reminderTime)) return "Hãy chọn giờ nhắc nhân viên.";
  return null;
}
