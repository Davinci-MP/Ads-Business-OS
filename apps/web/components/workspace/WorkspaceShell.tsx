"use client";

import Link from "next/link";
import { Be_Vietnam_Pro } from "next/font/google";
import { useEffect, useState, type ReactNode } from "react";
import { Modal } from "../admin-ui";
import { AiCopilotDrawer } from "../AiCopilotDrawer";
import { MonoIcon } from "../mono-icon";
import { topViews, workspaceApps, type WorkspaceApp } from "./catalog";
import { initials, type WorkspaceArea, type WorkspaceAudience, type WorkspaceIdentity, type WorkspaceView } from "./types";
import "./workspace.css";

const workspaceFont = Be_Vietnam_Pro({
  weight: ["400", "500", "600", "700"],
  subsets: ["latin", "vietnamese"],
  display: "swap",
});

const areas = Object.keys(topViews) as WorkspaceArea[];
const featured = new Set(["accounts", "pixels", "campaigns", "bm", "pages", "groups"]);
const contentViews = { PAGE: "page-content", GROUP: "group-content" } as const;

export function WorkspaceShell({ audience, view, onNavigate, onSettings, drawer, toolbar, staff, profile, notice, officialReview = false, extensionMode = false, onReview, children }: {
  audience: WorkspaceAudience;
  view: WorkspaceView;
  onNavigate: (view: WorkspaceView) => void;
  onSettings: () => void;
  drawer?: ReactNode;
  toolbar?: (drawerButton: ReactNode) => ReactNode;
  staff: WorkspaceIdentity;
  profile: WorkspaceIdentity;
  notice?: string;
  officialReview?: boolean;
  extensionMode?: boolean;
  onReview?: () => void;
  children: ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(true);
  const [openPanel, setOpenPanel] = useState<"apps" | "notifications" | "copilot" | null>(null);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [isExtDomain, setIsExtDomain] = useState(false);
  useEffect(() => {
    if (typeof window !== "undefined" && window.location.hostname === "app.vextech.vn") {
      setIsExtDomain(true);
    }
  }, []);
  const effectiveExtensionMode = extensionMode || isExtDomain;
  const tabs = areas.filter((area) => officialReview ? area !== "CLONE" && area !== "GROUP" : audience === "staff" || area !== "CLONE");
  const apps = workspaceApps.filter((app) => tabs.includes(app.area) && (!officialReview || ["accounts", "bm", "pages"].includes(app.id)));
  const activeTab: WorkspaceArea = view === "group-content" ? "GROUP" : apps.find((app) => app.view === view)?.area ?? "HOME";
  const isHome = activeTab === "HOME";
  const hasDrawer = !isHome && Boolean(drawer);
  const sideApps = apps.filter((app) => isHome ? featured.has(app.id) : app.area === activeTab && app.id !== "page-content");
  const content = activeTab === "PAGE" || activeTab === "GROUP" ? contentViews[activeTab] : undefined;

  useEffect(() => {
    setCollapsed(window.matchMedia("(max-width: 700px)").matches);
    setDrawerOpen(window.matchMedia("(min-width: 1100px)").matches);
    try {
      const saved = localStorage.getItem("adsos.workspace.theme") || document.documentElement.dataset.theme;
      setTheme(saved === "dark" ? "dark" : "light");
    } catch { /* The current session can still change theme. */ }
  }, []);

  function toggleTheme() {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    try { localStorage.setItem("adsos.workspace.theme", next); } catch { /* Session preference only. */ }
  }

  function navigate(next: WorkspaceView) {
    setOpenPanel(null);
    onNavigate(next);
  }

  function appLink(app: WorkspaceApp) {
    return (
      <button key={app.id} type="button" className="ws-side-link" aria-current={view === app.id ? "page" : undefined}
        onClick={() => navigate(app.view)} title={app.label}>
        <MonoIcon name={app.icon} data-tone={app.tone} /><span className="ws-sidebar-label">{app.label}</span>
      </button>
    );
  }

  const drawerButton = hasDrawer && (
    <button type="button" className="ws-button ws-toolbar-icon" aria-controls="workspace-drawer" aria-expanded={drawerOpen}
      aria-label={drawerOpen ? "Ẩn ngăn kéo tiện ích" : "Hiện ngăn kéo tiện ích"}
      title={drawerOpen ? "Ẩn ngăn kéo tiện ích" : "Hiện ngăn kéo tiện ích"} onClick={() => setDrawerOpen((value) => !value)}>
      <MonoIcon name="menu" />
    </button>
  );

  return (
    <div className={`${workspaceFont.className} ws-root`} data-workspace-theme={theme} data-audience={audience}>
      <header className="ws-top h-12 bg-gradient-to-r from-[#0754C3] via-[#0E7AD1] to-[#1597EF] text-white shadow-sm">
        <nav className="ws-top-tabs" aria-label="Khu vực Workspace">
          {tabs.map((area) => (
            <button key={area} type="button" aria-current={activeTab === area ? "page" : undefined}
              className={activeTab === area ? "bg-white text-[#0754C3] font-bold rounded-full shadow-sm" : "rounded-full"}
              onClick={() => navigate(topViews[area])}>{area}</button>
          ))}
        </nav>
        <div className="ws-top-actions">
          {effectiveExtensionMode && (
            <span className="rounded-full bg-white/20 px-2.5 py-0.5 text-[11px] font-semibold">
              Extension · {staff.name}
            </span>
          )}
          {!effectiveExtensionMode && onReview && <button type="button" className="ws-back" onClick={onReview}>{officialReview ? "Thoát Review" : "Meta App Review"}</button>}
          {!effectiveExtensionMode && audience === "staff" && <Link href="/dashboard" className="ws-back">← Về CRM</Link>}
          <button type="button" className="ws-profile rounded-full" title={`${profile.name} · ${profile.detail}`}
            aria-label={`Hồ sơ VIA: ${profile.name}, ${profile.detail}`} onClick={() => navigate(officialReview ? "home" : "vias")}>
            <span className="ws-profile-avatar">{initials(profile.name)}</span>
            <span className="ws-profile-label"><strong>{profile.name}</strong><small>{profile.detail}</small></span>
            <span className="ws-profile-dot" data-active={profile.active} aria-label={profile.active ? "Đã kết nối" : "Chưa xác nhận kết nối"} />
          </button>
          <button type="button" className="ws-top-icon" onClick={() => setOpenPanel("notifications")} title="Thông báo" aria-label="Thông báo">
            <MonoIcon name="bell" />{notice && <span className="ws-unread" />}
          </button>
          <button type="button" className="ws-top-icon" onClick={toggleTheme} title={theme === "dark" ? "Giao diện sáng" : "Giao diện tối"}
            aria-label={theme === "dark" ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối"}>
            <MonoIcon name={theme === "dark" ? "sun" : "moon"} />
          </button>
          <button type="button" className="ws-top-icon" onClick={onSettings} title="Cài đặt" aria-label="Cài đặt Workspace">
            <MonoIcon name="settings" />
          </button>
        </div>
      </header>

      <div className="ws-layout" data-collapsed={collapsed} data-has-drawer={hasDrawer} data-drawer-open={drawerOpen}>
        <aside className="ws-sidebar" aria-label="Điều hướng Workspace">
          <div className="ws-brand" aria-label="FBP ADS, phiên bản 2.5">
            <span className="ws-brand-mark" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" /></svg>
            </span>
            <span className="ws-sidebar-label"><strong>FBP ADS</strong><small>Phiên bản 2.5</small></span>
          </div>
          {!effectiveExtensionMode && (
            <div className="ws-side-tools">
              <button type="button" className="ws-side-link ws-all-apps" onClick={() => setOpenPanel("apps")} title="Tất cả ứng dụng" aria-haspopup="dialog" aria-label="Tất cả ứng dụng">
                <MonoIcon name="dashboard" /><span className="ws-sidebar-label">Tất cả ứng dụng</span>
              </button>
            </div>
          )}
          <nav aria-label={activeTab} className="ws-side-nav">
            <div>
              <div className="ws-side-group">{isHome ? "NỔI BẬT" : activeTab === "CLONE" ? "PROFILE" : activeTab}</div>
              {sideApps.map(appLink)}
            </div>
            {!officialReview && content && <div>
              <div className="ws-side-group">NỘI DUNG</div>
              <button type="button" className="ws-side-link" title={content === "page-content" ? "Bài viết Fanpage" : "Bài viết nhóm"}
                aria-current={view === content ? "page" : undefined} onClick={() => navigate(content)}>
                <MonoIcon name="campaign" data-tone="amber" /><span className="ws-sidebar-label">{content === "page-content" ? "Bài viết Fanpage" : "Bài viết nhóm"}</span>
              </button>
            </div>}
            {audience === "staff" && !officialReview && !effectiveExtensionMode && <div>
              <div className="ws-side-group">TÀI KHOẢN</div>
              <Link href="/reports" className="ws-side-link" title="Số dư & Báo cáo"><MonoIcon name="analytics" data-tone="emerald" /><span className="ws-sidebar-label">Số dư &amp; Báo cáo</span></Link>
              <Link href="/balances" className="ws-side-link" title="Lịch sử nạp tiền"><MonoIcon name="account" data-tone="amber" /><span className="ws-sidebar-label">Lịch sử nạp tiền</span></Link>
              <button type="button" className="ws-side-link" title="Quản lý phiên & 2FA" onClick={() => navigate("vias")}><MonoIcon name="key" data-tone="violet" /><span className="ws-sidebar-label">Quản lý phiên &amp; 2FA</span></button>
            </div>}
            {!officialReview && <div>
              <div className="ws-side-group">KHÁC</div>
              {!effectiveExtensionMode && <Link href="/telegram" className="ws-side-link" title="Kênh hỗ trợ"><MonoIcon name="link" data-tone="sky" /><span className="ws-sidebar-label">Kênh hỗ trợ</span></Link>}
              {audience === "staff" && !effectiveExtensionMode && <button type="button" className="ws-side-link" title="Trợ lý AI" onClick={() => setOpenPanel("copilot")}>
                <MonoIcon name="dashboard" data-tone="indigo" /><span className="ws-sidebar-label">Trợ lý AI</span>
              </button>}
              <button type="button" className="ws-side-link" title="Cài đặt" onClick={onSettings}>
                <MonoIcon name="settings" /><span className="ws-sidebar-label">Cài đặt</span>
              </button>
            </div>}
          </nav>
          <div className="ws-side-bottom">
            <button type="button" className="ws-side-link ws-collapse" onClick={() => setCollapsed((value) => !value)}
              title={collapsed ? "Mở rộng menu" : "Thu gọn menu"} aria-label={collapsed ? "Mở rộng menu" : "Thu gọn menu"} aria-expanded={!collapsed}>
              <MonoIcon name={collapsed ? "chevron-right" : "chevron-left"} /><span className="ws-sidebar-label">Thu gọn menu</span>
            </button>
            <div className="ws-sidebar-user" title={staff.name}>
              <span className="ws-user-avatar">{initials(staff.name)}</span>
              <span className="ws-sidebar-label"><strong>{staff.name}</strong><small>{staff.detail}</small></span>
            </div>
          </div>
        </aside>
        <main className="ws-main" id="noi-dung-chinh" data-home={isHome}>
          {!isHome && toolbar?.(drawerButton)}
          {children}
        </main>
        {hasDrawer && <div className="ws-drawer-slot" id="workspace-drawer" hidden={!drawerOpen}>{drawer}</div>}
      </div>

      {openPanel === "apps" && <Modal title="Tất cả ứng dụng FBP ADS" onClose={() => setOpenPanel(null)}>
        <div className="ws-mega-menu">
          {tabs.filter((area) => area !== "HOME").map((area) => (
            <section className="ws-mega-section" key={area} aria-label={area}>
              <h3>{area}</h3>
              {apps.filter((app) => app.area === area).map(appLink)}
            </section>
          ))}
        </div>
      </Modal>}
      {openPanel === "notifications" && <Modal title="Thông báo Workspace" onClose={() => setOpenPanel(null)}>
        <p>{notice || "Chưa có thông báo trong phiên này."}</p>
      </Modal>}
      {openPanel === "copilot" && <AiCopilotDrawer open onClose={() => setOpenPanel(null)} />}
    </div>
  );
}
