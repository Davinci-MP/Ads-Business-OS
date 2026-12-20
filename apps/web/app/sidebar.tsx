"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { MonoIcon, type MonoIconName } from "../components/mono-icon";
import { canAccessPath, type AuthUser } from "../lib/rbac";
import { useInbox } from "../components/inbox-provider";
import { formatBadge } from "../lib/inbox.mjs";

export type NavItem = { href: string; label: string; icon: MonoIconName };
export type NavGroup = { label: string; items: NavItem[] };

export const navigationGroups: NavGroup[] = [
  {
    label: "Vận hành hằng ngày",
    items: [
      { href: "/dashboard", label: "Tổng quan", icon: "dashboard" },
      { href: "/customers", label: "Khách hàng & Đối soát", icon: "customer" },
      { href: "/sheets", label: "Google Sheets", icon: "analytics" },
      { href: "/teams", label: "Công ty & Team", icon: "business" },
    ],
  },
  {
    label: "Tài sản Quảng cáo",
    items: [
      { href: "/adscheck", label: "ADS CHECK", icon: "shield" },
      { href: "/accounts", label: "Tài khoản quảng cáo", icon: "account" },
      { href: "/vias", label: "Dàn VIA", icon: "via" },
      { href: "/materials", label: "Kho nguyên liệu", icon: "account" },
      { href: "/bms", label: "Business Manager", icon: "business" },
      { href: "/auto-set-camp", label: "Thiết lập chiến dịch", icon: "campaign" },
    ],
  },
  {
    label: "Nhân sự & Tự động hóa",
    items: [
      { href: "/staff", label: "Nhân viên", icon: "customer" },
      { href: "/inbox", label: "Hộp thư", icon: "chat" },
      { href: "/telegram", label: "Bot Telegram", icon: "campaign" },
      { href: "/analytics", label: "Phân tích & Báo cáo", icon: "analytics" },
    ],
  },
  {
    label: "Hệ thống",
    items: [
      { href: "/config", label: "Cài đặt", icon: "settings" },
    ],
  },
];

export const navigation: NavItem[] = navigationGroups.flatMap((g) => g.items);

export function Sidebar({
  collapsed,
  mobileOpen,
  onCollapse,
  onClose,
  onLogout,
  connected,
  brand,
  authUser,
}: {
  collapsed: boolean;
  mobileOpen: boolean;
  onCollapse: () => void;
  onClose: () => void;
  onLogout?: () => void;
  connected: boolean | null;
  brand: string;
  authUser?: AuthUser | null;
}) {
  const pathname = usePathname();
  const { unread } = useInbox();
  const aside = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!mobileOpen) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const targets = () =>
      [...(aside.current?.querySelectorAll<HTMLElement>("a,button") || [])].filter(
        (el) => el.getClientRects().length
      );
    targets()[0]?.focus();
    const key = (event: KeyboardEvent) => {
      if (event.key !== "Tab") return;
      const items = targets();
      const first = items[0],
        last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    };
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", key);
      previous?.focus();
    };
  }, [mobileOpen]);

  return (
    <>
      {mobileOpen && (
        <button className="sidebar-backdrop" aria-label="Đóng điều hướng" onClick={onClose} />
      )}
      <aside
        ref={aside}
        role={mobileOpen ? "dialog" : undefined}
        aria-modal={mobileOpen || undefined}
        className={`admin-sidebar ${collapsed ? "collapsed" : ""} ${mobileOpen ? "mobile-open" : ""}`}
        aria-label="Điều hướng chính"
      >
        <Link href="/dashboard" className="brand" onClick={onClose}>
          <span className="brand-mark brand-mark-logo">
            <img src="/vextech-icon-128.png" alt="" width={34} height={34} />
          </span>
          <span className="brand-name">
            {brand}
            <small>KHÔNG GIAN ĐIỀU HÀNH</small>
          </span>
        </Link>
        <nav className="flex-1 overflow-y-auto flex flex-col justify-start gap-5 pt-5">
          {navigationGroups
            .map((group) => ({
              ...group,
              items: group.items.filter((item) => canAccessPath(authUser, item.href)),
            }))
            .filter((group) => group.items.length > 0)
            .map((group) => (
            <div key={group.label} className="shrink-0">
              <div className="nav-section-label">{group.label}</div>
              {group.items.map((item) => (
                <Link
                  key={item.href}
                  href={item.href}
                  onClick={onClose}
                  title={collapsed ? item.label : undefined}
                  aria-current={
                    pathname.startsWith(item.href) ||
                    (pathname === "/" && item.href === "/dashboard")
                      ? "page"
                      : undefined
                  }
                  className="nav-item"
                >
                  <span className="nav-icon">
                    <MonoIcon name={item.icon} />
                  </span>
                  <span className="nav-copy">{item.label}</span>
                  {item.href === "/inbox" && unread > 0 && (
                    <span role="status" aria-label={`${unread} tin nhắn chưa đọc`}
                      style={{ marginLeft: "auto", minWidth: 20, height: 20, padding: "0 6px", borderRadius: 10, background: "#dc2626",
                        color: "#fff", fontSize: 11, fontWeight: 700, display: "inline-flex", alignItems: "center", justifyContent: "center" }}>
                      {formatBadge(unread)}
                    </span>
                  )}
                  <span className="nav-active-dot" />
                </Link>
              ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-health">
            <span className={`status-dot ${connected === true ? "online" : ""}`} />
            <span>
              {connected === null
                ? "Đang kiểm tra máy chủ"
                : connected
                ? "Máy chủ đã kết nối"
                : "Chưa kết nối máy chủ"}
              <small>Proxy: theo cấu hình từng VIA</small>
            </span>
          </div>
          {onLogout && <button type="button" className="btn drawer-only drawer-logout" onClick={onLogout}>Đăng xuất</button>}
          <button
            className="collapse-button"
            onClick={onCollapse}
            aria-label={collapsed ? "Mở rộng điều hướng" : "Thu gọn điều hướng"}
          >
            <span>{collapsed ? "»" : "«"}</span>
            <span className="nav-copy">Thu gọn thanh bên</span>
          </button>
        </div>
      </aside>
    </>
  );
}
