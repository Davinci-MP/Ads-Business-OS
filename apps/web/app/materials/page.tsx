"use client";

import { useEffect, useState } from "react";
import { hasUserPermission, isAdminUser, readStoredAuthUser } from "../../lib/rbac";
import { visibleTabIds } from "../../lib/materials.mjs";
import AuditTab from "./audit-tab";
import AssignmentsTab from "./assignments-tab";
import ReportTab from "./report-tab";
import SalesTab from "./sales-tab";
import StaffAccessModal from "./staff-access-modal";
import StockTab from "./stock-tab";
import ViasTab from "./vias-tab";

type TabId = "report" | "sales" | "vias" | "assignments" | "stock" | "audit";
const ALL_TABS: Array<{ id: TabId; label: string }> = [
  { id: "report", label: "1. Báo cáo & Công nợ" },
  { id: "sales", label: "2. Bán hàng" },
  { id: "vias", label: "3. Kho VIA" },
  { id: "assignments", label: "4. Cấp phát TKQC" },
  { id: "stock", label: "5. Nhập hàng & Vốn quỹ" },
  { id: "audit", label: "6. Nhật ký" },
];

export default function MaterialsPage() {
  const [admin, setAdmin] = useState<boolean | null>(null);
  const [manager, setManager] = useState(false);
  const [tab, setTab] = useState<TabId>("sales");
  const [showAccess, setShowAccess] = useState(false);
  useEffect(() => {
    const user = readStoredAuthUser();
    const isAdmin = isAdminUser(user);
    const canManage = hasUserPermission(user, "can_manage_materials");
    setAdmin(isAdmin);
    setManager(canManage);
    if (canManage) setTab("report");
  }, []);
  if (admin === null) return <div className="p-6 text-sm">Đang tải Kho nguyên liệu…</div>;
  const allowed = visibleTabIds({ admin, manager });
  const tabs = ALL_TABS.filter((t) => allowed.includes(t.id));
  if (!manager) return <div className="p-6 text-sm">Bạn chưa được cấp quyền dùng Kho & Bán nguyên liệu. Liên hệ OWNER/ADMIN.</div>;

  return <main className="space-y-4 p-4 text-slate-900">
    <div className="flex items-start justify-between gap-3">
      <div>
        <h1 className="text-lg font-bold">Kho & Bán nguyên liệu</h1>
        <p className="text-xs text-slate-500">Bán VIA / TKQC / Page, theo dõi nhập hàng và vốn quỹ. Khách lẻ nằm trong danh bạ riêng, không lẫn vào danh sách khách CRM.</p>
      </div>
      {admin && <button type="button" className="btn" onClick={() => setShowAccess(true)}>Phân quyền nhân viên</button>}
    </div>
    {showAccess && <StaffAccessModal onClose={() => setShowAccess(false)} />}
    <nav className="flex flex-wrap gap-2" aria-label="Kho nguyên liệu">
      {tabs.map((t) => <button key={t.id} type="button" className={`btn ${tab === t.id ? "primary" : ""}`} onClick={() => setTab(t.id)}>{t.label}</button>)}
    </nav>
    <section className="rounded-xl border border-slate-200 bg-white p-4">
      {tab === "report" && <ReportTab />}
      {tab === "sales" && <SalesTab isAdmin={manager} />}
      {tab === "vias" && <ViasTab isAdmin={manager} />}
      {tab === "assignments" && <AssignmentsTab />}
      {tab === "stock" && <StockTab />}
      {tab === "audit" && admin && <AuditTab />}
    </section>
  </main>;
}
