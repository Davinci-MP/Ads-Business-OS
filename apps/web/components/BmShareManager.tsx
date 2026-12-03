"use client";
import { useEffect, useState, useCallback } from "react";
import { fetchJson, postJson } from "../lib/api";
import { hasUserPermission, isAdminUser, readStoredAuthUser, type AuthUser } from "../lib/rbac";

type Ref = { id: number; name: string };
type BM = { bm_id: string; name: string };
type Request = {
  id: number;
  customer_id: number;
  ad_account_id: string;
  business_id: string;
  target_value: string;
  share_mode: "email" | "partner_bm";
  status: string;
  invite_link: string | null;
  tasks: string[];
  attempts: number;
  error_code?: string | null;
  error_message: string | null;
  backup_available: boolean;
  created_at: string;
};
export type BmShareBackup = {
  businessId: string;
  accountIds: string[];
  email: string;
  customerId: number;
  tasks: string[];
  error: string | null;
};

const labels: Record<string, string> = {
  PENDING_ACCEPT: "Chờ Accept",
  ASSIGNED: "Đã cấp quyền",
  FAILED: "Thất bại",
  REVOKED: "Đã thu hồi",
  EXPIRED: "Hết hạn",
};

const statusBadgeClasses: Record<string, string> = {
  ASSIGNED: "bg-emerald-100 text-emerald-800 border-emerald-200",
  PENDING_ACCEPT: "bg-amber-100 text-amber-800 border-amber-200",
  FAILED: "bg-rose-100 text-rose-800 border-rose-200",
  REVOKED: "bg-slate-100 text-slate-700 border-slate-200",
  EXPIRED: "bg-slate-100 text-slate-600 border-slate-200",
};

function upsertShareRows(prev: Request[], incoming: Request[]): Request[] {
  const byId = new Map(prev.map((item) => [item.id, item]));
  for (const item of incoming) {
    byId.set(item.id, item);
  }
  return Array.from(byId.values()).sort((a, b) => b.id - a.id);
}

