"use client";

import { useCallback, useEffect, useState } from "react";
import { MonoIcon } from "@/components/mono-icon";
import { STAFF_PERMISSION_OPTIONS } from "@/lib/rbac";
import { staffAuditCsv, type StaffAuditLog } from "@/lib/staff-audit";
import { apiFetch } from "@/lib/api";
import { formatApiError, usernameProblem } from "@/lib/api-error.mjs";
import { CompactMultiSelectList } from "./CompactMultiSelectList";
import { StaffFormModal } from "./StaffFormModal";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
const ROLES = ["OWNER", "ADMIN", "STAFF_OPS", "STAFF_SUPPORT", "ACCOUNTANT"] as const;
type StaffRole = (typeof ROLES)[number];

type Staff = {
  id: number;
  username: string;
  full_name: string | null;
  email: string | null;
  role: StaffRole;
  assigned_customer_ids: number[];
  team_ids: number[];
  permissions: string[];
  crm_staff_id: number | null;
  is_active: boolean;
  last_login_at: string | null;
  created_at: string | null;
};

type Customer = { id: number; name: string };
type Team = { id: number; name: string };
type CrmProfile = { id: number; name: string; user_id: number | null; status: string; assigned_customer_ids: number[]; team_ids: number[] };
type StaffDraft = {
  username: string;
  full_name: string;
  email: string;
  password: string;
  role: StaffRole;
  assigned_customer_ids: number[];
  team_ids: number[];
  permissions: string[];
  crm_staff_id: number | null;
  create_crm_profile: boolean;
};

const EMPTY_DRAFT: StaffDraft = {
  username: "",
  full_name: "",
  email: "",
  password: "",
  role: "STAFF_SUPPORT",
  assigned_customer_ids: [],
  team_ids: [],
  permissions: [],
  crm_staff_id: null,
  create_crm_profile: true,
};

async function staffRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Content-Type", "application/json");
  const response = await apiFetch(`${API_BASE}/api/v1${path}`, { ...options, headers, cache: "no-store" });
  const body: unknown = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(formatApiError(response.status, body));
  return body as T;
}

function toDraft(staff?: Staff): StaffDraft {
  if (!staff) return { ...EMPTY_DRAFT };
  return {
    username: staff.username,
    full_name: staff.full_name || "",
    email: staff.email || "",
    password: "",
    role: staff.role,
    assigned_customer_ids: staff.assigned_customer_ids || [],
    team_ids: staff.team_ids || [],
    permissions: staff.permissions || [],
    crm_staff_id: staff.crm_staff_id,
    create_crm_profile: false,
  };
}

