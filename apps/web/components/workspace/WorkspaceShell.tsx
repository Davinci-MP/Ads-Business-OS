"use client";

import Link from "next/link";
import { Be_Vietnam_Pro } from "next/font/google";
import { useEffect, useState, type ReactNode } from "react";
import { Modal } from "../admin-ui";
import { MonoIcon, type MonoIconName } from "../mono-icon";
import type { WorkspaceArea, WorkspaceAudience, WorkspaceView } from "./types";
import "./workspace.css";

const workspaceFont = Be_Vietnam_Pro({
  weight: ["400", "500", "600", "700"],
  subsets: ["latin", "vietnamese"],
  display: "swap",
});

type NavItem = { id: WorkspaceView; label: string; icon: MonoIconName; staffOnly?: boolean; content?: boolean };

const navigation: Record<WorkspaceArea, NavItem[]> = {
  HOME: [{ id: "home", label: "Tổng quan", icon: "dashboard" }],
  CLONE: [{ id: "vias", label: "Hồ sơ VIA", icon: "via", staffOnly: true }],
  ADS: [
    { id: "accounts", label: "Tài khoản quảng cáo", icon: "account" },
    { id: "pixels", label: "Pixel", icon: "analytics" },
  ],
  BM: [{ id: "bm", label: "Business Manager", icon: "business" }],
  PAGE: [
    { id: "pages", label: "Danh sách Fanpage", icon: "customer" },
    { id: "page-content", label: "Bài viết Fanpage", icon: "campaign", content: true },
  ],
  GROUP: [
    { id: "groups", label: "Danh sách nhóm", icon: "customer" },
    { id: "group-content", label: "Bài viết nhóm", icon: "campaign", content: true },
  ],
};

export function WorkspaceShell({ audience, view, onNavigate, onSettings, drawer, children }: {
  audience: WorkspaceAudience;
  view: WorkspaceView;
  onNavigate: (view: WorkspaceView) => void;
  onSettings: () => void;
  drawer?: ReactNode;
  children: ReactNode;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [megaMenu, setMegaMenu] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const sections = (Object.keys(navigation) as WorkspaceArea[]).map((area) => ({
    area,
    items: navigation[area].filter((item) => audience === "staff" || !item.staffOnly),
  })).filter(({ items }) => items.length);
  const active = sections.find(({ items }) => items.some((item) => item.id === view)) ?? sections[0];

  useEffect(() => {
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
    setMegaMenu(false);
    onNavigate(next);
  }

  function renderSidebarItem(item: NavItem) {
    return (
      <button key={item.id} type="button" className="ws-side-link" aria-current={view === item.id ? "page" : undefined}
        onClick={() => navigate(item.id)} title={item.label}>
        <MonoIcon name={item.icon} /><span>{item.label}</span>
      </button>
    );
  }

  return (
    <div className={`${workspaceFont.className} ws-root`} data-workspace-theme={theme} data-audience={audience}>
      <header className="ws-top">
        <div className="ws-brand" aria-label="VEX Tech Workspace">
          <span className="ws-brand-mark" aria-hidden="true">V</span><strong>VEX TECH</strong>
        </div>
        <nav className="ws-top-tabs" aria-label="Khu vực Workspace">
          {sections.map(({ area, items }) => (
            <button key={area} type="button" aria-current={active.area === area ? "page" : undefined} onClick={() => navigate(items[0].id)}>
              {area}
            </button>
          ))}
        </nav>
        <div className="ws-top-actions">
          {audience === "staff" && <Link href="/dashboard" className="ws-back">← Về CRM</Link>}
          <button type="button" className="ws-icon" onClick={toggleTheme} title={theme === "dark" ? "Giao diện sáng" : "Giao diện tối"}
            aria-label={theme === "dark" ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối"}>
            <MonoIcon name={theme === "dark" ? "sun" : "moon"} />
          </button>
          <button type="button" className="ws-icon" onClick={onSettings} title="Cài đặt" aria-label="Cài đặt Workspace">
            <MonoIcon name="settings" />
          </button>
        </div>
      </header>

      <div className="ws-layout" data-collapsed={collapsed} data-has-drawer={Boolean(drawer)} data-drawer-open={drawerOpen}>
        <aside className="ws-sidebar" aria-label="Điều hướng Workspace">
          <div className="ws-side-tools">
            <button type="button" className="ws-side-link ws-all-apps" onClick={() => setMegaMenu(true)} title="Tất cả ứng dụng" aria-haspopup="dialog" aria-label="Tất cả ứng dụng">
              <MonoIcon name="dashboard" /><span>Tất cả ứng dụng</span>
            </button>
            <button type="button" className="ws-icon ws-collapse" onClick={() => setCollapsed((value) => !value)}
              title={collapsed ? "Mở thanh bên" : "Thu gọn thanh bên"} aria-label={collapsed ? "Mở thanh bên" : "Thu gọn thanh bên"} aria-expanded={!collapsed}>
              <MonoIcon name={collapsed ? "chevron-right" : "chevron-left"} />
            </button>
          </div>
          <nav aria-label={active.area} className="ws-side-nav">
            <div className="ws-side-group">{active.area}</div>
            {active.items.filter((item) => !item.content).map(renderSidebarItem)}
            {active.items.some((item) => item.content) && <div className="ws-side-group">NỘI DUNG</div>}
            {active.items.filter((item) => item.content).map(renderSidebarItem)}
          </nav>
          <button type="button" className="ws-side-link ws-side-settings" onClick={onSettings} title="Cài đặt" aria-label="Cài đặt">
            <MonoIcon name="settings" /><span>Cài đặt</span>
          </button>
        </aside>
        <main className="ws-main" id="noi-dung-chinh">
          {drawer && <button type="button" className="ws-button ws-drawer-toggle" aria-controls="workspace-drawer" aria-expanded={drawerOpen}
            onClick={() => setDrawerOpen((value) => !value)}><MonoIcon name="filter" /> Tiện ích</button>}
          {children}
        </main>
        {drawer && <div className="ws-drawer-slot" id="workspace-drawer">{drawer}</div>}
      </div>

      {megaMenu && <Modal title="Tất cả ứng dụng" onClose={() => setMegaMenu(false)}>
        <div className="ws-mega-menu">
          {sections.map(({ area, items }) => (
            <section className="ws-mega-section" key={area} aria-label={area}>
              <h3>{area}</h3>
              {items.map(renderSidebarItem)}
            </section>
          ))}
        </div>
      </Modal>}
    </div>
  );
}
