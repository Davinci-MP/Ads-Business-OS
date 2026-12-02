"use client";
import { useEffect, useState } from "react";
import { fetchJson, postJson } from "../../lib/api";

type Progress = { status?: string; total: number; successful: number; failed: number; success_rate: string | null;
  target?: number; last_account?: string; last_error?: { account_id?: string; http_status?: number; code?: number; message?: string } };
const labels: Record<string, string> = { RUNNING: "Đang chạy", STOPPED: "Đã dừng", COMPLETED: "Hoàn tất",
  LOW_SUCCESS_RATE: "Đã tự dừng vì tỷ lệ dưới 90%", NO_ELIGIBLE_ACCOUNTS: "Không còn TKQC đủ điều kiện",
  FAILED: "Bị gián đoạn", UNAUTHORIZED: "Không đủ quyền", INTERRUPTED: "Tiến trình bị gián đoạn" };
export function AccessTierPanel() {
  const [progress, setProgress] = useState<Progress | null>(null);
  const [calls, setCalls] = useState(520);
  const [delay, setDelay] = useState(3);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function refresh() { setProgress(await fetchJson<Progress>("/meta-review/access-tier")); }
  useEffect(() => {
    let active = true;
    const poll = () => fetchJson<Progress>("/meta-review/access-tier").then(p => { if (active) setProgress(p); })
      .catch(e => { if (active) setError(e instanceof Error ? e.message : "Không tải được tiến độ."); });
    void poll(); const timer = setInterval(() => void poll(), 1500);
    return () => { active = false; clearInterval(timer); };
  }, []);
  async function action(kind: "start" | "stop") {
    setBusy(true); setError("");
    try { await postJson(`/meta-review/access-tier/${kind}`, kind === "start" ? { calls, delay_seconds: delay } : {}); await refresh(); }
    catch (e) { setError(e instanceof Error ? e.message : "Thao tác thất bại."); }
    finally { setBusy(false); }
  }
  const running = progress?.status === "RUNNING";
  return <section className="md:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
    <h2 className="text-base font-bold">Marketing API Access Tier · Official OAuth</h2>
    <p className="text-xs text-slate-500">Chỉ GET nhẹ trên TKQC LIVE đã xác nhận quyền. Tự dừng khi tỷ lệ dưới 90%; cooldown 24 giờ khi lỗi quyền hoặc giới hạn tần suất. <a className="text-blue-600" href="/adscheck?review=1">Kết nối OAuth ↗</a></p>
    <div className="mt-3 flex flex-wrap items-end gap-3">
      <label>Số calls<input className="block rounded border p-2" type="number" min={1} max={2000} value={calls} onChange={e => setCalls(Number(e.target.value))} disabled={running || busy} /></label>
      <label>Delay (giây)<input className="block rounded border p-2" type="number" min={2} max={60} value={delay} onChange={e => setDelay(Number(e.target.value))} disabled={running || busy} /></label>
      <button className="btn primary" disabled={busy || running} onClick={() => void action("start")}>Bắt đầu</button>
      <button className="btn border-rose-300 text-rose-700" disabled={busy || !running} onClick={() => void action("stop")}>Dừng khẩn cấp</button>
    </div>
    {progress && <div className="mt-3 flex flex-wrap gap-4 text-sm tabular-nums" aria-live="polite">
      <span>{labels[progress.status || ""] || "Chưa chạy"}</span><span>Tổng: <b>{progress.total}/{progress.target ?? calls}</b></span>
      <span>Thành công: <b>{progress.successful}</b></span><span>Lỗi: <b>{progress.failed}</b></span>
      <span>Tỷ lệ: <b className={Number(progress.success_rate ?? 100) < 90 ? "text-rose-600" : "text-emerald-600"}>{progress.success_rate ?? "—"}%</b></span>
      {progress.last_account && <span>TKQC: {progress.last_account.replace(/^act_/, "")}</span>}
    </div>}
    {progress?.last_error && <p className="mt-2 text-xs text-amber-700">Lỗi gần nhất: HTTP {progress.last_error.http_status ?? "—"} · Meta {progress.last_error.code ?? "—"} {progress.last_error.message}</p>}
    {error && <p role="alert" className="text-rose-600">{error}</p>}
    <p className="mt-2 text-xs text-slate-500">Số liệu trong ứng dụng là số request thực tế; kết quả đủ điều kiện do Meta xác nhận trong App Dashboard.</p>
  </section>;
}