export default function StaffAccessManager({ accessRequest, onSaved }: {
  accessRequest?: { crmStaffId: number } | null;
  onSaved?: () => void | Promise<void>;
}) {
  const [staff, setStaff] = useState<Staff[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [teams, setTeams] = useState<Team[]>([]);
  const [crmProfiles, setCrmProfiles] = useState<CrmProfile[]>([]);
  const [exportingLogs, setExportingLogs] = useState(false);
  const [editing, setEditing] = useState<Staff | "new" | null>(null);
  const [draft, setDraft] = useState<StaffDraft>({ ...EMPTY_DRAFT });
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ text: string; error?: boolean } | null>(null);

  const load = useCallback(async () => {
    try {
      setBusy(true);
      const [staffRows, customerRows, teamRows] = await Promise.all([
        staffRequest<Staff[]>("/staff"),
        staffRequest<Customer[]>("/customers"),
        staffRequest<{ items: Team[] }>("/teams"),
      ]);
      setStaff(staffRows);
      setCustomers(customerRows);
      setTeams(teamRows.items);
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không tải được dữ liệu nhân sự.", error: true });
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const downloadAuditLogs = async () => {
    setExportingLogs(true);
    try {
      const logs = await staffRequest<StaffAuditLog[]>("/staff/audit-logs");
      const url = URL.createObjectURL(new Blob([staffAuditCsv(logs)], { type: "text/csv;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `nhat-ky-thao-tac-${new Date().toISOString().slice(0, 10)}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setFeedback({ text: `Đã xuất ${logs.length} sự kiện mới nhất.` });
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không tải được nhật ký thao tác.", error: true });
    } finally {
      setExportingLogs(false);
    }
  };

  const openEditor = useCallback(async (value: Staff | "new", crmStaffId?: number) => {
    setFeedback(null);
    setBusy(true);
    try {
      const [profiles, accounts] = await Promise.all([
        staffRequest<CrmProfile[]>("/staff-crm/access-profiles"), staffRequest<Staff[]>("/staff"),
      ]);
      setCrmProfiles(profiles); setStaff(accounts);
      const profile = profiles.find((p) => p.id === (crmStaffId ?? (value === "new" ? null : value.crm_staff_id)));
      if (crmStaffId && !profile) throw new Error("Không tìm thấy hồ sơ CRM. Hãy tải lại danh sách.");
      const account = profile?.user_id ? accounts.find((a) => a.id === profile.user_id) : value === "new" ? undefined : value;
      if (profile?.user_id && !account) throw new Error("Không tìm thấy tài khoản đã liên kết.");
      setEditing(account || "new");
      setDraft({ ...toDraft(account), ...(profile ? {
        crm_staff_id: profile.id, create_crm_profile: false, full_name: profile.name,
        team_ids: profile.team_ids, assigned_customer_ids: profile.assigned_customer_ids,
      } : {}) });
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không mở được phân quyền nhân viên.", error: true });
    } finally { setBusy(false); }
  }, []);

  useEffect(() => {
    if (accessRequest) void openEditor("new", accessRequest.crmStaffId);
  }, [accessRequest, openEditor]);

  const selectCrmProfile = (crmStaffId: number) => {
    const profile = crmProfiles.find((p) => p.id === crmStaffId);
    setDraft((current) => ({ ...current, crm_staff_id: profile?.id || null,
      create_crm_profile: !profile && editing === "new", full_name: profile?.name || "",
      assigned_customer_ids: profile?.assigned_customer_ids || [], team_ids: profile?.team_ids || [],
    }));
  };

  const selectedProfile = crmProfiles.find((p) => p.id === draft.crm_staff_id);
  const linkingProfile = !!selectedProfile && (editing === "new" || !editing?.crm_staff_id);

  const selectExistingAccount = (accountId: number) => {
    if (!selectedProfile) return;
    const account = staff.find((row) => row.id === accountId);
    setEditing(account || "new");
    setDraft({ ...toDraft(account), crm_staff_id: selectedProfile.id, create_crm_profile: false,
      full_name: selectedProfile.name, assigned_customer_ids: selectedProfile.assigned_customer_ids, team_ids: selectedProfile.team_ids });
  };

  const usernameError = editing === "new" ? usernameProblem(draft.username) : "";

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (usernameError) {
      setFeedback({ text: usernameError, error: true });
      return;
    }
    try {
      setBusy(true);
      if (editing === "new") {
        await staffRequest<Staff>("/staff", { method: "POST", body: JSON.stringify(draft) });
        setFeedback({ text: "Đã tạo nhân viên và lưu phân quyền." });
      } else if (editing) {
        const payload = { ...draft, username: undefined, password: draft.password || undefined, crm_staff_id: draft.crm_staff_id ?? undefined };
        await staffRequest<Staff>(`/staff/${editing.id}`, { method: "PATCH", body: JSON.stringify(payload) });
        setFeedback({ text: "Đã lưu vai trò, khách hàng phụ trách và thông tin nhân viên." });
      }
      setEditing(null);
      await load();
      await onSaved?.();
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không lưu được nhân viên.", error: true });
    } finally {
      setBusy(false);
    }
  };

  const toggleActive = async (row: Staff) => {
    try {
      setBusy(true);
      await staffRequest(`/staff/${row.id}`, { method: "PATCH", body: JSON.stringify({ is_active: !row.is_active }) });
      setFeedback({ text: row.is_active ? "Đã khóa nhân viên." : "Đã mở khóa nhân viên." });
      await load();
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không đổi được trạng thái nhân viên.", error: true });
    } finally {
      setBusy(false);
    }
  };

  const remove = async (row: Staff) => {
    if (!window.confirm(`Xóa nhân viên ${row.username}? Tài khoản sẽ bị vô hiệu hóa và lịch sử vẫn được giữ.`)) return;
    try {
      setBusy(true);
      const result = await staffRequest<{ message: string }>(`/staff/${row.id}`, { method: "DELETE" });
      setFeedback({ text: result.message });
      await load();
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không xóa được nhân viên.", error: true });
    } finally {
      setBusy(false);
    }
  };

  const revokeSessions = async (row: Staff) => {
    try {
      setBusy(true);
      const result = await staffRequest<{ message: string }>(`/staff/${row.id}/reset-password`, {
        method: "POST", body: JSON.stringify({}),
      });
      setFeedback({ text: result.message });
      await load();
    } catch (error) {
      setFeedback({ text: error instanceof Error ? error.message : "Không thu hồi được phiên đăng nhập.", error: true });
    } finally { setBusy(false); }
  };

  return (
    <div className="space-y-6">
      <div className="page-heading">
        <div><span className="eyebrow">Cài đặt hệ thống</span><h1>Nhân viên và phân quyền</h1><p>Quản lý vai trò, khách hàng phụ trách và nhật ký thao tác thực tế.</p></div>
        <button className="btn primary" disabled={busy} onClick={() => void openEditor("new")}><MonoIcon name="customer" width={16} />Tạo / Cấp tài khoản</button>
      </div>

      {feedback && <div className={`notice ${feedback.error ? "error-box" : ""}`} role="status">{feedback.text}</div>}

      <section className="metric-grid">
        <article className="metric-card"><div className="metric-label">Tổng nhân sự</div><div className="metric-value">{staff.length}</div></article>
        <article className="metric-card"><div className="metric-label">Đang hoạt động</div><div className="metric-value">{staff.filter((row) => row.is_active).length}</div></article>
        <article className="metric-card"><div className="metric-label">Đã khóa</div><div className="metric-value">{staff.filter((row) => !row.is_active).length}</div></article>
        <article className="metric-card"><div className="metric-label">Khách hàng</div><div className="metric-value">{customers.length}</div></article>
      </section>

      <section className="panel">
        <div className="panel-heading"><div><h2>Danh sách nhân viên</h2><p>Mọi thay đổi được lưu trực tiếp vào cơ sở dữ liệu.</p></div><div className="page-actions"><button className="btn" disabled={exportingLogs} onClick={() => void downloadAuditLogs()}>{exportingLogs ? "Đang tải nhật ký…" : "Tải nhật ký thao tác"}</button><button className="btn" disabled={busy} onClick={() => void load()}><MonoIcon name="refresh" width={15} />Tải lại</button></div></div>
        <div className="table-scroll"><table><thead><tr><th>Nhân viên</th><th>Vai trò</th><th>Khách phụ trách</th><th>Trạng thái</th><th>Đăng nhập cuối</th><th>Thao tác</th></tr></thead><tbody>
          {staff.map((row) => <tr key={row.id}>
            <td><strong>{row.full_name || row.username}</strong><small className="table-muted">{row.username} · {row.email || "Chưa có email"}</small></td>
            <td><span className="pill">{row.role}</span></td>
            <td>{row.assigned_customer_ids.length} khách · {row.team_ids.length} team<small className="table-muted">{row.permissions.map((p) => STAFF_PERMISSION_OPTIONS.find((option) => option.key === p)?.label || p).join(", ")}</small></td>
            <td><span className={`pill ${row.is_active ? "good" : "warn"}`}>{row.is_active ? "Hoạt động" : "Đã khóa"}</span></td>
            <td>{row.last_login_at ? new Date(row.last_login_at).toLocaleString("vi-VN") : "Chưa đăng nhập"}</td>
            <td><div className="page-actions"><button className="btn" disabled={busy} onClick={() => void openEditor(row)}><MonoIcon name="edit" width={14} />Sửa / Phân quyền</button><button className="btn" disabled={busy} onClick={() => void toggleActive(row)}>{row.is_active ? "Khóa" : "Mở khóa"}</button><button className="btn" disabled={busy} onClick={() => void revokeSessions(row)}>Đăng xuất thiết bị</button><button className="btn danger" disabled={busy} onClick={() => void remove(row)}><MonoIcon name="trash" width={14} />Xóa</button></div></td>
          </tr>)}
          {!staff.length && <tr><td colSpan={6}>{busy ? "Đang tải…" : "Chưa có nhân viên."}</td></tr>}
        </tbody></table></div>
      </section>

      {editing && <StaffFormModal title={editing === "new" ? "Tạo / Cấp tài khoản nhân viên" : `Phân quyền ${editing.username}`}
        onClose={() => { if (!busy) setEditing(null); }} onSubmit={save}
        footer={<><button type="button" className="btn" disabled={busy} onClick={() => setEditing(null)}>Hủy</button><button type="submit" className="btn primary" disabled={busy}>{busy ? "Đang lưu…" : editing === "new" ? "Tạo / Cấp tài khoản" : "Lưu phân quyền"}</button></>}>
          {feedback?.error && <div className="error-box" role="alert">{feedback.text}</div>}
          <label>Liên kết nhân viên CRM có sẵn<select name="staff_crm_profile" value={draft.crm_staff_id || ""}
            disabled={editing !== "new" && !!editing.crm_staff_id} onChange={(event) => selectCrmProfile(Number(event.target.value))}>
            <option value="">{editing === "new" ? "Tạo hồ sơ CRM mới cùng tài khoản" : "Chưa liên kết hồ sơ CRM"}</option>
            {crmProfiles.map((profile) => <option key={profile.id} value={profile.id}
              disabled={profile.status !== "ACTIVE" || (profile.user_id !== null && profile.user_id !== (editing === "new" ? null : editing.id))}>
              {profile.name}{profile.user_id !== null ? " · Đã có tài khoản" : ""}
            </option>)}
          </select></label>
          {linkingProfile && <label>Tài khoản đăng nhập<select name="staff_existing_login" value={editing === "new" ? "" : editing.id}
            onChange={(event) => selectExistingAccount(Number(event.target.value))}>
            <option value="">Cấp tài khoản mới</option>
            {staff.filter((account) => !account.crm_staff_id).map((account) => <option key={account.id} value={account.id}>Liên kết tài khoản có sẵn: {account.username}</option>)}
          </select></label>}
          <div className="form-grid"><label>Tên đăng nhập<input name="staff_account_username" autoComplete="off" required disabled={editing !== "new"} value={draft.username} aria-invalid={!!usernameError} aria-describedby="staff-username-hint" onChange={(event) => setDraft({ ...draft, username: event.target.value })} />{editing === "new" && <small id="staff-username-hint" className={usernameError ? "text-red-700" : "muted"}>{usernameError || "3–120 ký tự: chữ không dấu, số, . _ -"}</small>}</label><label>Họ tên<input name="staff_account_full_name" autoComplete="off" required readOnly={linkingProfile} value={draft.full_name} onChange={(event) => setDraft({ ...draft, full_name: event.target.value })} /></label></div>
          <div className="form-grid"><label>Email<input name="staff_account_email" autoComplete="off" type="email" value={draft.email} onChange={(event) => setDraft({ ...draft, email: event.target.value })} /></label><label>{editing === "new" ? "Mật khẩu" : "Mật khẩu mới (để trống nếu giữ nguyên)"}<input name="staff_account_new_password" autoComplete="new-password" type="password" required={editing === "new"} minLength={8} value={draft.password} onChange={(event) => setDraft({ ...draft, password: event.target.value })} /></label></div>
          <label>Vai trò<select value={draft.role} onChange={(event) => setDraft({ ...draft, role: event.target.value as StaffRole })}>{ROLES.map((role) => <option key={role}>{role}</option>)}</select></label>
          <CompactMultiSelectList label="Team được giao (quản lý toàn Team)" noun="team" options={teams} selectedIds={draft.team_ids} disabled={busy} onChange={(ids) => setDraft((current) => ({ ...current, team_ids: ids }))} />
          <fieldset className="staff-permissions panel-body"><legend>Quyền thao tác</legend><div className="grid grid-cols-1 gap-2 sm:grid-cols-2">{STAFF_PERMISSION_OPTIONS.map((option) => <label key={option.key} className="staff-permission-option"><input type="checkbox" disabled={busy || draft.role === "OWNER" || draft.role === "ADMIN"} checked={draft.role === "OWNER" || draft.role === "ADMIN" || draft.permissions.includes(option.key)} onChange={() => setDraft((current) => ({ ...current, permissions: current.permissions.includes(option.key) ? current.permissions.filter((p) => p !== option.key) : [...current.permissions, option.key] }))} />{option.label}</label>)}</div><p className="muted">Dashboard chỉ hiển thị khách hàng được giao. Các trang quản trị dữ liệu toàn hệ thống chỉ dành cho Admin.</p></fieldset>
          <CompactMultiSelectList label="Khách hàng phụ trách trực tiếp" options={customers} selectedIds={draft.assigned_customer_ids} disabled={busy} onChange={(ids) => setDraft((current) => ({ ...current, assigned_customer_ids: ids }))} />
      </StaffFormModal>}
    </div>
  );
}
