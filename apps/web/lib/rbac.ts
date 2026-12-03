export type StaffPermission =
  | "can_share_bm"
  | "can_revoke_bm"
  | "can_sync_sheets"
  | "can_auto_set_camp"
  | "can_view_finance";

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
];

export function readStoredAuthUser(): AuthUser | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = localStorage.getItem("adsos_auth_user");
    return raw ? (JSON.parse(raw) as AuthUser) : null;
  } catch {
    return null;
  }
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
  if (!user) {
    document.cookie = "adsos_role=; path=/; max-age=0; SameSite=Lax";
    document.cookie = "adsos_perms=; path=/; max-age=0; SameSite=Lax";
    return;
  }
  const roleType = isAdminUser(user) ? "admin" : "staff";
  const perms = (user.permissions || []).join(",");
  document.cookie = `adsos_role=${encodeURIComponent(roleType)}; path=/; SameSite=Lax`;
  document.cookie = `adsos_perms=${encodeURIComponent(perms)}; path=/; SameSite=Lax`;
}

export function canAccessPath(user: AuthUser | null | undefined, pathname: string): boolean {
  if (!user) return true;
  if (isAdminUser(user)) return true;
  if (
    pathname === "/" ||
    pathname.startsWith("/dashboard") ||
    pathname.startsWith("/login") ||
    pathname.startsWith("/portal")
  ) {
    return true;
  }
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
  if (pathname.startsWith("/bms")) {
    return hasUserPermission(user, "can_share_bm") || hasUserPermission(user, "can_revoke_bm");
  }
  if (pathname.startsWith("/sheets")) {
    return hasUserPermission(user, "can_sync_sheets");
  }
  if (pathname.startsWith("/auto-set-camp") || pathname.startsWith("/ads/")) {
    return hasUserPermission(user, "can_auto_set_camp");
  }
  if (pathname.startsWith("/balances") || pathname.startsWith("/reports") || pathname.startsWith("/reviews")) {
    return hasUserPermission(user, "can_view_finance");
  }
  return true;
}
