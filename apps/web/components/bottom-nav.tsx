"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { MonoIcon, type MonoIconName } from "./mono-icon";
import { canAccessPath, type AuthUser } from "../lib/rbac";
import { useInbox } from "./inbox-provider";
import { formatBadge } from "../lib/inbox.mjs";

// Điều hướng nhanh cho iPhone (<768px, CSS `.bottom-nav`): 4 mục chính + "Thêm" mở drawer đầy đủ.
// Mục nào user không có quyền (canAccessPath) thì ẩn — phân quyền giữ nguyên như sidebar.
const ITEMS: { href: string; label: string; icon: MonoIconName }[] = [
  { href: "/dashboard", label: "Tổng quan", icon: "dashboard" },
  { href: "/inbox", label: "Hộp thư", icon: "chat" },
  { href: "/customers", label: "Khách hàng", icon: "customer" },
  { href: "/materials", label: "Kho", icon: "account" },
];

export function BottomNav({ authUser, onMore }: { authUser?: AuthUser | null; onMore: () => void }) {
  const pathname = usePathname();
  const { unread } = useInbox();
  return (
    <nav className="bottom-nav" aria-label="Điều hướng nhanh">
      {ITEMS.filter((item) => canAccessPath(authUser, item.href)).map((item) => (
        <Link key={item.href} href={item.href} className="bottom-nav-item"
          aria-current={pathname.startsWith(item.href) || (pathname === "/" && item.href === "/dashboard") ? "page" : undefined}>
          <MonoIcon name={item.icon} />
          <span>{item.label}</span>
          {item.href === "/inbox" && unread > 0 && (
            <span className="bottom-nav-badge" role="status" aria-label={`${unread} tin nhắn chưa đọc`}>{formatBadge(unread)}</span>
          )}
        </Link>
      ))}
      <button type="button" className="bottom-nav-item" onClick={onMore} aria-label="Mở menu đầy đủ">
        <MonoIcon name="menu" />
        <span>Thêm</span>
      </button>
    </nav>
  );
}
