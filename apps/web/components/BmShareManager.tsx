"use client";
import { useEffect, useState, useCallback } from "react";
import { fetchJson, postJson, getAdsCheckData } from "../lib/api";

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

function isCode100Error(code?: string | null, message?: string | null): boolean {
  if (code === "100") return true;
  if (!message) return false;
  return (
    message.includes("code=100") ||
    message.includes("(#100)") ||
    message.includes("Allows the endpoint to be called by apps with the capability")
  );
}

function upsertShareRows(prev: Request[], incoming: Request[], statusFilter: string): Request[] {
  const byId = new Map(prev.map((item) => [item.id, item]));
  for (const item of incoming) {
    byId.set(item.id, item);
  }
  const merged = Array.from(byId.values()).sort((a, b) => b.id - a.id);
  return statusFilter ? merged.filter((item) => item.status === statusFilter) : merged;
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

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
    if (!initialBms?.length) getAdsCheckData({ tab: "group", page_size: 1000 }).then((r) => setBms(r.items as BM[])).catch((e) => setError(String(e)));
  }, [initialCustomers, initialBms]);

  async function action(run: () => Promise<void>, reload = false) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await run();
      if (reload) await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Thao tác thất bại.");
    } finally {
      setBusy(false);
    }
  }

  const cleanBm = bm.trim();
  const businessSettingsUrl = /^\d+$/.test(cleanBm)
    ? `https://business.facebook.com/settings/people/?business_id=${cleanBm}`
    : null;
  const fallback = onBridge || (() => {
    window.location.href = "/accounts?share=bridge";
  });
  const showCode100Hint = isCode100Error(null, error);

  return (
    <section className="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start text-sm">
      {/* Cột trái: Form thao tác */}
      <div className="xl:col-span-4 min-w-0 space-y-4">
        <div className="space-y-1.5 rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs text-slate-600">
          <p>Email BM sẽ mời khách vào BM nguồn, sau đó cấp quyền Meta khi khách Accept. Một TKQC có thể chia sẻ cho nhiều khách/email (chờ tối đa 72 giờ).</p>
          <p>Chủ công nợ, phí và phân công hiện có được giữ nguyên. Chỉ TKQC chưa có chủ mới được tự gán cho khách đã chọn.</p>
          <p>TKQC thuộc BM nguồn qua owned/client đều gửi được lệnh; Meta quyết định quyền thực tế.</p>
        </div>

        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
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
                setRows((prev) => upsertShareRows(prev, results, filter));
              }
              setNotice(`Đã xử lý ${results.length}/${accounts.length} yêu cầu. ${results.filter((r) => r.status === "ASSIGNED").length} đã cấp quyền.`);
              const failed = results.filter((r) => r.status === "FAILED");
              if (failed.length) {
                setError((previous) => [previous, ...failed.map((r) => `${r.ad_account_id}: ${r.error_message}`)].filter(Boolean).join("\n"));
              }
            });
          }}
        >
          <fieldset disabled={busy} className="space-y-3">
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
              {["ADVERTISE", "ANALYZE", "MANAGE"].map((task) => (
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
              <button type="submit" className="btn primary" disabled={busy || !tasks.length}>
                {busy ? "Đang xử lý…" : "Chia sẻ qua Meta API"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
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

        {showCode100Hint && (
          <div className="rounded-lg border border-amber-300 bg-amber-50 p-2.5 text-xs text-amber-900">
            <strong>Gợi ý lỗi code=100:</strong> Meta App chưa có capability mời user cho BM này — hãy dùng{" "}
            <strong>Extension Bridge</strong> hoặc mời trực tiếp trong{" "}
            {businessSettingsUrl ? (
              <a href={businessSettingsUrl} target="_blank" rel="noopener noreferrer" className="underline font-medium">
                Business Settings của BM nguồn ↗
              </a>
            ) : (
              "Business Settings của BM nguồn"
            )}
            , sau đó bấm <strong>Kiểm tra lại</strong>.
          </div>
        )}

        <p className="text-xs opacity-75">Bridge là luồng dự phòng hiện có; mở luồng dự phòng không đánh dấu yêu cầu API là đã cấp quyền.</p>

        {notice && <p role="status" className="rounded border border-emerald-300 bg-emerald-50 p-2 text-emerald-800 whitespace-pre-line">{notice}</p>}
        {error && <p role="alert" className="whitespace-pre-line break-words rounded border border-rose-300 bg-rose-50 p-2 text-rose-800">{error}</p>}
      </div>

      {/* Cột phải: Bảng lịch sử & trạng thái rộng rãi */}
      <div className="xl:col-span-8 min-w-0 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 min-w-0">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <select
              aria-label="Lọc trạng thái Share"
              disabled={busy}
              className="rounded border p-2 text-slate-900"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="">Mọi trạng thái</option>
              {Object.entries(labels).map(([key, label]) => (
                <option key={key} value={key}>{label}</option>
              ))}
            </select>
            <button type="button" className="btn" onClick={() => void action(load, true)} disabled={busy}>
              ↻ Tải lại
            </button>
          </div>
          <span className="shrink-0 text-xs text-slate-500 tabular-nums">{rows.length} yêu cầu</span>
        </div>

        <div className="w-full overflow-x-auto rounded-lg border border-slate-200 bg-white">
          <table className="w-full table-fixed text-left text-xs border-collapse">
            <thead className="bg-slate-50 text-slate-700 border-b border-slate-200">
              <tr>
                <th className="w-[155px] p-2.5 font-semibold whitespace-nowrap">TKQC / BM nguồn</th>
                <th className="w-[180px] p-2.5 font-semibold">Khách hàng / Người nhận / Quyền</th>
                <th className="w-[120px] p-2.5 font-semibold whitespace-nowrap">Trạng thái</th>
                <th className="p-2.5 font-semibold whitespace-normal break-words">Chi tiết kết quả / Link mời / Lỗi Meta</th>
                <th className="w-[120px] p-2.5 font-semibold whitespace-nowrap text-right">Thao tác</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rows.map((row) => {
                const isRevokedNote = row.status === "REVOKED" && Boolean(row.error_message);
                const rowCode100 = isCode100Error(row.error_code, row.error_message);
                const rowBmUrl = /^\d+$/.test(row.business_id)
                  ? `https://business.facebook.com/settings/people/?business_id=${row.business_id}`
                  : null;
                const matchedCustomer = customers.find((c) => Number(c.id) === Number(row.customer_id));
                const customerLabel = matchedCustomer ? `${matchedCustomer.name} (#${row.customer_id})` : `Khách #${row.customer_id}`;
                return (
                  <tr key={row.id} className="align-top hover:bg-slate-50/70">
                    <td className="w-[155px] p-2.5 font-mono tabular-nums break-all">
                      <div className="font-semibold text-slate-900">{row.ad_account_id}</div>
                      <div className="text-[11px] text-slate-500">BM {row.business_id}</div>
                    </td>
                    <td className="w-[180px] p-2.5 whitespace-normal break-words">
                      <div className="font-medium text-slate-900">{customerLabel}</div>
                      <div className={`text-slate-700 break-all ${row.share_mode === "partner_bm" ? "font-mono tabular-nums" : ""}`}>
                        {row.target_value}
                      </div>
                      <div className="text-[11px] text-slate-500">{row.tasks.join(", ")}</div>
                    </td>
                    <td className="w-[120px] p-2.5 whitespace-nowrap">
                      <span className={`inline-block rounded-full border px-2 py-0.5 text-[11px] font-semibold ${statusBadgeClasses[row.status] || "bg-slate-100 text-slate-700 border-slate-200"}`}>
                        {labels[row.status] || row.status}
                      </span>
                      <div className="mt-1 text-[11px] text-slate-500 tabular-nums">Lượt xử lý: {row.attempts}</div>
                    </td>
                    <td className="p-2.5 whitespace-normal break-words [overflow-wrap:anywhere] space-y-1.5">
                      {row.error_message && (
                        isRevokedNote ? (
                          <p className="rounded border border-slate-300 bg-slate-100 px-2 py-1 text-[11px] text-slate-700 whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
                            {row.error_message}
                          </p>
                        ) : (
                          <div className="space-y-1">
                            <p className="rounded border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] text-rose-700 whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
                              {row.error_message}
                            </p>
                            {rowCode100 && (
                              <p className="rounded border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-900 whitespace-normal break-words">
                                Gợi ý: mời qua Extension Bridge hoặc{" "}
                                {rowBmUrl ? (
                                  <a href={rowBmUrl} target="_blank" rel="noopener noreferrer" className="underline font-medium">
                                    Business Settings BM {row.business_id} ↗
                                  </a>
                                ) : (
                                  "Business Settings của BM nguồn"
                                )}
                                , rồi bấm <strong>Kiểm tra lại</strong>.
                              </p>
                            )}
                          </div>
                        )
                      )}
                      {row.invite_link && (
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            className="btn"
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
                    <td className="w-[120px] p-2.5 text-right whitespace-nowrap">
                      <div className="flex flex-col items-end gap-1.5">
                        {["PENDING_ACCEPT", "FAILED"].includes(row.status) && (
                          <button
                            type="button"
                            className="btn"
                            disabled={busy}
                            onClick={() =>
                              void action(async () => {
                                const r = await postJson<Request>(`/ad-accounts/share-bm/${row.id}/verify`, {});
                                setRows((prev) => upsertShareRows(prev, [r], filter));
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
                            disabled={busy}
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
                        {row.status !== "REVOKED" && (
                          <button
                            type="button"
                            className="btn text-rose-600"
                            disabled={busy}
                            onClick={() => {
                              if (window.confirm(`Thu hồi quyền TKQC ${row.ad_account_id} của ${row.target_value}?`)) {
                                void action(async () => {
                                  const r = await postJson<Request>(`/ad-accounts/share-bm/${row.id}/revoke`, {});
                                  setRows((prev) => upsertShareRows(prev, [r], filter));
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
          {!rows.length && <p className="p-4 text-center text-xs text-slate-500">Chưa có yêu cầu phù hợp.</p>}
        </div>
      </div>
    </section>
  );
}
