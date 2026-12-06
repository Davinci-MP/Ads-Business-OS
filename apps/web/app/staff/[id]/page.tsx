"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ErrorNotice } from "../../../components/admin-ui";
import { StaffFormModal } from "../../../components/StaffFormModal";
import { ExtensionKeyBox } from "../../../components/ExtensionKeyBox";
import { deleteJson, fetchJson, patchJson, putJson } from "../../../lib/api";
import { assignableCustomers, DEFAULT_COMMISSION_PCT } from "../../../lib/assignment.mjs";
import type { Customer } from "../../../types/admin";

type StaffDetail = {
  month: string;
  staff: {
    id: number;
    name: string;
    phone: string | null;
    telegram_chat_id: string | null;
    telegram_username: string | null;
    role_title: string;
    joined_at: string | null;
    base_salary: string;
    status: "ACTIVE" | "INACTIVE";
    note: string | null;
    user_id: number | null;
  };
  income: {
    base_salary: string;
    total_commission: string;
    total_income: string;
    customers_spend: string;
    customers_count: number;
    new_brought_count: number;
  };
  customers: Array<{
    assignment_id: number | null;
    source?: "DIRECT" | "TEAM";
    team_id?: number | null;
    team_name?: string | null;
    company_name?: string | null;
    customer_id: number;
    customer_name: string;
    customer_fee_rate: string;
    acquisition_type: "STAFF_BROUGHT" | "COMPANY_ASSIGNED";
    commission_basis: "ON_SERVICE_FEE" | "ON_SPEND";
    commission_rate: string;
    effective_from: string | null;
    is_new_this_month: boolean;
    note: string | null;
    spend: string;
    service_fee: string;
    meta_error?: string | null;
    commission_amount: string;
    live_accounts: number;
    die_accounts: number;
    total_accounts: number;
  }>;
  customer_teams?: Array<{ team_id: number; team_name: string; company_name: string | null }>;
  team_assignments?: Array<{
    id: number;
    team_id: number;
    team_name: string;
    manage_full_team: boolean;
    commission_basis: "ON_SERVICE_FEE" | "ON_SPEND";
    commission_rate: string;
  }>;
};

type AssignmentDraft = {
  customer_id: number;
  acquisition_type: "STAFF_BROUGHT" | "COMPANY_ASSIGNED";
  commission_basis: "ON_SERVICE_FEE" | "ON_SPEND";
  commission_rate_pct: string;
  effective_from: string;
  note: string;
};

function currentMonthVn() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Ho_Chi_Minh",
    year: "numeric",
    month: "2-digit",
  }).format(new Date());
}