export function BmShareManager({
  accountIds = [],
  sourceBm = "",
  initialCustomerId = "",
  customers: initialCustomers,
  bms: initialBms,
  onBridge,
}: {
  accountIds?: string[];
  sourceBm?: string;
  initialCustomerId?: string;
  customers?: Ref[];
  bms?: BM[];
  onBridge?: (backup?: BmShareBackup) => void;
}) {
  const [customers, setCustomers] = useState<Ref[]>(initialCustomers || []);
  const [bms, setBms] = useState<BM[]>(initialBms || []);
  const [customer, setCustomer] = useState(initialCustomerId);
  const [bm, setBm] = useState(sourceBm);
  const [mode, setMode] = useState<"email" | "partner_bm">("email");
  const [target, setTarget] = useState("");
  const [ids, setIds] = useState(accountIds.map((id) => id.replace(/^act_/, "")).join("\n"));
  const [tasks, setTasks] = useState(["ADVERTISE", "ANALYZE"]);
  const [rows, setRows] = useState<Request[]>([]);
  const [filter, setFilter] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [busyRowIds, setBusyRowIds] = useState<Set<number>>(() => new Set());
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);

  useEffect(() => {
    setAuthUser(readStoredAuthUser());
  }, []);

  const isAdmin = !authUser || isAdminUser(authUser);
  const canShareBm = !authUser || hasUserPermission(authUser, "can_share_bm");
  const canRevokeBm = !authUser || hasUserPermission(authUser, "can_revoke_bm");
  const availableTasks = isAdmin ? ["ADVERTISE", "ANALYZE", "MANAGE"] : ["ADVERTISE", "ANALYZE"];

  useEffect(() => {
    if (initialCustomerId) setCustomer(initialCustomerId);
  }, [initialCustomerId]);

  useEffect(() => {
    if (sourceBm) setBm(sourceBm);
  }, [sourceBm]);

  useEffect(() => {
    if (accountIds.length) {
      setIds(accountIds.map((id) => id.replace(/^act_/, "")).join("\n"));
    }
  }, [accountIds]);

  useEffect(() => {
    if (initialCustomers?.length) setCustomers(initialCustomers);
  }, [initialCustomers]);

  useEffect(() => {
    if (initialBms?.length) setBms(initialBms);
  }, [initialBms]);

  const load = useCallback(async () => {
    const q = new URLSearchParams();
    if (customer) q.set("customer_id", customer);
    if (filter) q.set("status", filter);
    setRows((await fetchJson<{ items: Request[] }>(`/ad-accounts/share-bm?${q}`)).items);
  }, [customer, filter]);

  useEffect(() => {
    void load().catch((e) => setError(e instanceof Error ? e.message : "Không tải được lịch sử."));
  }, [load]);

  useEffect(() => {
    const timer = setInterval(() => void load().catch(() => {}), 15000);
    return () => clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (!initialCustomers?.length) fetchJson<Ref[]>("/customers").then(setCustomers).catch((e) => setError(String(e)));
    if (!initialBms?.length) fetchJson<BM[]>("/ad-accounts/share-bm/bms").then(setBms).catch((e) => setError(String(e)));
  }, [initialCustomers, initialBms]);

  async function action(run: () => Promise<void>) {
    setError("");
    setNotice("");
    try {
      await run();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Thao tác thất bại.");
    }
  }

  async function rowAction(rowId: number, run: () => Promise<void>) {
    if (busyRowIds.has(rowId)) return;
    setBusyRowIds((previous) => new Set(previous).add(rowId));
    try {
      await action(run);
    } finally {
      setBusyRowIds((previous) => {
        const next = new Set(previous);
        next.delete(rowId);
        return next;
      });
    }
  }

  const visibleRows = rows.filter((row) => (!customer || String(row.customer_id) === customer) && (!filter || row.status === filter));

  const cleanBm = bm.trim();
  const businessSettingsUrl = /^\d+$/.test(cleanBm)
    ? `https://business.facebook.com/settings/people/?business_id=${cleanBm}`
    : null;
  const fallback = onBridge || (() => {
    window.location.href = "/accounts?share=bridge";
  });

  return (
    <section className="grid grid-cols-1 xl:grid-cols-12 gap-6 items-start text-sm">
      {/* Cột trái: Form thao tác */}
      <div className="xl:col-span-4 min-w-0 space-y-4 rounded-xl border border-slate-200 p-5">
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (submitting) return;
            setSubmitting(true);
            void action(async () => {
              const accounts = [...new Set(ids.split(/[\s,;]+/).map((id) => id.replace(/^act_/, "")).filter(Boolean))];
              if (!accounts.length || accounts.some((id) => !/^\d{1,32}$/.test(id))) {
                throw new Error("Nhập ID TKQC dạng số, mỗi ID một dòng.");
              }
              const results: Request[] = [];
              for (const account of accounts) {
                try {
                  results.push(
                    await postJson<Request>("/ad-accounts/share-bm", {
                      customer_id: Number(customer),
                      ad_account_id: account,
                      business_id: cleanBm,
                      share_mode: mode,
                      target_value: target,
                      tasks,
                      role: "EMPLOYEE",
                    })
                  );
                } catch (e) {
                  setError((previous) => `${previous}\n${account}: ${e instanceof Error ? e.message : "Không tạo được yêu cầu."}`.trim());
                }
              }
              if (results.length) {
                setRows((prev) => upsertShareRows(prev, results));
              }
              setNotice(`Đã xử lý ${results.length}/${accounts.length} yêu cầu. ${results.filter((r) => r.status === "ASSIGNED").length} đã cấp quyền.`);
              const failed = results.filter((r) => r.status === "FAILED");
              if (failed.length) {
                setError((previous) => [previous, ...failed.map((r) => `${r.ad_account_id}: ${r.error_message}`)].filter(Boolean).join("\n"));
              }
            }).finally(() => setSubmitting(false));
          }}
        >
          <fieldset className="space-y-3">
            <label className="block space-y-1">
              <span className="font-medium">Khách hàng</span>
              <select className="block w-full rounded border p-2 text-slate-900" value={customer} onChange={(e) => setCustomer(e.target.value)} required>
                <option value="">Chọn khách</option>
                {customers.map((c) => (
                  <option key={c.id} value={c.id}>{c.name}</option>
                ))}
              </select>
            </label>

            <label className="block space-y-1">
              <span className="font-medium">BM nguồn</span>
              <select className="block w-full rounded border p-2 text-slate-900 tabular-nums" value={bm} onChange={(e) => setBm(e.target.value)}>
                <option value="">Chọn BM nguồn</option>
                {bms.map((b) => (
                  <option key={b.bm_id} value={b.bm_id}>{b.name} · {b.bm_id}</option>
                ))}
              </select>
              <input
                className="mt-1 w-full rounded border p-2 font-mono tabular-nums text-slate-900"
                aria-label="BM nguồn ID"
                required
                pattern="[0-9]+"
                value={bm}
                onChange={(e) => setBm(e.target.value)}
                placeholder="Hoặc nhập BM ID nguồn"
              />
            </label>

            <label className="block space-y-1">
              <span className="font-medium">Cách chia sẻ</span>
              <select
                className="block w-full rounded border p-2 text-slate-900"
                value={mode}
                onChange={(e) => {
                  setMode(e.target.value as "email" | "partner_bm");
                  setTarget("");
                }}
              >
                <option value="email">Email BM</option>
                <option value="partner_bm">BM ID đối tác</option>
              </select>
            </label>

            <label className="block space-y-1">
              <span className="font-medium">{mode === "email" ? "Email nhận lời mời (EMPLOYEE)" : "BM ID đối tác"}</span>
              <input
                className={`block w-full rounded border p-2 text-slate-900 ${mode === "partner_bm" ? "font-mono tabular-nums" : ""}`}
                type={mode === "email" ? "email" : "text"}
                value={target}
                onChange={(e) => setTarget(e.target.value)}
                required
              />
            </label>

            <label className="block space-y-1">
              <span className="font-medium">ID TKQC</span>
              <textarea
                rows={4}
                className="block w-full rounded border p-2 font-mono tabular-nums text-slate-900"
                required
                value={ids}
                onChange={(e) => setIds(e.target.value)}
                placeholder="Mỗi ID một dòng"
              />
            </label>

            <div className="flex flex-wrap gap-3">
              {availableTasks.map((task) => (
                <label key={task} className="inline-flex items-center gap-1.5 text-xs font-medium">
                  <input
                    type="checkbox"
                    checked={tasks.includes(task)}
                    onChange={(e) => setTasks((old) => (e.target.checked ? [...old, task] : old.filter((t) => t !== task)))}
                  />
                  {task}
                </label>
              ))}
            </div>

            <label className="flex items-start gap-2 text-xs">
              <input type="checkbox" className="mt-0.5" required />
              <span>Tôi xác nhận mời/cấp quyền Meta cho khách đã chọn; giữ nguyên chủ công nợ hiện có.</span>
            </label>

            <div className="flex flex-wrap items-center gap-2 pt-1">
              {canShareBm && (
                <button type="submit" className="btn primary" disabled={submitting || !tasks.length}>
                  {submitting ? "Đang xử lý…" : "Chia sẻ qua Meta API"}
                </button>
              )}
              <button
                type="button"
                className="btn"
                onClick={() => {
                  const selected = ids.split(/[\s,;]+/).map((id) => id.replace(/^act_/, ""));
                  if (
                    rows.some(
                      (row) =>
                        row.status === "PENDING_ACCEPT" &&
                        selected.includes(row.ad_account_id) &&
                        row.share_mode === mode &&
                        row.target_value === target.trim().toLowerCase()
                    )
                  ) {
                    setError("Có yêu cầu đang chờ Accept. Thu hồi/dừng theo dõi yêu cầu đó trước khi chuyển sang Bridge để tránh mời trùng.");
                    return;
                  }
                  fallback();
                }}
              >
                Fallback sang Extension Bridge ↗
              </button>
            </div>
          </fieldset>
        </form>

        {businessSettingsUrl && (
          <p className="text-xs text-slate-600">
            Cần mời tay?{" "}
            <a
              href={businessSettingsUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium text-indigo-600 underline hover:text-indigo-500 tabular-nums"
            >
              Mở Business Settings BM {cleanBm} ↗
            </a>
          </p>
        )}

        {notice && <p role="status" className="rounded border border-emerald-300 bg-emerald-50 p-2 text-emerald-800 whitespace-pre-line">{notice}</p>}
        {error && <p role="alert" className="whitespace-pre-line break-words rounded border border-rose-300 bg-rose-50 p-2 text-rose-800">{error}</p>}
      </div>

      {/* Cột phải: Bảng lịch sử & trạng thái rộng rãi */}
      <div className="xl:col-span-8 min-w-0 overflow-hidden rounded-xl border border-slate-200">
        <div className="flex flex-wrap items-center justify-between gap-2 min-w-0 border-b border-slate-200 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <select
              aria-label="Lọc trạng thái Share"
              className="rounded border p-2 text-slate-900"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="">Mọi trạng thái</option>
              {Object.entries(labels).map(([key, label]) => (
                <option key={key} value={key}>{label}</option>
              ))}
            </select>
            <button type="button" className="btn" onClick={() => void action(load)}>
              ↻ Tải lại
            </button>
          </div>
          <span className="shrink-0 text-xs text-slate-500 tabular-nums">{visibleRows.length} yêu cầu</span>
        </div>

        <div className="w-full max-h-[640px] overflow-x-auto overflow-y-auto bg-white">
          <table className="w-full min-w-[720px] table-fixed text-left text-xs border-collapse [&_th]:!whitespace-normal [&_td]:!whitespace-normal [&_th]:!px-4 [&_th]:!py-3 [&_td]:!px-4 [&_td]:!py-3">
            <thead className="bg-slate-50 text-slate-700 border-b border-slate-200">
              <tr>
                <th className="w-[150px] px-4 py-3 font-semibold whitespace-normal break-words">TKQC / BM NGUỒN</th>
                <th className="w-[200px] px-4 py-3 font-semibold whitespace-normal break-words">KHÁCH HÀNG / NGƯỜI NHẬN</th>
                <th className="w-[115px] px-4 py-3 font-semibold whitespace-normal break-words">TRẠNG THÁI</th>
                <th className="px-4 py-3 font-semibold whitespace-normal break-words">CHI TIẾT KẾT QUẢ</th>
                <th className="w-[110px] px-4 py-3 font-semibold whitespace-normal break-words text-right">THAO TÁC</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {visibleRows.map((row) => {
                const isRevokedNote = row.status === "REVOKED" && Boolean(row.error_message);
                const matchedCustomer = customers.find((c) => Number(c.id) === Number(row.customer_id));
                const customerLabel = matchedCustomer ? `${matchedCustomer.name} (#${row.customer_id})` : `Khách #${row.customer_id}`;
                return (
                  <tr key={row.id} aria-busy={busyRowIds.has(row.id)} className="align-top hover:bg-slate-50/70">
                    <td className="px-4 py-3 font-mono tabular-nums break-all">
                      <div className="font-semibold text-slate-900">{row.ad_account_id}</div>
                      <div className="text-[11px] text-slate-500">BM {row.business_id}</div>
                    </td>
                    <td className="px-4 py-3 whitespace-normal break-words">
                      <div className="font-medium text-slate-900">{customerLabel}</div>
                      <div className={`text-slate-700 break-all ${row.share_mode === "partner_bm" ? "font-mono tabular-nums" : ""}`}>
                        {row.target_value}
                      </div>
                      <div className="text-[11px] text-slate-500">{row.tasks.join(", ")}</div>
                    </td>
                    <td className="px-4 py-3 whitespace-normal">
                      <span className={`inline-block max-w-full rounded-full border px-2 py-0.5 text-[11px] font-semibold ${statusBadgeClasses[row.status] || "bg-slate-100 text-slate-700 border-slate-200"}`}>
                        {labels[row.status] || row.status}
                      </span>
                      <div className="mt-1 text-[11px] text-slate-500 tabular-nums">Lượt xử lý: {row.attempts}</div>
                    </td>
                    <td className="px-4 py-3 whitespace-normal break-words [overflow-wrap:anywhere] space-y-1.5">
                      {row.error_message && (
                        isRevokedNote ? (
                          <p className="rounded border border-slate-300 bg-slate-100 px-2 py-1 text-[11px] text-slate-700 whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
                            {row.error_message}
                          </p>
                        ) : (
                          <p className="rounded border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] text-rose-700 whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
                            {row.error_message}
                          </p>
                        )
                      )}
                      {row.invite_link && (
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            className="btn"
                            disabled={busyRowIds.has(row.id)}
                            onClick={() =>
                              void navigator.clipboard
                                .writeText(row.invite_link!)
                                .then(() => setNotice("Đã copy link mời."))
                                .catch(() => setError("Không sao chép được link."))
                            }
                          >
                            Copy link mời
                          </button>
                        </div>
                      )}
                      {!row.error_message && !row.invite_link && <span className="text-slate-400">—</span>}
                    </td>
                    <td className="px-4 py-3 text-right whitespace-normal [&_.btn]:max-w-full [&_.btn]:!whitespace-normal [&_.btn]:break-words">
                      <div className="flex flex-col items-end gap-1.5">
                        {["PENDING_ACCEPT", "FAILED"].includes(row.status) && (
                          <button
                            type="button"
                            className="btn"
                            disabled={busyRowIds.has(row.id)}
                            onClick={() =>
                              void rowAction(row.id, async () => {
                                const r = await postJson<Request>(`/ad-accounts/share-bm/${row.id}/verify`, {});
                                setRows((prev) => upsertShareRows(prev, [r]));
                                setNotice(labels[r.status] || r.status);
                                if (r.error_message) setError(r.error_message);
                              })
                            }
                          >
                            Kiểm tra lại
                          </button>
                        )}
                        {row.backup_available && row.share_mode === "email" && onBridge && (
                          <button
                            type="button"
                            className="btn"
                            disabled={busyRowIds.has(row.id)}
                            onClick={() => {
                              if (rows.some((other) => other.status === "PENDING_ACCEPT" && other.business_id === row.business_id && other.target_value === row.target_value)) {
                                setError("Có lời mời đang chờ Accept cho email/BM này. Kiểm tra trên Meta trước khi chuyển kênh.");
                                return;
                              }
                              onBridge({
                                businessId: row.business_id,
                                accountIds: [row.ad_account_id],
                                email: row.target_value,
                                customerId: row.customer_id,
                                tasks: row.tasks,
                                error: row.error_message,
                              });
                            }}
                          >
                            Dùng Extension dự phòng
                          </button>
                        )}
                        {row.status !== "REVOKED" && canRevokeBm && (
                          <button
                            type="button"
                            className="btn text-rose-600"
                            disabled={busyRowIds.has(row.id)}
                            onClick={() => {
                              if (window.confirm(`Thu hồi quyền TKQC ${row.ad_account_id} của ${row.target_value}?`)) {
                                void rowAction(row.id, async () => {
                                  const r = await postJson<Request>(`/ad-accounts/share-bm/${row.id}/revoke`, {});
                                  setRows((prev) => upsertShareRows(prev, [r]));
                                  setNotice(labels[r.status] || r.status);
                                  if (r.error_message && r.status !== "REVOKED") setError(r.error_message);
                                });
                              }
                            }}
                          >
                            Thu hồi
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!visibleRows.length && <p className="p-4 text-center text-xs text-slate-500">Chưa có yêu cầu phù hợp.</p>}
        </div>
      </div>
    </section>
  );
}
