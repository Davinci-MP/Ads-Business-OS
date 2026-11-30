"use client";

import Link from "next/link";
import { useState } from "react";
import { moneyText } from "../../lib/admin-utils.mjs";
import type { AdsCheckSummary } from "../../lib/api";
import { MonoIcon } from "../mono-icon";
import { workspaceApps } from "./catalog";
import { initials, type WorkspaceAudience, type WorkspaceIdentity, type WorkspaceView } from "./types";

const number = new Intl.NumberFormat("vi-VN");

function searchable(text: string) {
  return text.toLocaleLowerCase("vi").normalize("NFD").replace(/\p{Diacritic}/gu, "").replaceAll("đ", "d");
}

export function WorkspaceHome({ audience, user, accountSummary, bmCount, busy, hideCurrency, onNavigate }: {
  audience: WorkspaceAudience;
  user: WorkspaceIdentity;
  accountSummary?: AdsCheckSummary;
  bmCount?: number;
  busy: boolean;
  hideCurrency: boolean;
  onNavigate: (view: WorkspaceView) => void;
}) {
  const [search, setSearch] = useState("");
  const query = searchable(search.trim());
  const apps = workspaceApps.filter((app) => (audience === "staff" || app.area !== "CLONE")
    && searchable(`${app.label} ${app.description}`).includes(query));

  function money(metric: "total_spend" | "balance") {
    if (hideCurrency) return ["••••"];
    if (!accountSummary) return ["—"];
    const breakdown = Object.entries(accountSummary.currency_breakdown ?? {});
    if (breakdown.length) return breakdown.map(([currency, amounts]) => moneyText(amounts[metric], currency));
    return [moneyText(metric === "balance" ? accountSummary.total_balance : accountSummary.total_spend, accountSummary.primary_currency)];
  }

  const stats = [
    { label: "Tài khoản quảng cáo", value: accountSummary ? `${number.format(accountSummary.total_accounts_count)} TKQC` : "—",
      icon: "account", gradient: "from-emerald-600 to-teal-500", view: "accounts" },
    { label: "Tổng đã tiêu", value: money("total_spend"), icon: "analytics", gradient: "from-orange-500 to-amber-500", view: "accounts" },
    { label: "Số dư hiện có", value: money("balance"), icon: "account", gradient: "from-violet-600 to-purple-500", view: "accounts" },
    { label: "Business Manager & Hỗ trợ", value: bmCount === undefined ? "—" : `${number.format(bmCount)} BM theo VIA`,
      icon: "business", gradient: "from-[#0754C3] to-[#1597EF]", view: "bm" },
  ] as const;

  return (
    <div className="ws-home max-w-5xl mx-auto p-6 space-y-5" aria-busy={busy}>
      <div className="ws-greeting">
        <div className="ws-greeting-user">
          <span className="ws-greeting-avatar">{initials(user.name)}</span>
          <div><h1>Xin chào, {user.name}!</h1><span className="ws-greeting-status">{user.detail}</span></div>
        </div>
        <div className="ws-home-health">
          <span className="ws-crown"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true"><path d="m3 7 5 4 4-6 4 6 5-4-2 12H5L3 7Z" /></svg></span>
          <div><strong>FBP ADS Workspace</strong><small>{busy ? "Đang tải dữ liệu" : accountSummary ? "Dữ liệu ADS đã sẵn sàng" : "Chưa có dữ liệu ADS"}</small></div>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {stats.map((stat) => (
          <button key={stat.label} type="button" className={`ws-home-stat bg-gradient-to-r ${stat.gradient}`} onClick={() => onNavigate(stat.view)}>
            <span className="ws-stat-icon"><MonoIcon name={stat.icon} /></span>
            <span className="ws-stat-copy"><span>{stat.label}</span><strong className="ws-numeric">
              {typeof stat.value === "string" ? stat.value : stat.value.map((amount, index) => <span key={index}>{amount}</span>)}
            </strong>
              {stat.view === "bm" && <small>Mở nhanh BM ↗</small>}
            </span>
          </button>
        ))}
      </div>

      <section className="ws-home-telegram rounded-2xl bg-gradient-to-r from-[#0754C3] via-[#0E7AD1] to-[#1597EF] p-5 text-white">
        <div className="ws-telegram-copy">
          <span className="ws-telegram-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true"><path d="m3 11 18-7-6 17-4-7-8-3Zm8 3L21 4" /></svg></span>
          <div><h2>Kết nối Telegram Bot để xem báo cáo ngày và yêu cầu hỗ trợ nhanh</h2>
            <p>Dùng /tk hoặc /baocao trên bot đã kết nối để xem tài khoản và báo cáo của bạn.</p>
          </div>
        </div>
        <Link className="ws-telegram-link" href="/telegram">Mở kênh Telegram →</Link>
      </section>

      <label className="ws-search ws-home-search rounded-xl">
        <MonoIcon name="search" />
        <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Tìm kiếm ứng dụng…" aria-label="Tìm kiếm ứng dụng" />
      </label>

      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3.5" aria-label="Ứng dụng FBP ADS">
        {apps.map((app) => (
          <article className="ws-app-card rounded-2xl p-4" key={app.id}>
            <div className="ws-app-card-top"><span className="ws-app-icon" data-tone={app.tone}><MonoIcon name={app.icon} /></span>
              <span className="ws-app-badge">{app.view === "groups" || app.view === "page-content" ? "Danh mục" : "Workspace"}</span>
            </div>
            <h2>{app.label}</h2>
            <p>{app.description}</p>
            <button type="button" className="ws-app-visit" aria-label={`Truy cập ứng dụng ${app.label}`} onClick={() => onNavigate(app.view)}>
              Truy cập ứng dụng ↗
            </button>
          </article>
        ))}
        {!apps.length && <p className="ws-drawer-empty">Không tìm thấy ứng dụng phù hợp.</p>}
      </section>
    </div>
  );
}
