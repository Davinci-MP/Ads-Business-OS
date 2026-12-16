"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { API_BASE } from "../lib/api";
import { canAccessPath, readStoredAuthUser, syncAuthCookies, type AuthUser } from "../lib/rbac";
import { clearSession, getSessionToken, saveSession } from "../lib/session.mjs";
import { loginUrlFor } from "../lib/push.mjs";
import { unsubscribeThisDevice } from "../lib/push-client";
import { PwaRegister } from "../components/pwa-register";
import { MonoIcon } from "../components/mono-icon";
import { Sidebar } from "./sidebar";
import { AiCopilotDrawer } from "../components/AiCopilotDrawer";
import { DraggableCopilotButton } from "../components/DraggableCopilotButton";
import { InboxProvider, useInbox } from "../components/inbox-provider";
import { UiPreferencesProvider, useUiPreferences } from "../components/ui-preferences";

// Màn chờ xác minh phiên: phủ kín viewport (không đẩy layout) và chỉ hiện sau ~150ms (CSS animation-delay),
// nên các lần kiểm tra nhanh khi chuyển tab/route không bị chớp logo + chữ.
function SessionLoading() {
  return (
    <div className="session-loading" role="status" aria-live="polite">
      <img className="session-loading-logo" src="/vextech-icon-512.png" alt="VEX TECH" width={112} height={112} decoding="async" />
      <span className="session-loading-text">Đang kiểm tra phiên đăng nhập…</span>
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <UiPreferencesProvider>
      <AppShellInner>{children}</AppShellInner>
    </UiPreferencesProvider>
  );
}

