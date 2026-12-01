"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ErrorNotice, Modal, PageHeading } from "../../components/admin-ui";
import { fetchJson, patchJson, postJson, putJson } from "../../lib/api";
import type { Customer } from "../../types/admin";

type TeamSummary = {
  id: number;
  name: string;
  company_name: string | null;
  sheet_url: string | null;
  spreadsheet_id: string | null;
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

  // Assign Customers modal
  const [showAssign, setShowAssign] = useState(false);
  const [selectedCustomerIds, setSelectedCustomerIds] = useState<number[]>([]);

  // Inline edit customer sheet link
  const [editingLinkCust, setEditingLinkCust] = useState<TeamCustomerRow | null>(null);
  const [linkInput, setLinkInput] = useState("");
  const [linkLocked, setLinkLocked] = useState(true);

  const loadTeams = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [tRes, cRes] = await Promise.all([
        fetchJson<{ items: TeamSummary[] }>("/teams"),
        fetchJson<Customer[]>("/customers").catch(() => [] as Customer[]),
      ]);
      setTeams(tRes.items || []);
      setAllCustomers(cRes);
      if ((tRes.items || []).length > 0 && !selectedId) {
        setSelectedId(tRes.items[0].id);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải danh sách Team.");
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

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
      });
      setShowCreate(false);
      setNewName("");
      setNewCompany("");
      setNewSheetUrl("");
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
    try {
      const res = await postJson<{
        status: string;
        matched: number;
        updated: number;
        skipped_locked: number;
        unmatched_customers: string[];
      }>(`/teams/${selectedId}/sync-sheet-links`, {});
      setNotice(
        `Đã đồng bộ Link Tab (#gid): khớp ${res.matched} khách, cập nhật ${res.updated} link` +
          (res.skipped_locked ? `, giữ nguyên ${res.skipped_locked} link đã khóa` : "") +
          (res.unmatched_customers?.length ? `. Chưa khớp: ${res.unmatched_customers.join(", ")}` : ".")
      );
      await loadDetail(selectedId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không đồng bộ được Sheet Team.");
    } finally {
      setSyncing(false);
    }
  }

  async function handleSaveTeamCustomers(e: FormEvent) {
    e.preventDefault();
    if (!selectedId) return;
    try {
      await putJson(`/teams/${selectedId}/customers`, { customer_ids: selectedCustomerIds });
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
                      setSelectedCustomerIds(detail.customers.map((c) => c.id));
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
            <div className="form-footer">
              <button type="button" className="btn" onClick={() => setShowCreate(false)}>Hủy</button>
              <button type="submit" className="btn primary">Tạo Team</button>
            </div>
          </form>
        </Modal>
      )}

      {showAssign && detail && (
        <Modal title={`Chọn khách hàng cho ${detail.team.name}`} onClose={() => setShowAssign(false)}>
          <form className="admin-form" onSubmit={(e) => void handleSaveTeamCustomers(e)}>
            <div className="max-h-72 space-y-1.5 overflow-y-auto rounded-lg border border-slate-200 p-3 text-xs dark:border-slate-700">
              {allCustomers.map((c) => (
                <label key={c.id} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={selectedCustomerIds.includes(c.id)}
                    onChange={(e) =>
                      setSelectedCustomerIds((prev) =>
                        e.target.checked ? [...prev, c.id] : prev.filter((id) => id !== c.id)
                      )
                    }
                  />
                  <span>#{c.id} {c.name}</span>
                </label>
              ))}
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
