import { csvCell } from "./admin-utils.mjs";

export type StaffAuditLog = {
  id: number;
  username: string | null;
  role: string | null;
  action_type: string;
  target_bm_id: string | null;
  target_account_ids: string[] | null;
  recipient_info: string | null;
  status: string;
  detail: string | null;
  created_at: string | null;
};

export function staffAuditCsv(logs: StaffAuditLog[]): string {
  const rows = [
    ["Thời gian", "Người thực hiện", "Vai trò", "Hành động", "Đối tượng", "Trạng thái", "Chi tiết"],
    ...logs.map((log) => [
      log.created_at ? new Date(log.created_at).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }) : "",
      log.username || "Hệ thống",
      log.role,
      log.action_type,
      log.target_bm_id || log.target_account_ids?.join(", ") || "",
      log.status,
      log.detail || log.recipient_info || "",
    ]),
  ];
  return "\uFEFF" + rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
}
