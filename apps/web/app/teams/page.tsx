"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { ErrorNotice, Modal, PageHeading } from "../../components/admin-ui";
import { PAGE_CACHE_TTL_MS, useUiPreferences } from "../../components/ui-preferences";
import { deleteJson, fetchJson, patchJson, postJson, putJson } from "../../lib/api";
import type { Customer } from "../../types/admin";

type TeamSummary = {
  id: number;
  name: string;
  company_name: string | null;
  sheet_url: string | null;
  spreadsheet_id: string | null;
  group_chat_id?: string | null;
  partner_leader_ids?: string[];
  last_sheet_sync_at: string | null;
  is_active: boolean;
  note: string | null;
  customers_count: number;
};

type TeamCustomerRow = {
  id: number;
  name: string;
  telegram_chat_id: string | null;
  telegram_username: string | null;
  is_active: boolean;
  public_sheet_url: string | null;
  public_sheet_url_source: string | null;
  public_sheet_url_locked: boolean;
  sheet_url: string | null;
};

type TeamDetail = {
  team: {
    id: number;
    name: string;
    company_name: string | null;
    sheet_url: string | null;
    spreadsheet_id: string | null;
    group_chat_id?: string | null;
    partner_leader_ids?: string[];
    last_sheet_sync_at: string | null;
    is_active: boolean;
    note: string | null;
  };
  customers: TeamCustomerRow[];
  staff_team_assignments: Array<{
    id: number;
    staff_id: number;
    manage_full_team: boolean;
    commission_basis: string;
    commission_rate: string;
  }>;
};