function AppShellInner({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { displayCurrency, setDisplayCurrency } = useUiPreferences();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [connected, setConnected] = useState<boolean | null>(null);
  const [dark, setDark] = useState(false);
  const [copilotOpen, setCopilotOpen] = useState(false);
  const [verifiedWorkspacePath, setVerifiedWorkspacePath] = useState<string | null>(null);
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  useEffect(() => {
    setAuthUser(readStoredAuthUser());
  }, []);

  useEffect(() => {
    if (pathname.startsWith("/adscheck")) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCopilotOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [pathname]);

  useEffect(() => {
    const savedTheme = localStorage.getItem("adsos.theme") || "light";
    const isDark = savedTheme === "dark";
    setDark(isDark);
    document.documentElement.dataset.theme = savedTheme;
    document.documentElement.classList.toggle("dark", isDark);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/health`, { signal: controller.signal })
      .then((response) => setConnected(response.ok))
      .catch(() => setConnected(false));
    return () => controller.abort();
  }, []);

  useEffect(() => setMobileOpen(false), [pathname]);

  useEffect(() => {
    setVerifiedWorkspacePath(null);
    if (pathname === "/login" || pathname.startsWith("/portal/")) return;
    if (pathname.startsWith("/adscheck") && typeof window !== "undefined") {
      const qs = new URLSearchParams(window.location.search);
      if (qs.get("ext") === "1") {
        setVerifiedWorkspacePath(pathname);
        return;
      }
    }
    const token = getSessionToken();
    if (!token) {
      syncAuthCookies(null);
      window.location.replace(loginUrlFor(pathname, window.location.search));
      return;
    }
    const controller = new AbortController();
    fetch(`${API_BASE}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal,
    })
      .then((response) => {
        if (!response.ok) throw new Error("Phiên đăng nhập không hợp lệ");
        return response.json();
      })
      .then((user) => {
        if (controller.signal.aborted) return;
        saveSession(token, user);
        syncAuthCookies(user);
        setAuthUser(user);
        if (!canAccessPath(user, pathname)) {
          window.location.replace("/dashboard");
          return;
        }
        setVerifiedWorkspacePath(pathname);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        clearSession();
        setAuthUser(null);
        window.location.replace(loginUrlFor(pathname, window.location.search));
      });
    return () => controller.abort();
  }, [pathname]);

  const toggleTheme = () => {
    const nextDark = !dark;
    const theme = nextDark ? "dark" : "light";
    setDark(nextDark);
    localStorage.setItem("adsos.theme", theme);
    document.documentElement.dataset.theme = theme;
    document.documentElement.classList.toggle("dark", nextDark);
  };

  const logout = async () => {
    await unsubscribeThisDevice();  // hủy push của thiết bị này trước khi xóa phiên (máy dùng chung)
    clearSession();
    sessionStorage.clear(); // cache dữ liệu theo trang của phiên này
    // Tải lại toàn trang để bỏ cả cache dữ liệu đang giữ trong bộ nhớ.
    window.location.replace("/login");
  };

  if (pathname === "/login" || pathname.startsWith("/portal/")) {
    return <>{children}</>;
  }

  if (verifiedWorkspacePath !== pathname) {
    return <SessionLoading />;
  }

  if (pathname.startsWith("/adscheck")) {
    return <>{children}</>;
  }

  return (
    <InboxProvider authUser={authUser}>
    <PwaRegister />
    <div className={`admin-shell min-w-0 overflow-x-hidden ${collapsed ? "sidebar-is-collapsed" : ""}`}>
      <a className="skip-link" href="#noi-dung-chinh">Bỏ qua điều hướng</a>
      <Sidebar
        collapsed={collapsed}
        mobileOpen={mobileOpen}
        onCollapse={() => setCollapsed((value) => !value)}
        onClose={() => setMobileOpen(false)}
        connected={connected}
        brand="VEX TECH"
        authUser={authUser}
      />
      <div className={`admin-workspace min-w-0 overflow-x-hidden ${pathname.startsWith("/inbox") ? "inbox-fixed" : ""}`}>
        <header className="admin-header flex-wrap">
          <button className="btn icon-btn mobile-menu" onClick={() => setMobileOpen(true)} aria-label="Mở điều hướng">
            <MonoIcon name="menu" width={18} height={18} />
          </button>
          <div className="header-breadcrumb"><span>VEX TECH</span><span>/</span><strong>Không gian điều hành</strong></div>
          <label className="global-search">
            <MonoIcon name="search" width={18} height={18} />
            <input aria-label="Tìm kiếm toàn hệ thống" placeholder="Tìm kiếm nhanh..." />
            <kbd>F</kbd>
          </label>
          <div className="header-actions">
            <div
              role="group"
              aria-label="Chọn đơn vị tiền tệ hiển thị"
              style={{
                display: "inline-flex",
                alignItems: "center",
                borderRadius: "8px",
                border: "1px solid var(--line)",
                background: "var(--surface)",
                padding: "2px",
                gap: "2px",
              }}
            >
              {(["VND", "USD"] as const).map((curr) => {
                const active = displayCurrency === curr;
                return (
                  <button
                    key={curr}
                    type="button"
                    onClick={() => setDisplayCurrency(curr)}
                    style={{
                      padding: "4px 9px",
                      borderRadius: "6px",
                      fontSize: "11px",
                      fontWeight: 700,
                      border: "none",
                      cursor: "pointer",
                      background: active ? "#2563eb" : "#f1f5f9",
                      color: active ? "#ffffff" : "#334155",
                    }}
                  >
                    {curr}
                  </button>
                );
              })}
            </div>
            <button
              className="btn"
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "6px",
                padding: "6px 12px",
                fontSize: "11px",
                fontWeight: 600,
                background: copilotOpen ? "var(--surface-3)" : "var(--surface-2)",
                border: "1px solid var(--line)",
              }}
              onClick={() => setCopilotOpen((prev) => !prev)}
              aria-label="Mở AI Copilot"
            >
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z" />
              </svg>
              <span>Copilot</span>
              <kbd style={{ fontSize: "8px", padding: "1px 4px" }}>Ctrl+K</kbd>
            </button>
            <button className="btn icon-btn" onClick={toggleTheme} aria-label={dark ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối"}>
              <MonoIcon name={dark ? "sun" : "moon"} width={18} height={18} />
            </button>
            <InboxNotifyControls />
            {authUser && <span className="max-w-[160px] truncate text-xs font-semibold" title={authUser.username}>{authUser.name || authUser.username}</span>}
            <button type="button" className="btn" onClick={logout}>Đăng xuất</button>
          </div>
        </header>
        <main id="noi-dung-chinh" className="app-content min-w-0 w-full">{children}</main>
        <footer className="admin-footer"><span>Ads Business OS</span><span>Vận hành tại múi giờ Asia/Ho_Chi_Minh</span></footer>

        {/* Nút tròn nổi Copilot có thể kéo thả */}
        {!copilotOpen && (
          <DraggableCopilotButton onOpen={() => setCopilotOpen(true)} />
        )}

        <AiCopilotDrawer open={copilotOpen} onClose={() => setCopilotOpen(false)} />
      </div>
    </div>
    </InboxProvider>
  );
}

// Điều khiển thông báo Hộp thư (D-102): bật/tắt âm thanh và thông báo màn hình của trình duyệt.
function InboxNotifyControls() {
  const { enabled, soundOn, setSoundOn, notifyPermission, requestNotifications, connected } = useInbox();
  if (!enabled) return null;
  return (
    <>
      <button type="button" className="btn icon-btn" onClick={() => setSoundOn(!soundOn)}
        aria-pressed={soundOn} aria-label={soundOn ? "Tắt âm báo tin nhắn" : "Bật âm báo tin nhắn"}
        title={soundOn ? "Âm báo: Bật" : "Âm báo: Tắt"}>
        <MonoIcon name="bell" width={18} height={18} style={{ opacity: soundOn ? 1 : 0.4 }} />
      </button>
      {notifyPermission === "default" && (
        <button type="button" className="btn" style={{ fontSize: "11px", fontWeight: 600 }} onClick={requestNotifications}>
          Bật thông báo màn hình
        </button>
      )}
      {notifyPermission === "denied" && <span className="text-xs" title="Hãy cho phép thông báo trong cài đặt trình duyệt">Thông báo bị chặn</span>}
      {!connected && <span className="text-xs" role="status" title="Đang nối lại kênh tin nhắn realtime">Hộp thư: mất kết nối</span>}
    </>
  );
}