function fmtMoney(val: string | number) {
  return Number(val || 0).toLocaleString("vi-VN", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
}

export default function StaffDetailPage() {
  const params = useParams<{ id: string }>();
  const id = Array.isArray(params.id) ? params.id[0] : params.id;

  const [month, setMonth] = useState(currentMonthVn);
  const [detail, setDetail] = useState<StaffDetail | null>(null);
  const [allCustomers, setAllCustomers] = useState<Customer[]>([]);
  const [allTeams, setAllTeams] = useState<Array<{ id: number; name: string }>>([]);
  const [selectedTeamId, setSelectedTeamId] = useState<number>(0);
  const [teamManageFull, setTeamManageFull] = useState<boolean>(true);
  const [teamBasis, setTeamBasis] = useState<"ON_SERVICE_FEE" | "ON_SPEND">("ON_SERVICE_FEE");
  const [teamRatePct, setTeamRatePct] = useState<string>("20");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);

  const [showEditModal, setShowEditModal] = useState(false);
  const [editName, setEditName] = useState("");
  const [editRole, setEditRole] = useState("");
  const [editJoined, setEditJoined] = useState("");
  const [editSalary, setEditSalary] = useState("0");
  const [editStatus, setEditStatus] = useState<"ACTIVE" | "INACTIVE">("ACTIVE");
  const [editTgChat, setEditTgChat] = useState("");
  const [editTgUser, setEditTgUser] = useState("");
  const [editPhone, setEditPhone] = useState("");
  const [editNote, setEditNote] = useState("");

  const [showAssignModal, setShowAssignModal] = useState(false);
  const [editingCustomerId, setEditingCustomerId] = useState<number | null>(null);
  const [draft, setDraft] = useState<AssignmentDraft>({
    customer_id: 0,
    acquisition_type: "COMPANY_ASSIGNED",
    commission_basis: "ON_SERVICE_FEE",
    commission_rate_pct: DEFAULT_COMMISSION_PCT,
    effective_from: "",
    note: "",
  });

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setError(null);
    const [detRes, custRes, teamRes] = await Promise.allSettled([
      fetchJson<StaffDetail>(`/staff-crm/${id}?month=${encodeURIComponent(month)}`),
      fetchJson<Customer[]>("/customers"),
      fetchJson<{ items: Array<{ id: number; name: string }> }>("/teams"),
    ]);
    if (detRes.status === "fulfilled") {
      setDetail(detRes.value);
    } else {
      setError(detRes.reason instanceof Error ? detRes.reason.message : "Không thể tải hồ sơ nhân viên.");
    }
    if (custRes.status === "fulfilled") {
      setAllCustomers(custRes.value.filter((c) => c.is_active));
    }
    if (teamRes.status === "fulfilled") {
      const items = teamRes.value.items || [];
      setAllTeams(items);
      if (items.length > 0) {
        setSelectedTeamId((prev) => (prev > 0 ? prev : items[0].id));
      }
    }
    setLoading(false);
  }, [id, month]);

  useEffect(() => {
    void load();
  }, [load]);

  const openEditProfile = () => {
    if (!detail) return;
    const s = detail.staff;
    setEditName(s.name);
    setEditRole(s.role_title);
    setEditJoined(s.joined_at || "");
    setEditSalary(s.base_salary);
    setEditStatus(s.status);
    setEditTgChat(s.telegram_chat_id || "");
    setEditTgUser(s.telegram_username || "");
    setEditPhone(s.phone || "");
    setEditNote(s.note || "");
    setModalError(null);
    setShowEditModal(true);
  };

  const saveEditProfile = async (e: FormEvent) => {
    e.preventDefault();
    if (!id || saving) return;
    setSaving(true);
    setModalError(null);
    try {
      await patchJson(`/staff-crm/${id}`, {
        name: editName.trim(),
        role_title: editRole.trim() || "CSKH",
        joined_at: editJoined || null,
        base_salary: editSalary.trim() || "0",
        status: editStatus,
        telegram_chat_id: editTgChat.trim() || null,
        telegram_username: editTgUser.trim().replace(/^@/, "") || null,
        phone: editPhone.trim() || null,
        note: editNote.trim() || null,
      });
      setShowEditModal(false);
      await load();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "Không thể cập nhật nhân viên.");
    } finally {
      setSaving(false);
    }
  };

  const openAssignModal = (existingRow?: StaffDetail["customers"][number]) => {
    setModalError(null);
    setEditingCustomerId(existingRow?.customer_id ?? null);
    if (existingRow) {
      setDraft({
        customer_id: existingRow.customer_id,
        acquisition_type: existingRow.acquisition_type,
        commission_basis: existingRow.commission_basis,
        commission_rate_pct: String(Number(existingRow.commission_rate) * 100),
        effective_from: existingRow.effective_from || "",
        note: existingRow.note || "",
      });
    } else {
      const firstUnassigned = assignableCustomers(allCustomers, detail?.customers || [])[0];
      setDraft({
        customer_id: firstUnassigned?.id ?? 0,
        acquisition_type: "COMPANY_ASSIGNED",
        commission_basis: "ON_SERVICE_FEE",
        commission_rate_pct: DEFAULT_COMMISSION_PCT,
        effective_from: new Date().toISOString().slice(0, 10),
        note: "",
      });
    }
    setShowAssignModal(true);
  };

  const saveAssignment = async (e: FormEvent) => {
    e.preventDefault();
    if (!id || !detail || saving || !draft.customer_id) return;
    setSaving(true);
    setModalError(null);
    try {
      const pct = Number(draft.commission_rate_pct);
      if (!Number.isFinite(pct) || pct < 0 || pct > 100) {
        throw new Error("Tỷ lệ hoa hồng phải từ 0 đến 100%.");
      }
      const rateDecimal = (pct / 100).toFixed(4);
      const nextAssignments = detail.customers
        .filter((c) => c.source !== "TEAM" && c.customer_id !== draft.customer_id)
        .map((c) => ({
          customer_id: c.customer_id,
          acquisition_type: c.acquisition_type,
          commission_basis: c.commission_basis,
          commission_rate: c.commission_rate,
          effective_from: c.effective_from || null,
          note: c.note || null,
        }));
      nextAssignments.push({
        customer_id: draft.customer_id,
        acquisition_type: draft.acquisition_type,
        commission_basis: draft.commission_basis,
        commission_rate: rateDecimal,
        effective_from: draft.effective_from || null,
        note: draft.note.trim() || null,
      });
      await putJson(`/staff-crm/${id}/customers`, { assignments: nextAssignments });
      setShowAssignModal(false);
      await load();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "Không thể gán khách hàng.");
    } finally {
      setSaving(false);
    }
  };

  const unassignCustomer = async (customerId: number) => {
    if (!id || saving) return;
    setSaving(true);
    try {
      await deleteJson(`/staff-crm/${id}/customers/${customerId}`);
      await load();
    } finally {
      setSaving(false);
    }
  };

  const addTeamAssignment = async (e: FormEvent) => {
    e.preventDefault();
    if (!id || !detail || saving || !selectedTeamId) return;
    setSaving(true);
    setError(null);
    try {
      const pct = Number(teamRatePct);
      if (!Number.isFinite(pct) || pct < 0 || pct > 100) {
        throw new Error("Tỷ lệ hoa hồng Team phải từ 0 đến 100%.");
      }
      const rateDecimal = Number((pct / 100).toFixed(4));
      const existing = (detail.team_assignments || []).filter((t) => t.team_id !== selectedTeamId);
      const nextTeams = [
        ...existing.map((t) => ({
          team_id: t.team_id,
          manage_full_team: t.manage_full_team,
          commission_basis: t.commission_basis,
          commission_rate: Number(t.commission_rate),
        })),
        {
          team_id: selectedTeamId,
          manage_full_team: teamManageFull,
          commission_basis: teamBasis,
          commission_rate: rateDecimal,
        },
      ];
      await putJson(`/staff-crm/${id}/teams`, { team_assignments: nextTeams });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể gán Team cho nhân viên.");
    } finally {
      setSaving(false);
    }
  };

  const removeTeamAssignment = async (teamId: number) => {
    if (!id || !detail || saving) return;
    setSaving(true);
    setError(null);
    try {
      const nextTeams = (detail.team_assignments || [])
        .filter((t) => t.team_id !== teamId)
        .map((t) => ({
          team_id: t.team_id,
          manage_full_team: t.manage_full_team,
          commission_basis: t.commission_basis,
          commission_rate: Number(t.commission_rate),
        }));
      await putJson(`/staff-crm/${id}/teams`, { team_assignments: nextTeams });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể gỡ Team.");
    } finally {
      setSaving(false);
    }
  };

  if (error) {
    return (
      <div className="space-y-4">
        <ErrorNotice message={error} retry={() => void load()} />
        <Link href="/staff" className="btn">
          ← Danh sách nhân viên
        </Link>
      </div>
    );
  }

  if (loading && !detail) {
    return <p className="loading">Đang tải hồ sơ nhân viên…</p>;
  }
  if (!detail) return null;

  const s = detail.staff;
  const inc = detail.income;

  return (
    <div className="w-full space-y-5">
      {/* Tầng 1: Header hồ sơ nhân viên */}
      <header className="rounded-xl border border-slate-300 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
        <div className="flex flex-col justify-between gap-4 lg:flex-row lg:items-center">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-xs font-bold tabular-nums dark:bg-slate-800">
                #{s.id}
              </span>
              <h1 className="m-0 text-2xl font-black tracking-tight">{s.name}</h1>
              <span className={`pill ${s.status === "ACTIVE" ? "good" : "warn"}`}>
                {s.status === "ACTIVE" ? "Đang làm" : "Ngừng hoạt động"}
              </span>
              <span className="rounded-full border border-blue-200 bg-blue-50 px-2.5 py-0.5 text-xs font-bold text-blue-700 dark:border-blue-800 dark:bg-blue-950/60 dark:text-blue-300">
                {s.role_title}
              </span>
            </div>
            <ExtensionKeyBox staffId={s.id} />
            <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600 tabular-nums dark:text-slate-300">
              <span>Ngày vào làm: <strong>{s.joined_at || "Chưa cập nhật"}</strong></span>
              {!!detail.customer_teams?.length && (
                <span>Team theo khách phụ trách: <strong>{detail.customer_teams.map((t) => t.team_name).join(", ")}</strong></span>
              )}
              <span>·</span>
              <span>
                Telegram:{" "}
                <strong>
                  {s.telegram_username ? `@${s.telegram_username}` : "Chưa có username"}
                </strong>{" "}
                {s.telegram_chat_id ? `(Chat ID: ${s.telegram_chat_id})` : "(Chưa gắn Chat ID)"}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              type="month"
              aria-label="Chọn tháng"
              value={month}
              onChange={(e) => setMonth(e.target.value)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-semibold tabular-nums dark:border-slate-700 dark:bg-slate-900"
            />
            <Link href="/staff" className="btn">
              ← Danh sách nhân viên
            </Link>
            <button type="button" className="btn" onClick={openEditProfile}>
              Chỉnh sửa hồ sơ
            </button>
            <button type="button" className="btn primary" onClick={() => openAssignModal()}>
              + Gán khách hàng
            </button>
          </div>
        </div>
      </header>

      {/* Tầng 2: Hàng 4 KPI tháng */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <article className="rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-500">Lương cứng</p>
          <div className="mt-2 text-2xl font-black text-slate-900 tabular-nums dark:text-slate-50">
            {fmtMoney(inc.base_salary)}
          </div>
          <p className="mt-1 text-xs text-slate-500">Cố định theo tháng</p>
        </article>

        <article className="rounded-xl border border-amber-300 bg-white p-4 shadow-sm dark:border-amber-900/60 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-500">Hoa hồng từ khách ({month})</p>
          <div className="mt-2 text-2xl font-black text-[#f59e0b] tabular-nums">
            {fmtMoney(inc.total_commission)}
          </div>
          <p className="mt-1 text-xs text-slate-500 tabular-nums">
            Tổng chi tiêu khách: {fmtMoney(inc.customers_spend)}
          </p>
        </article>

        <article className="rounded-xl border border-blue-300 bg-white p-4 shadow-sm dark:border-blue-900/60 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-500">Tổng thu nhập dự kiến</p>
          <div className="mt-2 text-2xl font-black text-[#0070f3] tabular-nums">
            {fmtMoney(inc.total_income)}
          </div>
          <p className="mt-1 text-xs text-slate-500">Lương cứng + Hoa hồng</p>
        </article>

        <article className="rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-500">Khách quản lý / Mới mang về</p>
          <div className="mt-2 text-2xl font-black text-emerald-600 tabular-nums">
            {inc.customers_count} khách{" "}
            <span className="text-base font-bold text-slate-500">/ +{inc.new_brought_count} mới</span>
          </div>
          <p className="mt-1 text-xs text-slate-500">Đồng bộ tự động với Bot Telegram</p>
        </article>
      </div>

      {/* Tầng 3: Bảng khách hàng đang quản lý & Chia sẻ % phí */}
      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2 className="text-lg font-extrabold">Khách hàng đang quản lý &amp; Chia sẻ % phí</h2>
            <p className="text-xs">
              Cấu hình nguồn khách, cơ chế tính hoa hồng và tỷ lệ chia sẻ cho từng khách hàng.
            </p>
          </div>
          <button type="button" className="btn primary" onClick={() => openAssignModal()}>
            + Gán khách hàng
          </button>
        </div>

        {detail.customers.length === 0 ? (
          <p className="py-6 text-center text-sm text-slate-500">
            Nhân viên này chưa được gán khách hàng nào. Bấm &quot;+ Gán khách hàng&quot; để thêm.
          </p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Khách hàng</th>
                  <th>Công ty</th>
                  <th>Nguồn khách</th>
                  <th>TKQC</th>
                  <th className="text-right">Chi tiêu ({month})</th>
                  <th className="text-right">Phí dịch vụ</th>
                  <th>% Chia sẻ NV</th>
                  <th className="text-right">Hoa hồng NV</th>
                  <th>Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {detail.customers.map((row) => (
                  <tr key={`${row.source || "DIRECT"}-${row.customer_id}`}>
                    <td>
                      <Link href={`/customers/${row.customer_id}`}>
                        <strong>{row.customer_name}</strong>
                      </Link>
                      <small className="table-muted tabular-nums">
                        #{row.customer_id} · Phí khách {(Number(row.customer_fee_rate) * 100).toFixed(2)}%
                      </small>
                    </td>
                    <td>{row.company_name || "—"}</td>
                    <td>
                      <div className="flex flex-wrap gap-1">
                        <span className={`pill ${row.acquisition_type === "STAFF_BROUGHT" ? "good" : "warn"}`}>
                          {row.acquisition_type === "STAFF_BROUGHT" ? "NV mang về" : "Công ty giao"}
                        </span>
                        <span className={`pill ${row.source === "TEAM" ? "good" : ""}`}>
                          {row.source === "TEAM"
                            ? `Theo Team${row.team_name ? `: ${row.team_name}` : ""}`
                            : row.team_name || "—"}
                        </span>
                      </div>
                      {row.is_new_this_month && (
                        <small className="table-muted text-emerald-600">Mới tháng {month}</small>
                      )}
                    </td>
                    <td className="tabular-nums">
                      <span className="text-emerald-600 font-bold">{row.live_accounts} LIVE</span>
                      {row.die_accounts > 0 && <span className="text-rose-600"> · {row.die_accounts} DIE</span>}
                    </td>
                    <td className="mono text-right tabular-nums">{fmtMoney(row.spend)}{row.meta_error && <small className="block text-amber-700">{row.meta_error}</small>}</td>
                    <td className="mono text-right tabular-nums">{fmtMoney(row.service_fee)}</td>
                    <td className="tabular-nums">
                      <strong>{(Number(row.commission_rate) * 100).toFixed(2)}%</strong>
                      <small className="table-muted">
                        {row.commission_basis === "ON_SPEND" ? "Trên chi tiêu Meta" : "Trên phí dịch vụ"}
                      </small>
                    </td>
                    <td className="mono text-right font-extrabold text-[#0070f3] tabular-nums">
                      {fmtMoney(row.commission_amount)}
                    </td>
                    <td>
                      <div className="page-actions">
                        <button type="button" className="btn" onClick={() => openAssignModal(row)}>
                          {row.source === "TEAM" ? "Ghi đè % riêng" : "Sửa %"}
                        </button>
                        {row.source !== "TEAM" && (
                          <button
                            type="button"
                            className="btn danger"
                            disabled={saving}
                            onClick={() => void unassignCustomer(row.customer_id)}
                          >
                            Gỡ
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="admin-panel space-y-3">
        <div className="admin-panel-header">
          <div>
            <h2>Quản lý theo Team / Công ty</h2>
            <p className="table-muted">
              Bật &ldquo;Quản lý toàn bộ Team&rdquo; để tự động áp dụng cho mọi khách thuộc Team (kể cả khách thêm mới) và cấp quyền Telegram Bot theo Team. Cấu hình riêng từng khách phía trên sẽ tự động ghi đè tỷ lệ Team.
            </p>
          </div>
        </div>

        {(detail.team_assignments || []).length > 0 && (
          <div className="table-wrap w-full min-w-0 overflow-x-auto">
            <table className="min-w-[640px]">
              <thead>
                <tr>
                  <th>Team / Công ty</th>
                  <th>Phạm vi</th>
                  <th>Cách tính hoa hồng</th>
                  <th>% Chia sẻ mặc định Team</th>
                  <th>Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {(detail.team_assignments || []).map((t) => (
                  <tr key={t.id || t.team_id}>
                    <td>
                      <strong>{t.team_name}</strong>
                      <small className="table-muted">Team #{t.team_id}</small>
                    </td>
                    <td>
                      <span className={`pill ${t.manage_full_team ? "good" : "warn"}`}>
                        {t.manage_full_team ? "Quản lý toàn bộ Team" : "Chỉ ghi nhận thuộc Team"}
                      </span>
                    </td>
                    <td>
                      {t.commission_basis === "ON_SPEND" ? "Trên chi tiêu Meta" : "Trên phí dịch vụ"}
                    </td>
                    <td className="tabular-nums font-bold">
                      {(Number(t.commission_rate) * 100).toFixed(2)}%
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn danger"
                        disabled={saving}
                        onClick={() => void removeTeamAssignment(t.team_id)}
                      >
                        Gỡ Team
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <form className="admin-form grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5 items-end" onSubmit={(e) => void addTeamAssignment(e)}>
          <label>
            Team / Công ty
            <select
              value={selectedTeamId}
              onChange={(e) => setSelectedTeamId(Number(e.target.value))}
            >
              {allTeams.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name} (#{t.id})
                </option>
              ))}
            </select>
          </label>
          <label>
            Cơ sở tính %
            <select
              value={teamBasis}
              onChange={(e) => setTeamBasis(e.target.value as "ON_SERVICE_FEE" | "ON_SPEND")}
            >
              <option value="ON_SERVICE_FEE">Trên phí dịch vụ</option>
              <option value="ON_SPEND">Trên chi tiêu Meta</option>
            </select>
          </label>
          <label>
            % Chia sẻ mặc định
            <input
              type="number"
              min="0"
              max="100"
              step="0.01"
              value={teamRatePct}
              onChange={(e) => setTeamRatePct(e.target.value)}
            />
          </label>
          <label className="flex items-center gap-2 pb-2">
            <input
              type="checkbox"
              checked={teamManageFull}
              onChange={(e) => setTeamManageFull(e.target.checked)}
            />
            <span>Quản lý toàn bộ Team</span>
          </label>
          <div>
            <button type="submit" className="btn primary w-full" disabled={saving || !selectedTeamId}>
              {saving ? "Đang lưu…" : "Lưu gán Team"}
            </button>
          </div>
        </form>
      </section>

      {showEditModal && (
        <StaffFormModal title="Chỉnh sửa hồ sơ nhân viên" onClose={() => { if (!saving) setShowEditModal(false); }} onSubmit={(e) => void saveEditProfile(e)}
          footer={<><button type="button" className="btn" disabled={saving} onClick={() => setShowEditModal(false)}>Hủy</button><button type="submit" className="btn primary" disabled={saving}>{saving ? "Đang lưu…" : "Lưu thay đổi"}</button></>}>
            <div className="form-grid">
              <label>
                Họ tên nhân viên
                <input required maxLength={200} value={editName} onChange={(e) => setEditName(e.target.value)} />
              </label>
              <label>
                Vai trò
                <input required maxLength={64} value={editRole} onChange={(e) => setEditRole(e.target.value)} />
              </label>
            </div>
            <div className="form-grid">
              <label>
                Ngày vào làm
                <input type="date" value={editJoined} onChange={(e) => setEditJoined(e.target.value)} />
              </label>
              <label>
                Lương cứng
                <input type="number" min="0" step="0.01" value={editSalary} onChange={(e) => setEditSalary(e.target.value)} />
              </label>
            </div>
            <div className="form-grid">
              <label>
                Telegram Chat ID
                <input maxLength={64} value={editTgChat} onChange={(e) => setEditTgChat(e.target.value)} />
              </label>
              <label>
                Telegram @username
                <input maxLength={64} value={editTgUser} onChange={(e) => setEditTgUser(e.target.value)} />
              </label>
            </div>
            <div className="form-grid">
              <label>
                Số điện thoại
                <input maxLength={64} value={editPhone} onChange={(e) => setEditPhone(e.target.value)} />
              </label>
              <label>
                Trạng thái
                <select value={editStatus} onChange={(e) => setEditStatus(e.target.value as "ACTIVE" | "INACTIVE")}>
                  <option value="ACTIVE">Đang làm (ACTIVE)</option>
                  <option value="INACTIVE">Ngừng hoạt động (INACTIVE)</option>
                </select>
              </label>
            </div>
            <label>
              Ghi chú
              <input value={editNote} onChange={(e) => setEditNote(e.target.value)} />
            </label>
            <ErrorNotice message={modalError} />
        </StaffFormModal>
      )}

      {showAssignModal && (
        <StaffFormModal title="Gán khách hàng & chia sẻ hoa hồng" onClose={() => { if (!saving) setShowAssignModal(false); }} onSubmit={(e) => void saveAssignment(e)}
          footer={<><button type="button" className="btn" disabled={saving} onClick={() => setShowAssignModal(false)}>Hủy</button><button type="submit" className="btn primary" disabled={saving || !draft.customer_id}>{saving ? "Đang lưu…" : "Lưu phân công"}</button></>}>
            <label>
              Khách hàng
              <select
                required
                value={draft.customer_id}
                onChange={(e) => setDraft((p) => ({ ...p, customer_id: Number(e.target.value) }))}
              >
                <option value={0}>-- Chọn khách hàng --</option>
                {assignableCustomers(allCustomers, detail.customers, editingCustomerId).map((c) => (
                  <option key={c.id} value={c.id}>
                    #{c.id} {c.name}
                  </option>
                ))}
              </select>
            </label>
            <div className="form-grid">
              <label>
                Nguồn khách
                <select
                  value={draft.acquisition_type}
                  onChange={(e) =>
                    setDraft((p) => ({
                      ...p,
                      acquisition_type: e.target.value as "STAFF_BROUGHT" | "COMPANY_ASSIGNED",
                    }))
                  }
                >
                  <option value="COMPANY_ASSIGNED">Công ty giao (COMPANY_ASSIGNED)</option>
                  <option value="STAFF_BROUGHT">Khách NV mang về (STAFF_BROUGHT)</option>
                </select>
              </label>
              <label>
                Cơ chế tính hoa hồng
                <select
                  value={draft.commission_basis}
                  onChange={(e) =>
                    setDraft((p) => ({
                      ...p,
                      commission_basis: e.target.value as "ON_SERVICE_FEE" | "ON_SPEND",
                    }))
                  }
                >
                  <option value="ON_SERVICE_FEE">% trên Phí dịch vụ</option>
                  <option value="ON_SPEND">% trên Chi tiêu Meta</option>
                </select>
              </label>
            </div>
            <div className="form-grid">
              <label>
                Tỷ lệ hoa hồng (%)
                <input
                  required
                  type="number"
                  min="0"
                  max="100"
                  step="0.01"
                  value={draft.commission_rate_pct}
                  onChange={(e) => setDraft((p) => ({ ...p, commission_rate_pct: e.target.value }))}
                />
              </label>
              <label>
                Ngày bắt đầu áp dụng
                <input
                  type="date"
                  value={draft.effective_from}
                  onChange={(e) => setDraft((p) => ({ ...p, effective_from: e.target.value }))}
                />
              </label>
            </div>
            <label>
              Ghi chú
              <input value={draft.note} onChange={(e) => setDraft((p) => ({ ...p, note: e.target.value }))} />
            </label>
            <ErrorNotice message={modalError} />
        </StaffFormModal>
      )}
    </div>
  );
}