export default function TeamsPage() {
  const [teams, setTeams] = useState<TeamSummary[]>([]);
  const [selectedId, setSelectedId] = useState<number>(0);
  const [detail, setDetail] = useState<TeamDetail | null>(null);
  const [allCustomers, setAllCustomers] = useState<Customer[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create / Edit Team modal
  const [showCreate, setShowCreate] = useState(false);
  const [newName, setNewName] = useState("");
  const [newCompany, setNewCompany] = useState("");
  const [newSheetUrl, setNewSheetUrl] = useState("");
  const [newGroupChatId, setNewGroupChatId] = useState("");
  const [newLeaderIds, setNewLeaderIds] = useState("");
  const [showEditTeam, setShowEditTeam] = useState(false);
  const [editTeamName, setEditTeamName] = useState("");
  const [editTeamCompany, setEditTeamCompany] = useState("");
  const [editTeamSheetUrl, setEditTeamSheetUrl] = useState("");
  const [editGroupChatId, setEditGroupChatId] = useState("");
  const [editLeaderIds, setEditLeaderIds] = useState("");

  // Assign Customers modal
  const { invalidateCustomersCache, getPageCache, setPageCache } = useUiPreferences();
  const [showAssign, setShowAssign] = useState(false);
  const [selectedCustomerIds, setSelectedCustomerIds] = useState<number[]>([]);
  const [customerSearch, setCustomerSearch] = useState("");
  const [syncDiagnostic, setSyncDiagnostic] = useState<{
    visible_tab_titles: string[];
    hidden_tabs_skipped: number;
    unmatched_customers: string[];
    team_conflicts: Array<{
      customer_id: number;
      customer_name: string;
      current_team_id: number;
      current_team_name: string;
      tab_title: string;
    }>;
    unmatched_tabs: Array<{
      title: string;
      parsed_name: string;
      gid: number;
      url: string;
    }>;
  } | null>(null);
  const [quickCreatingTabGid, setQuickCreatingTabGid] = useState<number | null>(null);

  // Inline edit customer sheet link
  const [editingLinkCust, setEditingLinkCust] = useState<TeamCustomerRow | null>(null);
  const [linkInput, setLinkInput] = useState("");
  const [linkLocked, setLinkLocked] = useState(true);

  const filteredCustomers = useMemo(() => {
    const q = customerSearch.trim().toLowerCase();
    if (!q) return allCustomers;
    return allCustomers.filter(
      (c) => c.name.toLowerCase().includes(q) || String(c.id).includes(q.replace(/^#/, ""))
    );
  }, [allCustomers, customerSearch]);

  const loadTeams = useCallback(async (force = false) => {
    const cacheKey = "teams:list";
    const cached = getPageCache<{ teams: TeamSummary[]; customers: Customer[] }>(cacheKey);
    if (cached && !force) {
      setTeams(cached.data.teams);
      setAllCustomers(cached.data.customers);
      if (cached.data.teams.length > 0 && !selectedId) {
        setSelectedId(cached.data.teams[0].id);
      }
      setLoading(false);
      if (Date.now() - cached.updatedAt <= PAGE_CACHE_TTL_MS) return;
    } else if (!cached) {
      setLoading(true);
    }
    setError(null);
    try {
      const [tRes, cRes] = await Promise.all([
        fetchJson<{ items: TeamSummary[] }>("/teams"),
        fetchJson<Customer[]>("/customers").catch(() => [] as Customer[]),
      ]);
      const items = tRes.items || [];
      setTeams(items);
      setAllCustomers(cRes);
      setPageCache(cacheKey, { teams: items, customers: cRes });
      if (items.length > 0 && !selectedId) {
        setSelectedId(items[0].id);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải danh sách Team.");
    } finally {
      setLoading(false);
    }
  }, [selectedId, getPageCache, setPageCache]);

  const loadDetail = useCallback(async (tid: number) => {
    if (!tid) {
      setDetail(null);
      return;
    }
    try {
      const res = await fetchJson<TeamDetail>(`/teams/${tid}`);
      setDetail(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải chi tiết Team.");
    }
  }, []);

  useEffect(() => {
    void loadTeams();
  }, [loadTeams]);

  useEffect(() => {
    if (selectedId) void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  async function handleCreateTeam(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const res = await postJson<{ id: number; name: string }>("/teams", {
        name: newName,
        company_name: newCompany || null,
        sheet_url: newSheetUrl || null,
        group_chat_id: newGroupChatId.trim() || null,
        partner_leader_ids: newLeaderIds,
      });
      setShowCreate(false);
      setNewName("");
      setNewCompany("");
      setNewSheetUrl("");
      setNewGroupChatId("");
      setNewLeaderIds("");
      setSelectedId(res.id);
      setNotice(`Đã tạo Team ${res.name}.`);
      await loadTeams();
      await loadDetail(res.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tạo Team.");
    }
  }

  async function handleSyncSheetLinks() {
    if (!selectedId) return;
    setSyncing(true);
    setError(null);
    setNotice(null);
    setSyncDiagnostic(null);
    try {
      const res = await postJson<{
        status: string;
        auto_added_customers?: number;
        auto_added_names?: string[];
        matched: number;
        updated: number;
        skipped_locked: number;
        hidden_tabs_skipped?: number;
        visible_tab_titles?: string[];
        team_conflicts?: Array<{
          customer_id: number;
          customer_name: string;
          current_team_id: number;
          current_team_name: string;
          tab_title: string;
        }>;
        unmatched_tabs?: Array<{
          title: string;
          parsed_name: string;
          gid: number;
          url: string;
        }>;
        unmatched_customers: string[];
      }>(`/teams/${selectedId}/sync-sheet-links`, {});
      const added = res.auto_added_customers || 0;
      setNotice(
        `Đã tự thêm ${added} khách vào Team, khớp ${res.matched} link (cập nhật ${res.updated} link` +
          (res.skipped_locked ? `, giữ nguyên ${res.skipped_locked} link đã khóa` : "") +
          ")" +
          (res.auto_added_names?.length ? ` · Khách mới vào Team: ${res.auto_added_names.join(", ")}` : "")
      );
      setSyncDiagnostic({
        visible_tab_titles: res.visible_tab_titles || [],
        hidden_tabs_skipped: res.hidden_tabs_skipped || 0,
        unmatched_customers: res.unmatched_customers || [],
        team_conflicts: res.team_conflicts || [],
        unmatched_tabs: res.unmatched_tabs || [],
      });
      await loadTeams();
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không đồng bộ được Sheet Team.");
    } finally {
      setSyncing(false);
    }
  }

  async function handleEditTeam(e: FormEvent) {
    e.preventDefault();
    if (!selectedId) return;
    setError(null);
    setNotice(null);
    try {
      await patchJson(`/teams/${selectedId}`, {
        name: editTeamName,
        company_name: editTeamCompany || null,
        sheet_url: editTeamSheetUrl || null,
        group_chat_id: editGroupChatId.trim() || null,
        partner_leader_ids: editLeaderIds,
      });
      setShowEditTeam(false);
      setNotice("Đã cập nhật thông tin Team & Link Sheet.");
      await loadTeams();
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không cập nhật được thông tin Team.");
    }
  }

  async function handleRemoveCustomerFromTeam(cust: TeamCustomerRow) {
    if (!selectedId) return;
    setError(null);
    setNotice(null);
    try {
      await deleteJson(`/teams/${selectedId}/customers/${cust.id}`);
      invalidateCustomersCache();
      setNotice(`Đã gỡ khách hàng ${cust.name} khỏi Team & cập nhật phạm vi Telegram.`);
      await loadTeams();
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không gỡ được khách hàng khỏi Team.");
    }
  }

  async function handleQuickCreateCustomerFromTab(tab: {
    title: string;
    parsed_name: string;
    gid: number;
    url: string;
  }) {
    if (!selectedId || !detail) return;
    setQuickCreatingTabGid(tab.gid);
    setError(null);
    setNotice(null);
    try {
      const created = await postJson<{ customer_id: number }>("/customers", {
        name: tab.parsed_name,
        fee_rate: "0.0400",
      });
      const nextIds = Array.from(new Set([...detail.customers.map((c) => c.id), created.customer_id]));
      await putJson(`/teams/${selectedId}/customers`, { customer_ids: nextIds });
      invalidateCustomersCache();
      setNotice(`Đã tạo nhanh khách "${tab.parsed_name}" (#${created.customer_id}), gán vào Team & đồng bộ link tab.`);
      setSyncDiagnostic((prev) =>
        prev
          ? {
              ...prev,
              unmatched_tabs: prev.unmatched_tabs.filter((t) => t.gid !== tab.gid),
            }
          : null
      );
      await loadTeams();
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : `Không tạo được khách "${tab.parsed_name}".`);
    } finally {
      setQuickCreatingTabGid(null);
    }
  }

  async function handleSaveTeamCustomers(e: FormEvent) {
    e.preventDefault();
    if (!selectedId) return;
    try {
      await putJson(`/teams/${selectedId}/customers`, { customer_ids: selectedCustomerIds });
      invalidateCustomersCache();
      setShowAssign(false);
      setNotice("Đã cập nhật danh sách khách hàng của Team & tự động đồng bộ phạm vi Telegram.");
      await loadTeams();
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không lưu được danh sách khách hàng.");
    }
  }

  async function handleSaveCustomerLink(e: FormEvent) {
    e.preventDefault();
    if (!selectedId || !editingLinkCust) return;
    try {
      await patchJson(`/teams/${selectedId}/customers/${editingLinkCust.id}/sheet-link`, {
        public_sheet_url: linkInput || null,
        locked: linkLocked,
      });
      setEditingLinkCust(null);
      setNotice("Đã lưu Link Sheet khách hàng.");
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không lưu được Link Sheet.");
    }
  }

  return (
    <div className="min-w-0 space-y-5">
      <PageHeading
        eyebrow="ĐA CÔNG TY / ĐA TEAM"
        title="Quản lý Team & Sheet Team"
        description="Gom khách hàng theo Công ty/Team, đồng bộ tự động Link Tab (#gid) cho từng khách và gán nhân viên quản lý toàn bộ Team."
        actions={
          <div className="flex flex-wrap gap-2">
            <Link className="btn" href="/staff">
              Quản lý Nhân viên ↗
            </Link>
            <button type="button" className="btn primary" onClick={() => setShowCreate(true)}>
              + Tạo Team mới
            </button>
          </div>
        }
      />

      <ErrorNotice message={error} retry={() => void loadTeams()} />
      {notice && (
        <div className="rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-2.5 text-xs font-semibold text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300">
          {notice}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        {/* Danh sách Team */}
        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <h2 className="m-0 mb-3 text-base font-bold">Danh sách Team ({teams.length})</h2>
          {loading && !teams.length ? (
            <p className="text-xs text-slate-500">Đang tải…</p>
          ) : !teams.length ? (
            <p className="text-xs text-slate-500">Chưa có Team nào. Bấm &quot;+ Tạo Team mới&quot;.</p>
          ) : (
            <div className="space-y-2">
              {teams.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setSelectedId(t.id)}
                  className={`w-full rounded-lg border p-3 text-left transition ${
                    selectedId === t.id
                      ? "border-blue-500 bg-blue-50/70 dark:border-blue-600 dark:bg-blue-950/40"
                      : "border-slate-200 hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800/50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <strong className="text-sm">{t.name}</strong>
                    <span className="pill good tabular-nums">{t.customers_count} khách</span>
                  </div>
                  {t.company_name && <div className="mt-0.5 text-xs text-slate-500">{t.company_name}</div>}
                </button>
              ))}
            </div>
          )}
        </section>

        {/* Chi tiết Team & Link Sheet khách */}
        <section className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-2 dark:border-slate-700 dark:bg-slate-900">
          {!detail ? (
            <p className="text-xs text-slate-500">Chọn một Team để xem danh sách khách hàng &amp; Link Sheet.</p>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="m-0 text-base font-bold">{detail.team.name}</h2>
                  <p className="mt-1 text-xs text-slate-500">
                    Sheet Team:{" "}
                    {detail.team.sheet_url ? (
                      <a href={detail.team.sheet_url} target="_blank" rel="noreferrer" className="text-blue-600 underline">
                        Mở bảng Sheet Team ↗
                      </a>
                    ) : (
                      "Chưa gắn link Sheet Team"
                    )}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setEditTeamName(detail.team.name);
                      setEditTeamCompany(detail.team.company_name || "");
                      setEditTeamSheetUrl(detail.team.sheet_url || "");
                      setEditGroupChatId(detail.team.group_chat_id || "");
                      setEditLeaderIds((detail.team.partner_leader_ids || []).join(", "));
                      setShowEditTeam(true);
                    }}
                  >
                    Sửa Team / Link Sheet
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setSelectedCustomerIds(detail.customers.map((c) => c.id));
                      setCustomerSearch("");
                      setShowAssign(true);
                    }}
                  >
                    + Chọn khách vào Team
                  </button>
                  <button
                    type="button"
                    className="btn primary"
                    disabled={syncing || !detail.team.sheet_url}
                    onClick={() => void handleSyncSheetLinks()}
                  >
                    {syncing ? "Đang đồng bộ…" : "↻ Đồng bộ Link Tab (#gid)"}
                  </button>
                </div>
              </div>

              {syncDiagnostic && (
                <div className="space-y-2">
                  {syncDiagnostic.visible_tab_titles.length > 0 && (
                    <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-300">
                      <strong>Tab đang hiện đọc được từ Sheet ({syncDiagnostic.visible_tab_titles.length}):</strong>{" "}
                      {syncDiagnostic.visible_tab_titles.join(" · ")}
                      {syncDiagnostic.hidden_tabs_skipped > 0 && (
                        <span className="ml-2 text-slate-500">
                          (Đã bỏ qua {syncDiagnostic.hidden_tabs_skipped} tab ẩn)
                        </span>
                      )}
                    </div>
                  )}
                  {syncDiagnostic.team_conflicts.length > 0 && (
                    <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-200">
                      <strong>Khách trùng tên đang thuộc Team khác (không tự ghi đè):</strong>{" "}
                      {syncDiagnostic.team_conflicts
                        .map((c) => `${c.customer_name} (đang ở ${c.current_team_name})`)
                        .join(", ")}
                    </div>
                  )}
                  {syncDiagnostic.unmatched_tabs.length > 0 && (
                    <div className="rounded-lg border border-blue-200 bg-blue-50/70 px-3 py-2 text-xs text-slate-800 dark:border-blue-800 dark:bg-blue-950/30 dark:text-slate-200">
                      <div className="mb-1.5 font-semibold">
                        Tab mới chưa có hồ sơ khách hàng trong hệ thống ({syncDiagnostic.unmatched_tabs.length}):
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {syncDiagnostic.unmatched_tabs.map((tab) => (
                          <div
                            key={tab.gid}
                            className="flex items-center gap-2 rounded-md border border-blue-200 bg-white px-2.5 py-1 dark:border-blue-800 dark:bg-slate-900"
                          >
                            <span>
                              <strong>{tab.parsed_name}</strong>{" "}
                              <span className="text-slate-500">(tab {tab.title})</span>
                            </span>
                            <button
                              type="button"
                              className="btn primary"
                              style={{ padding: "2px 8px", fontSize: "11px" }}
                              disabled={quickCreatingTabGid === tab.gid}
                              onClick={() => void handleQuickCreateCustomerFromTab(tab)}
                            >
                              {quickCreatingTabGid === tab.gid ? "Đang tạo…" : "+ Tạo & gán nhanh khách mới"}
                            </button>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Khách hàng</th>
                      <th>Telegram</th>
                      <th>Link Sheet khách</th>
                      <th>Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.customers.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="text-center text-xs text-slate-500">
                          Chưa có khách hàng nào trong Team này.
                        </td>
                      </tr>
                    ) : (
                      detail.customers.map((c) => (
                        <tr key={c.id}>
                          <td>
                            <Link href={`/customers/${c.id}`}>
                              <strong>{c.name}</strong>
                            </Link>
                            <small className="table-muted">#{c.id}</small>
                          </td>
                          <td className="text-xs">
                            {c.telegram_username ? `@${c.telegram_username}` : c.telegram_chat_id || "Chưa gắn"}
                          </td>
                          <td className="text-xs">
                            {c.public_sheet_url ? (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <a
                                  href={c.public_sheet_url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="font-semibold text-blue-600 hover:underline"
                                >
                                  Mở Tab Sheet ↗
                                </a>
                                <span className={`pill ${c.public_sheet_url_locked ? "warn" : "good"}`}>
                                  {c.public_sheet_url_locked ? "Đã khóa tay" : c.public_sheet_url_source || "AUTO"}
                                </span>
                              </div>
                            ) : (
                              <span className="pill bad">Thiếu link view</span>
                            )}
                          </td>
                          <td>
                            <div className="flex flex-wrap gap-1.5">
                              <button
                                type="button"
                                className="btn"
                                onClick={() => {
                                  setEditingLinkCust(c);
                                  setLinkInput(c.public_sheet_url || "");
                                  setLinkLocked(c.public_sheet_url_locked ?? true);
                                }}
                              >
                                Sửa link
                              </button>
                              <button
                                type="button"
                                className="btn danger"
                                onClick={() => void handleRemoveCustomerFromTeam(c)}
                              >
                                Gỡ
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      </div>

      {showCreate && (
        <Modal title="Tạo Team mới" onClose={() => setShowCreate(false)}>
          <form className="admin-form" onSubmit={(e) => void handleCreateTeam(e)}>
            <label>
              Tên Team
              <input required value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="VD: Team Hà Nội" />
            </label>
            <label>
              Công ty / Nhánh (tuỳ chọn)
              <input value={newCompany} onChange={(e) => setNewCompany(e.target.value)} placeholder="VD: AdsOS Agency" />
            </label>
            <label>
              Link Google Sheet tổng của Team
              <input
                type="url"
                value={newSheetUrl}
                onChange={(e) => setNewSheetUrl(e.target.value)}
                placeholder="https://docs.google.com/spreadsheets/d/..."
              />
            </label>
            <label>
              Group Chat ID (-100...)
              <input
                type="text"
                value={newGroupChatId}
                onChange={(e) => setNewGroupChatId(e.target.value)}
                placeholder="VD: -1001234567890"
              />
            </label>
            <label>
              Telegram ID / @username Leader giữ ngân sách
              <input
                type="text"
                value={newLeaderIds}
                onChange={(e) => setNewLeaderIds(e.target.value)}
                placeholder="VD: 712345678, @leader_a (cách nhau dấu phẩy)"
              />
            </label>
            <div className="form-footer">
              <button type="button" className="btn" onClick={() => setShowCreate(false)}>Hủy</button>
              <button type="submit" className="btn primary">Tạo Team</button>
            </div>
          </form>
        </Modal>
      )}

      {showEditTeam && detail && (
        <Modal title={`Sửa Team: ${detail.team.name}`} onClose={() => setShowEditTeam(false)}>
          <form className="admin-form" onSubmit={(e) => void handleEditTeam(e)}>
            <label>
              Tên Team
              <input required value={editTeamName} onChange={(e) => setEditTeamName(e.target.value)} />
            </label>
            <label>
              Công ty / Nhánh (tuỳ chọn)
              <input value={editTeamCompany} onChange={(e) => setEditTeamCompany(e.target.value)} />
            </label>
            <label>
              Link Google Sheet tổng của Team
              <input
                type="url"
                value={editTeamSheetUrl}
                onChange={(e) => setEditTeamSheetUrl(e.target.value)}
                placeholder="https://docs.google.com/spreadsheets/d/..."
              />
            </label>
            <label>
              Group Chat ID (-100...)
              <input
                type="text"
                value={editGroupChatId}
                onChange={(e) => setEditGroupChatId(e.target.value)}
                placeholder="VD: -1001234567890"
              />
            </label>
            <label>
              Telegram ID / @username Leader giữ ngân sách
              <input
                type="text"
                value={editLeaderIds}
                onChange={(e) => setEditLeaderIds(e.target.value)}
                placeholder="VD: 712345678, @leader_a (cách nhau dấu phẩy)"
              />
            </label>
            <div className="form-footer">
              <button type="button" className="btn" onClick={() => setShowEditTeam(false)}>Hủy</button>
              <button type="submit" className="btn primary">Lưu thay đổi</button>
            </div>
          </form>
        </Modal>
      )}

      {showAssign && detail && (
        <Modal title={`Chọn khách hàng cho ${detail.team.name}`} onClose={() => setShowAssign(false)}>
          <form className="admin-form" onSubmit={(e) => void handleSaveTeamCustomers(e)}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <input
                type="search"
                value={customerSearch}
                onChange={(e) => setCustomerSearch(e.target.value)}
                placeholder="Tìm nhanh theo tên khách hàng hoặc #ID…"
                className="min-w-0 flex-1"
              />
              <span className="pill good tabular-nums">Đã chọn {selectedCustomerIds.length} khách</span>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="btn"
                onClick={() =>
                  setSelectedCustomerIds((prev) => {
                    const next = new Set(prev);
                    filteredCustomers.forEach((c) => next.add(c.id));
                    return Array.from(next);
                  })
                }
              >
                Chọn tất cả đang lọc ({filteredCustomers.length})
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => setSelectedCustomerIds([])}
              >
                Bỏ chọn hết
              </button>
            </div>
            <div className="grid max-h-72 grid-cols-1 gap-1.5 overflow-y-auto rounded-lg border border-slate-200 p-3 text-xs sm:grid-cols-2 dark:border-slate-700">
              {filteredCustomers.length === 0 ? (
                <p className="col-span-full m-0 text-center text-slate-500">Không có khách hàng nào khớp tìm kiếm.</p>
              ) : (
                filteredCustomers.map((c) => (
                  <label key={c.id} className="flex items-center gap-2 rounded px-1.5 py-1 hover:bg-slate-50 dark:hover:bg-slate-800/60">
                    <input
                      type="checkbox"
                      checked={selectedCustomerIds.includes(c.id)}
                      onChange={(e) =>
                        setSelectedCustomerIds((prev) =>
                          e.target.checked ? [...prev, c.id] : prev.filter((id) => id !== c.id)
                        )
                      }
                    />
                    <span className="truncate">#{c.id} {c.name}</span>
                  </label>
                ))
              )}
            </div>
            <div className="form-footer">
              <button type="button" className="btn" onClick={() => setShowAssign(false)}>Hủy</button>
              <button type="submit" className="btn primary">Lưu danh sách</button>
            </div>
          </form>
        </Modal>
      )}

      {editingLinkCust && (
        <Modal title={`Link Sheet khách: ${editingLinkCust.name}`} onClose={() => setEditingLinkCust(null)}>
          <form className="admin-form" onSubmit={(e) => void handleSaveCustomerLink(e)}>
            <label>
              Link view trực tiếp (#gid=...)
              <input
                type="url"
                value={linkInput}
                onChange={(e) => setLinkInput(e.target.value)}
                placeholder="https://docs.google.com/spreadsheets/d/.../edit#gid=..."
              />
            </label>
            <label className="flex items-center gap-2 text-xs font-semibold">
              <input
                type="checkbox"
                checked={linkLocked}
                onChange={(e) => setLinkLocked(e.target.checked)}
              />
              <span>Khóa link thủ công (không bị ghi đè khi đồng bộ Sheet Team)</span>
            </label>
            <div className="form-footer">
              <button type="button" className="btn" onClick={() => setEditingLinkCust(null)}>Hủy</button>
              <button type="submit" className="btn primary">Lưu link</button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
