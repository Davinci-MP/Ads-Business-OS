"use client";

import { useState } from "react";
import { fetchJson, postJson, putJson } from "../../lib/api";
import GroupDirectoryPanel from "./group-directory-panel";

type Group = { group_chat_id: string; title: string; auto_remind: boolean };
type Config = { groups: Group[]; webhook_note?: string | null };
type Check = { message?: string; groups: Array<{ group_chat_id: string; title: string; username_changes: number; need_linking: string[] }> };

export default function GroupWatchPanel() {
  const [chatId, setChatId] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);
  const [feedback, setFeedback] = useState("");
  const [result, setResult] = useState<Check | null>(null);

  const add = async () => {
    setBusy(true);
    setFeedback("");
    try {
      // Đọc cấu hình mới nhất để không ghi đè thay đổi vừa duyệt trên Telegram.
      const current = await fetchJson<Config>("/telegram/group-watch/config");
      if (current.groups.some(g => g.group_chat_id === chatId.trim())) throw new Error("Nhóm này đã được theo dõi.");
      const next = await putJson<Config>("/telegram/group-watch/config", {
        groups: [...current.groups.map(({ group_chat_id, title: name, auto_remind }) => ({ group_chat_id, title: name, auto_remind })),
          { group_chat_id: chatId.trim(), title: title.trim(), auto_remind: false }],
      });
      setChatId(""); setTitle(""); setVersion(v => v + 1);
      setFeedback(next.webhook_note || "Đã thêm nhóm vào danh sách theo dõi.");
    } catch (error) { setFeedback(error instanceof Error ? error.message : "Không thêm được nhóm."); }
    finally { setBusy(false); }
  };
  const check = async () => {
    setBusy(true);
    try {
      setResult(await postJson<Check>("/telegram/group-watch/check"));
      setVersion(v => v + 1);
    } catch (error) { setFeedback(error instanceof Error ? error.message : "Không kiểm tra được."); }
    finally { setBusy(false); }
  };

  return <div className="space-y-5">
    <GroupDirectoryPanel key={version} />
    <section className="rounded-xl border border-slate-200 bg-white p-5 text-slate-900">
      <h2 className="text-sm font-bold">Thêm nhóm theo Chat ID</h2>
      <p className="mt-1 text-xs text-slate-500">Bot phải ở trong nhóm. Chỉ ghi nhận thành viên bot đã thấy qua tin nhắn hoặc sự kiện vào/rời nhóm; gõ /sync_group trong nhóm để cấu hình từ Web.</p>
      <div className="mt-4 flex flex-wrap items-end gap-3">
        <label className="text-xs">Chat ID nhóm
          <input className="mt-1 block" value={chatId} onChange={e => setChatId(e.target.value)} placeholder="-1001234567890" disabled={busy} />
        </label>
        <label className="text-xs">Tên gợi nhớ
          <input className="mt-1 block" value={title} maxLength={120} onChange={e => setTitle(e.target.value)} disabled={busy} />
        </label>
        <button type="button" className="btn primary" disabled={busy || !/^-\d{5,20}$/.test(chatId.trim())} onClick={() => void add()}>Thêm nhóm</button>
        <button type="button" className="btn" disabled={busy} onClick={() => void check()}>{busy ? "Đang xử lý…" : "Kiểm tra username ngay"}</button>
      </div>
      {feedback && <p role="status" className="mt-3 text-xs text-slate-600">{feedback}</p>}
      {result && <div className="mt-3 space-y-1 text-xs">
        {result.message && <p>{result.message}</p>}
        {result.groups.map(g => <p key={g.group_chat_id}>{g.title || g.group_chat_id}: {g.username_changes} username đổi, {g.need_linking.length} cần gắn.</p>)}
      </div>}
    </section>
  </div>;
}
