"use client";
import { useEffect, useState, type FormEvent } from "react";
import { fetchJson, postJson } from "../../lib/api";
import type { Account } from "./assets";
import { MetaBillingLink } from "../../components/MetaBillingLink";
import { BmShareManager } from "../../components/BmShareManager";

type Member = { id: string; name?: string; role?: string };
export function OfficialAccountAction({ account, mode, report }: {
  account?: Account; mode: "share" | "user" | "cap";
  report: (message: string, success: boolean) => void;
}) {
  const [bm, setBm] = useState("");
  const [members, setMembers] = useState<Member[]>([]);
  const [after, setAfter] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const id = account?.act_id.replace(/^act_/, "");
  const query = `?via_id=${account?.via_profile_id}`;
  useEffect(() => { setBm(account?.bm_id || ""); setMembers([]); setAfter(null); setError(""); }, [account?.act_id, account?.bm_id]);
  if (!account) return <p>Chọn đúng một TKQC để thao tác.</p>;
  if (mode === "share") return <BmShareManager key={account.act_id} accountIds={[account.act_id]} sourceBm={account.bm_id || ""} />;
  async function loadMembers(next?: string) {
    setBusy(true); setError("");
    try {
      const page = await fetchJson<{ items: Member[]; next: string | null }>(`/adscheck/businesses/${bm}/users${query}${next ? `&after=${encodeURIComponent(next)}` : ""}`);
      setMembers(previous => next ? [...previous, ...page.items] : page.items); setAfter(page.next);
    } catch (e) { setError(e instanceof Error ? e.message : "Không tải được thành viên."); }
    finally { setBusy(false); }
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (busy) return;
    const data = new FormData(event.currentTarget);
    setBusy(true); setError("");
    try {
      const path = mode === "cap" ? `/accounts/${id}/settings` : mode === "share" ? "/accounts/share-bm" : "/accounts/assign-bm-user";
      const body = mode === "cap" ? { spend_cap: String(data.get("cap")), confirm: true } : {
        account_id: id, bm_id: bm, tasks: data.getAll("tasks"), confirm: true,
        ...(mode === "user" ? { user_id: String(data.get("user")) } : {}),
      };
      await postJson(`/adscheck${path}${query}`, body);
      report("Meta đã xác nhận thao tác thành công.", true);
    } catch (e) { const message = e instanceof Error ? e.message : "Thao tác thất bại."; setError(message); report(message, false); }
    finally { setBusy(false); }
  }
  return <form onSubmit={submit} key={`${mode}:${id}`}>
    <p>{account.name} · {id}</p><MetaBillingLink accountId={account.act_id} />
    {mode === "cap" ? <label>Spend Cap ({account.currency})<input name="cap" type="number" min="0" step="0.01" required defaultValue={account.spend_cap ?? ""} /></label> : <>
      <label>BM sở hữu TKQC<input value={bm} onChange={e => { setBm(e.target.value); setMembers([]); }} pattern="[0-9]+" required /></label>
      {mode === "user" && <><button type="button" className="ws-button" disabled={busy || !/^\d+$/.test(bm)} onClick={() => void loadMembers()}>Tải Admin / Nhân viên</button>
        <select name="user" required aria-label="Thành viên BM">{members.map(member => <option key={member.id} value={member.id}>{member.name || member.id} · {member.role}</option>)}</select>
        {after && <button type="button" disabled={busy} onClick={() => void loadMembers(after)}>Tải thêm thành viên</button>}</>}
      <div>{["MANAGE", "ADVERTISE", "ANALYZE"].map(task => <label key={task}><input type="checkbox" name="tasks" value={task} defaultChecked={task === "ANALYZE"} />{task}</label>)}</div>
    </>}
    <label><input type="checkbox" required />Xác nhận cập nhật quyền / cấu hình trên Meta</label>
    {error && <p role="alert">{error}</p>}
    <button className="ws-button ws-primary" disabled={busy || (mode === "user" && !members.length)}>{busy ? "Đang xử lý…" : "Thực hiện"}</button>
  </form>;
}
