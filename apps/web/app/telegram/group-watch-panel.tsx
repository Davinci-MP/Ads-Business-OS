"use client";

import { useEffect, useState } from "react";
import { fetchJson, postJson, putJson } from "../../lib/api";
import GroupDirectoryPanel from "./group-directory-panel";

type Group = { group_chat_id: string; title: string; auto_remind: boolean; known_members?: number };
type Config = { groups: Group[]; suggestions: Array<{ group_chat_id: string; title: string }>; webhook_note?: string | null };
type CheckResult = {
  message?: string;
  groups: Array<{ group_chat_id: string; title: string; members: number; username_changes: number; need_linking: string[] }>;
};

const errorText = (error: unknown) => (error instanceof Error ? error.message : "Không thực hiện được.");

export default function GroupWatchPanel() {
  const [config, setConfig] = useState<Config | null>(null);
  const [groups, setGroups] = useState<Group[]>([]);
  const [chatId, setChatId] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState<"save" | "check" | null>(null);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);
  const [result, setResult] = useState<CheckResult | null>(null);
  const [directoryVersion, setDirectoryVersion] = useState(0);

  const apply = (next: Config) => { setConfig(next); setGroups(next.groups); };

  const reload = () => {
    fetchJson<Config>("/telegram/group-watch/config").then(apply)
      .catch((error: unknown) => setFeedback({ ok: false, text: errorText(error) }));
  };

  useEffect(reload, []);

  const dirty = JSON.stringify(groups) !== JSON.stringify(config?.groups ?? []);
  const chatIdValid = /^-\d{5,20}$/.test(chatId.trim()) && !groups.some((g) => g.group_chat_id === chatId.trim());

  const add = (group_chat_id: string, name: string) =>
    setGroups((current) => [...current, { group_chat_id, title: name, auto_remind: false }]);

  const save = async () => {
    setBusy("save");
    setFeedback(null);
    try {
      const next = await putJson<Config>("/telegram/group-watch/config", {
        groups: groups.map(({ group_chat_id, title: name, auto_remind }) => ({ group_chat_id, title: name, auto_remind })),
      });
      apply(next);
      setDirectoryVersion((version) => version + 1);
      setFeedback({ ok: true, text: next.webhook_note || "Đã lưu cấu hình theo dõi nhóm." });
    } catch (error) {
      setFeedback({ ok: false, text: errorText(error) });
    } finally {
      setBusy(null);
    }
  };

  const check = async () => {
    setBusy("check");
    setFeedback(null);
    try {
      setResult(await postJson<CheckResult>("/telegram/group-watch/check", {}));
    } catch (error) {
      setFeedback({ ok: false, text: errorText(error) });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-4">
    <GroupDirectoryPanel key={directoryVersion} locked={dirty || busy !== null} onChanged={reload} />
    <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-4 text-slate-900">
      <div>
        <h2 className="text-sm font-bold">Theo dõi thành viên nhóm công ty</h2>
        <p className="text-xs text-slate-500">
          Bot phải là quản trị viên của nhóm. Telegram không cho liệt kê thành viên: chỉ ghi nhận người đã nhắn tin
          hoặc vào/rời nhóm sau khi bật theo dõi. Đối chiếu username chạy hằng ngày lúc 09:15 (/kiemtranhom).
          Bật “Tự động nhắc”: chào người mới vào, và mỗi 15 phút (08:00–21:00) nhắc một người chưa đồng bộ, mỗi người
          tối đa 1 lần/24 giờ; tin trong nhóm gửi im lặng và tự xoá sau khoảng 10 phút. Xem trước bằng /unsynced.
        </p>
      </div>

      {groups.length === 0 && <p className="text-xs text-slate-500">Chưa theo dõi nhóm nào.</p>}
      {groups.length > 0 && (
        <div className="table-scroll">
          <table>
            <thead><tr><th>Nhóm</th><th>Chat ID</th><th>Đã biết</th><th>Tự động nhắc</th><th>Thao tác</th></tr></thead>
            <tbody>
              {groups.map((group) => (
                <tr key={group.group_chat_id}>
                  <td>{group.title || "—"}</td>
                  <td className="mono tabular-nums">{group.group_chat_id}</td>
                  <td className="tabular-nums">{group.known_members ?? 0}</td>
                  <td>
                    <input type="checkbox" aria-label={`Tự động nhắc ${group.title || group.group_chat_id}`} checked={group.auto_remind}
                      onChange={(event) => setGroups((current) => current.map((g) =>
                        g.group_chat_id === group.group_chat_id ? { ...g, auto_remind: event.target.checked } : g))} />
                  </td>
                  <td>
                    <button type="button" className="btn danger" onClick={() => setGroups((current) => current.filter((g) => g.group_chat_id !== group.group_chat_id))}>
                      Bỏ theo dõi
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {!!config?.suggestions.some((s) => !groups.some((g) => g.group_chat_id === s.group_chat_id)) && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span>Nhóm của Team:</span>
          {config.suggestions.filter((s) => !groups.some((g) => g.group_chat_id === s.group_chat_id)).map((s) => (
            <button key={s.group_chat_id} type="button" className="btn" onClick={() => add(s.group_chat_id, s.title)}>+ {s.title}</button>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-end gap-2">
        <label className="text-xs">Chat ID nhóm (bắt đầu bằng -)
          <input value={chatId} onChange={(event) => setChatId(event.target.value)} placeholder="-1001234567890" className="mt-1 block" />
        </label>
        <label className="text-xs">Tên gợi nhớ
          <input value={title} maxLength={120} onChange={(event) => setTitle(event.target.value)} className="mt-1 block" />
        </label>
        <button type="button" className="btn" disabled={!chatIdValid}
          onClick={() => { add(chatId.trim(), title.trim()); setChatId(""); setTitle(""); }}>
          Thêm nhóm
        </button>
      </div>

      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn primary" disabled={!dirty || busy !== null} onClick={save}>
          {busy === "save" ? "Đang lưu…" : "Lưu cấu hình"}
        </button>
        <button type="button" className="btn" disabled={dirty || !groups.length || busy !== null} onClick={check}>
          {busy === "check" ? "Đang kiểm tra…" : "Kiểm tra ngay"}
        </button>
      </div>

      {feedback && <p role={feedback.ok ? "status" : "alert"} className={`text-xs ${feedback.ok ? "text-emerald-700" : "text-red-700"}`}>{feedback.text}</p>}
      {result && (
        <ul className="space-y-1 text-xs tabular-nums">
          {result.message && <li>{result.message}</li>}
          {result.groups.map((group) => (
            <li key={group.group_chat_id}>
              <strong>{group.title}</strong>: {group.members} thành viên đã biết · {group.username_changes} đổi username ·
              chưa đồng bộ ({group.need_linking.length}): {group.need_linking.join(", ") || "không có"}
            </li>
          ))}
        </ul>
      )}
    </section>
    </div>
  );
}
