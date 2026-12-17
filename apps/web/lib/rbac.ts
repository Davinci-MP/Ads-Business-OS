import { clearSession, getSessionToken, getSessionUser, saveSession } from "./session.mjs";

export type StaffPermission =
  | "can_share_bm"
  | "can_revoke_bm"
  | "can_sync_sheets"
  | "can_auto_set_camp"
  | "can_view_finance"
  | "can_send_telegram"
  | "can_manage_materials";

export type AuthUser = {
  id: number;
  username: string;
  name?: string;
  full_name?: string | null;
  email?: string | null;
  role: string;
  role_type?: "admin" | "staff";
  company_id?: number | null;
  team_ids?: number[];
  assigned_customer_ids?: number[];
  permissions?: string[];
  token_version?: number;
  is_active?: boolean;
};

export const STAFF_PERMISSION_OPTIONS: Array<{ key: StaffPermission; label: string }> = [
  { key: "can_share_bm", label: "Share BM" },
  { key: "can_revoke_bm", label: "Thu hồi BM" },
  { key: "can_sync_sheets", label: "Số liệu & Sheet" },
  { key: "can_auto_set_camp", label: "Auto Set Camp" },
  { key: "can_view_finance", label: "Tài chính" },
  { key: "can_send_telegram", label: "Gửi Telegram" },
  { key: "can_manage_materials", label: "Cho phép dùng Kho & Bán nguyên liệu (gồm xuất file VIA)" },
];

export function readStoredAuthUser(): AuthUser | null {
  return getSessionUser() as AuthUser | null;
}

export function isAdminUser(user: AuthUser | null | undefined): boolean {
  if (!user) return false;
  return user.role_type === "admin" || user.role === "OWNER" || user.role === "ADMIN" || user.role === "admin";
}

export function hasUserPermission(user: AuthUser | null | undefined, perm: StaffPermission): boolean {
  if (!user) return false;
  if (isAdminUser(user)) return true;
  return Array.isArray(user.permissions) && user.permissions.includes(perm);
}

export function syncAuthCookies(user: AuthUser | null): void {
  if (typeof document === "undefined") return;
  document.cookie = "adsos_role=; path=/; max-age=0; SameSite=Lax";
  document.cookie = "adsos_perms=; path=/; max-age=0; SameSite=Lax";
  const token = user ? getSessionToken() : null;
  if (token) saveSession(token, user);
  else clearSession();
}

export function canAccessPath(user: AuthUser | null | undefined, pathname: string): boolean {
  if (!user) return false;
  if (isAdminUser(user)) return true;
  if (
    pathname === "/" ||
    pathname === "/dashboard"
  ) {
    return true;
  }
  // Hộp thư Live Chat (D-102): backend lọc từng chat_id theo phạm vi Team/Customer.
  if (pathname === "/inbox") return hasUserPermission(user, "can_send_telegram");
  if (pathname === "/telegram") return hasUserPermission(user, "can_send_telegram");
  // Kho nguyên liệu (D-113): Staff có quyền riêng; backend vẫn chặn báo cáo/giá nhập/vốn/import/reveal.
  if (pathname === "/materials") return hasUserPermission(user, "can_manage_materials");
  // Trang danh sách khách (chỉ /customers chính xác) mở cho Staff: backend đã lọc theo
  // resolve_staff_scope. KHÔNG mở /customers/finance hay /customers/{id} (admin-only) — rơi xuống return false.
  if (pathname === "/customers") return true;
  if (
    pathname.startsWith("/config") ||
    pathname.startsWith("/staff") ||
    pathname.startsWith("/vias") ||
    pathname.startsWith("/system") ||
    pathname.startsWith("/settings") ||
    pathname.startsWith("/teams") ||
    pathname.startsWith("/telegram") ||
    pathname.startsWith("/analytics") ||
    pathname.startsWith("/vcc-risk") ||
    pathname.startsWith("/risk")
  ) {
    return false;
  }
  if (pathname === "/bms") {
    return hasUserPermission(user, "can_share_bm") || hasUserPermission(user, "can_revoke_bm");
  }
  // Global tools remain admin-only until their APIs enforce customer scope.
  return false;
}
