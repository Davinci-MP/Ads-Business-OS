"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE, apiFetch, fetchJson, postJson } from "../../lib/api";
import { PushControls } from "../../components/push-controls";
import { useInbox, type InboxEvent } from "../../components/inbox-provider";
import {
  applyMessageEvent, applyReadEvent, buildSendBody, inboxLink, contactKindLabel, contactMeta, contactTitle, formatBadge, isSendKey, validateImageFile,
  type InboxContact,
} from "../../lib/inbox.mjs";

type Preview = { id: number; text: string; direction: string; sent_at: string | null; sender_name: string; has_media: boolean };
type Conversation = {
  chat_id: string; kind: "group" | "private"; title: string; customer_id: number | null; customer_name: string | null;
  customer_count: number; last_message: Preview; unread_count: number; last_read_at: string | null; status: "AWAITING_REPLY" | "REPLIED";
};
type Msg = {
  id: number; direction: "INBOUND" | "OUTBOUND"; text: string; sent_at: string | null; sender_name: string; sender_kind: string;
  status: string; send_error: string | null; has_image: boolean;
  reply_to: { message_id: number | null; text: string; sender_name: string | null } | null;
  bill: { id: number; status: string; amount: string | null; currency: string | null } | null;
};
type Detail = {
  kind: string;
  customers: Array<{ id: number; name: string; telegram_username: string | null; balances: Record<string, string>;
    ad_accounts: Array<{ act_id: string; name: string; status: string }>; live_accounts: number; die_accounts: number }>;
};

const fmtTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString("vi-VN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" }) : "");

function ChatImage({ id }: { id: number }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let revoked: string | null = null;
    const controller = new AbortController();
    apiFetch(`${API_BASE}/api/v1/inbox/messages/${id}/image`, { cache: "no-store", signal: controller.signal })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error("img"))))
      .then((b) => { revoked = URL.createObjectURL(b); setUrl(revoked); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => { controller.abort(); if (revoked) URL.revokeObjectURL(revoked); };
  }, [id]);
  if (failed) return <span className="text-xs opacity-70">[Không tải được ảnh]</span>;
  if (!url) return <span className="text-xs opacity-70">Đang tải ảnh…</span>;
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={url} alt="Ảnh trong hội thoại" style={{ maxWidth: 260, maxHeight: 260, borderRadius: 8, display: "block" }} />;
}

const readBase64 = (file: File) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
  reader.onerror = () => reject(new Error("Không đọc được ảnh."));
  reader.readAsDataURL(file);
});

export function InboxClient() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = params.get("chat_id") ?? params.get("chat");
  const { subscribe, setActiveChat, refreshUnread } = useInbox();
  const [items, setItems] = useState<Conversation[]>([]);
  const [filter, setFilter] = useState<"all" | "unread">("all");
  const [tab, setTab] = useState<"chats" | "contacts">("chats");
  const [contacts, setContacts] = useState<InboxContact[]>([]);
  const [contactsError, setContactsError] = useState<string | null>(null);
  const tabRef = useRef(tab);
  const [q, setQ] = useState("");
  const [listError, setListError] = useState<string | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [text, setText] = useState("");
  const [replyTo, setReplyTo] = useState<Msg | null>(null);
  const [image, setImage] = useState<{ file: File; preview: string } | null>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const selectedRef = useRef<string | null>(null);
  const itemsRef = useRef<Conversation[]>([]);
  const messagesRef = useRef<Msg[]>([]);
  const filterRef = useRef(filter);
  const qRef = useRef(q);
  tabRef.current = tab;
  selectedRef.current = selected; filterRef.current = filter; qRef.current = q;
  itemsRef.current = items; messagesRef.current = messages;

  const loadList = useCallback(async () => {
    try {
      const qs = new URLSearchParams({ limit: "100" });
      if (qRef.current.trim()) qs.set("q", qRef.current.trim());
      if (filterRef.current === "unread") qs.set("unread_only", "true");
      const data = await fetchJson<{ items: Conversation[] }>(`/inbox/conversations?${qs}`);
      setItems(data.items); setListError(null);
    } catch (e) { setListError(e instanceof Error ? e.message : "Không tải được danh sách."); }
  }, []);

  const loadMessages = useCallback(async (chat: string, markRead: boolean) => {
    try {
      const data = await fetchJson<{ messages: Msg[]; has_more: boolean }>(`/inbox/conversations/${encodeURIComponent(chat)}/messages?limit=50`);
      if (selectedRef.current !== chat) return;
      setMessages(data.messages); setHasMore(data.has_more);
      if (markRead && document.visibilityState === "visible") {
        await postJson(`/inbox/conversations/${encodeURIComponent(chat)}/read`);
        setItems((prev) => applyReadEvent(prev, chat)); refreshUnread();
      }
    } catch (e) { setError(e instanceof Error ? e.message : "Không tải được tin nhắn."); }
  }, [refreshUnread]);

  // Tin mới của hội thoại đang mở: chỉ lấy phần gia tăng (after_id) thay vì tải lại 50 tin.
  const loadNewMessages = useCallback(async (chat: string, markRead: boolean) => {
    const last = messagesRef.current.reduce((max, m) => Math.max(max, m.id), 0);
    if (!last) { await loadMessages(chat, markRead); return; }
    try {
      const data = await fetchJson<{ messages: Msg[] }>(`/inbox/conversations/${encodeURIComponent(chat)}/messages?after_id=${last}&limit=100`);
      if (selectedRef.current !== chat) return;
      if (data.messages.length) {
        setMessages((prev) => {
          const have = new Set(prev.map((m) => m.id));
          return [...prev, ...data.messages.filter((m) => !have.has(m.id))];
        });
      }
      if (markRead && document.visibilityState === "visible") {
        void postJson(`/inbox/conversations/${encodeURIComponent(chat)}/read`).then(() => refreshUnread()).catch(() => undefined);
      }
    } catch { void loadMessages(chat, markRead); }
  }, [loadMessages, refreshUnread]);

  const loadContacts = useCallback(async () => {
    try {
      const qs = new URLSearchParams({ limit: "300" });
      if (qRef.current.trim()) qs.set("q", qRef.current.trim());
      const data = await fetchJson<{ items: InboxContact[] }>(`/inbox/contacts?${qs}`);
      setContacts(data.items); setContactsError(null);
    } catch (e) { setContactsError(e instanceof Error ? e.message : "Không tải được danh bạ."); }
  }, []);

  useEffect(() => { if (tab === "contacts") { const t = setTimeout(() => void loadContacts(), 250); return () => clearTimeout(t); } }, [tab, q, loadContacts]);

  // Bấm thông báo khi /inbox đã mở: Service Worker gửi postMessage để chọn đúng hội thoại.
  useEffect(() => {
    if (!("serviceWorker" in navigator)) return;
    const onMessage = (event: MessageEvent) => {
      const data = event.data as { type?: string; chat_id?: string } | null;
      if (data?.type === "open-chat" && data.chat_id) router.push(inboxLink(data.chat_id));
    };
    navigator.serviceWorker.addEventListener("message", onMessage);
    return () => navigator.serviceWorker.removeEventListener("message", onMessage);
  }, [router]);

  useEffect(() => { const t = setTimeout(() => void loadList(), 250); return () => clearTimeout(t); }, [q, filter, loadList]);

  useEffect(() => {
    setActiveChat(selected);
    setMessages([]); setDetail(null); setReplyTo(null); setError(null); setHasMore(false);
    if (!selected) return () => setActiveChat(null);
    void loadMessages(selected, true);
    fetchJson<Detail>(`/inbox/conversations/${encodeURIComponent(selected)}`).then(setDetail).catch(() => undefined);
    return () => setActiveChat(null);
  }, [selected, loadMessages, setActiveChat]);

  useEffect(() => {
    return subscribe((event: InboxEvent) => {
      if (event.type === "resync") { void loadList(); if (selectedRef.current) void loadMessages(selectedRef.current, true); return; }
      if (event.type === "read" && event.chat_id) { setItems((prev) => applyReadEvent(prev, event.chat_id as string)); return; }
      if (event.type !== "message" || !event.chat_id) return;
      const viewing = selectedRef.current === event.chat_id;
      const next = applyMessageEvent(itemsRef.current, event, viewing && document.visibilityState === "visible" ? event.chat_id : null);
      if (next && filterRef.current === "all" && !qRef.current.trim()) setItems(next); else void loadList();
      if (viewing) void loadNewMessages(event.chat_id, event.direction === "INBOUND");
    });
  }, [subscribe, loadList, loadMessages, loadNewMessages]);

  useEffect(() => { const el = scroller.current; if (el) el.scrollTop = el.scrollHeight; }, [messages.length, selected]);
  useEffect(() => () => { if (image) URL.revokeObjectURL(image.preview); }, [image]);

  const pickImage = (file: File | null | undefined) => {
    const problem = validateImageFile(file);
    if (problem) { setError(problem); return; }
    setError(null);
    setImage({ file: file as File, preview: URL.createObjectURL(file as File) });
  };

  const send = async () => {
    if (!selected || sending || (!text.trim() && !image)) return;
    setSending(true); setError(null);
    try {
      const body = buildSendBody({
        text, replyToId: replyTo?.id ?? null,
        imageBase64: image ? await readBase64(image.file) : null, imageMime: image?.file.type ?? null,
      });
      await postJson(`/inbox/conversations/${encodeURIComponent(selected)}/messages`, body);
      setText(""); setReplyTo(null); setImage(null);
      if (tabRef.current === "contacts") setTab("chats");  // hội thoại mới nhảy lên đầu danh sách chính
      await loadMessages(selected, false); void loadList();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không gửi được tin nhắn.");
      void loadMessages(selected, false);
    } finally { setSending(false); }
  };

  const current = items.find((c) => c.chat_id === selected);
  const contactForSelected = contacts.find((c) => c.chat_id === selected);
  const open = (chat: string) => router.push(inboxLink(chat));
  const border = "1px solid var(--line)";

  return (
    <div className="min-h-0 min-w-0 flex-1 overflow-hidden" style={{ border, borderRadius: 12, background: "var(--surface)" }}>
      <div className="grid h-full min-h-0 min-w-0 grid-rows-[minmax(0,1fr)] grid-cols-[minmax(0,1fr)] lg:grid-cols-[320px_minmax(0,1fr)] xl:grid-cols-[320px_minmax(0,1fr)_300px]">
        {/* Cột trái: danh sách hội thoại */}
        <section className={`${selected ? "hidden lg:flex" : "flex"} h-full min-h-0 flex-col overflow-hidden`} style={{ borderRight: border }} aria-label="Danh sách hội thoại">
          <div className="shrink-0 p-3 flex flex-col gap-2" style={{ borderBottom: border }}>
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Tìm khách, nhóm, nội dung…" aria-label="Tìm hội thoại"
              className="w-full" style={{ padding: "8px 10px", border, borderRadius: 8, background: "var(--surface-2)" }} />
            <div role="group" aria-label="Bộ lọc" className="flex flex-wrap gap-2">
              {([["all", "Tất cả"], ["unread", "Chưa đọc"]] as const).map(([key, label]) => (
                <button key={key} type="button" className="btn" aria-pressed={tab === "chats" && filter === key} onClick={() => { setFilter(key); setTab("chats"); }}
                  style={{ fontSize: 12, fontWeight: 600, background: tab === "chats" && filter === key ? "#2563eb" : undefined, color: tab === "chats" && filter === key ? "#fff" : undefined }}>{label}</button>
              ))}
              <button type="button" className="btn" aria-pressed={tab === "contacts"} onClick={() => setTab("contacts")}
                style={{ fontSize: 12, fontWeight: 600, background: tab === "contacts" ? "#2563eb" : undefined, color: tab === "contacts" ? "#fff" : undefined }}>+ Nhắn mới</button>
            </div>
            <PushControls />
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
            {tab === "contacts" && (
              <>
                <p className="px-3 pt-2 text-xs opacity-70">Danh bạ khách đã liên kết Telegram — chọn để nhắn mở đầu. Chat riêng chỉ gửi được khi khách đã bấm /start với bot.</p>
                {contactsError && <p className="p-3 text-sm" role="alert">{contactsError}</p>}
                {!contactsError && contacts.length === 0 && <p className="p-4 text-sm opacity-70">Không có khách/nhóm phù hợp.</p>}
                {contacts.map((c) => (
                  <button key={c.chat_id} type="button" onClick={() => open(c.chat_id)} className="w-full text-left"
                    aria-current={c.chat_id === selected ? "true" : undefined}
                    style={{ padding: "10px 12px", borderBottom: border, background: c.chat_id === selected ? "var(--surface-3)" : "transparent", display: "block" }}>
                    <div className="flex items-center gap-2">
                      <strong className="truncate flex-1 text-sm">{c.chat_type === "group" ? "👥 " : "👤 "}{contactTitle(c)}</strong>
                      <span className="text-xs shrink-0" style={{ padding: "1px 6px", borderRadius: 6, border }}>{contactKindLabel(c)}</span>
                    </div>
                    <div className="text-xs mt-1 opacity-80 truncate">
                      {contactMeta(c)}{c.has_messages ? "" : " · Chưa có tin nhắn"}
                    </div>
                  </button>
                ))}
              </>
            )}
            {tab === "chats" && listError && <p className="p-3 text-sm" role="alert">{listError}</p>}
            {tab === "chats" && !listError && items.length === 0 && <p className="p-4 text-sm opacity-70">Chưa có hội thoại nào.</p>}
            {tab === "chats" && items.map((c) => (
              <button key={c.chat_id} type="button" onClick={() => open(c.chat_id)} className="w-full text-left"
                aria-current={c.chat_id === selected ? "true" : undefined}
                style={{ padding: "10px 12px", borderBottom: border, background: c.chat_id === selected ? "var(--surface-3)" : "transparent", display: "block" }}>
                <div className="flex items-center gap-2">
                  <strong className="truncate flex-1 text-sm">{c.kind === "group" ? "👥 " : ""}{c.title}</strong>
                  <span className="text-xs opacity-60 shrink-0">{fmtTime(c.last_message.sent_at)}</span>
                </div>
                <div className="flex items-center gap-2 mt-1">
                  <span className="truncate flex-1 text-xs opacity-80">
                    {c.last_message.direction === "OUTBOUND" ? "Bạn/Nhân viên: " : `${c.last_message.sender_name}: `}{c.last_message.text}
                  </span>
                  {c.unread_count > 0 && (
                    <span style={{ background: "#dc2626", color: "#fff", borderRadius: 10, minWidth: 20, height: 20, padding: "0 6px", fontSize: 11, fontWeight: 700, display: "inline-flex", alignItems: "center", justifyContent: "center" }}>
                      {formatBadge(c.unread_count)}
                    </span>
                  )}
                </div>
                <div className="text-xs mt-1" style={{ color: c.status === "AWAITING_REPLY" ? "#b45309" : "#047857" }}>
                  {c.status === "AWAITING_REPLY" ? "Chờ trả lời" : "Đã trả lời"}{c.customer_name ? ` · ${c.customer_name}` : ""}
                </div>
              </button>
            ))}
          </div>
        </section>

        {/* Cột giữa: chat 2 chiều */}
        <section className={`${selected ? "flex" : "hidden lg:flex"} h-full min-h-0 min-w-0 flex-col overflow-hidden`} aria-label="Nội dung hội thoại">
          {!selected ? (
            <div className="m-auto text-sm opacity-70 p-6">Chọn một hội thoại để bắt đầu.</div>
          ) : (
            <>
              <div className="shrink-0 flex items-center gap-2 p-3" style={{ borderBottom: border }}>
                <button type="button" className="btn lg:!hidden" onClick={() => router.push("/inbox")} aria-label="Quay lại danh sách">←</button>
                <strong className="truncate">{current?.title ?? (contactForSelected ? contactTitle(contactForSelected) : selected)}</strong>
              </div>
              <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-3 flex flex-col gap-2" aria-live="polite">
                {hasMore && <p className="text-xs text-center opacity-60">Hiển thị 50 tin gần nhất</p>}
                {messages.map((m) => {
                  const mine = m.direction === "OUTBOUND";
                  return (
                    <div key={m.id} className={`flex ${mine ? "justify-end" : "justify-start"}`}>
                      <div style={{ maxWidth: "78%", padding: "8px 10px", borderRadius: 10, background: mine ? "#dbeafe" : "var(--surface-2)", color: mine ? "#0f172a" : undefined, border: m.status === "FAILED" ? "1px solid #dc2626" : undefined }}>
                        <div className="text-xs font-semibold mb-1" style={{ opacity: 0.75 }}>
                          {mine ? `Nhân viên · ${m.sender_name}` : `Khách · ${m.sender_name}`} · {fmtTime(m.sent_at)}
                        </div>
                        {m.reply_to && (
                          <div className="text-xs mb-1" style={{ borderLeft: "3px solid #2563eb", paddingLeft: 6, opacity: 0.8 }}>
                            {m.reply_to.sender_name ? <b>{m.reply_to.sender_name}: </b> : null}{m.reply_to.text.slice(0, 140)}
                          </div>
                        )}
                        {m.has_image && <ChatImage id={m.id} />}
                        {m.text && <div className="text-sm" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{m.text}</div>}
                        {m.bill && (
                          <Link href="/telegram" className="text-xs underline block mt-1">
                            Bill AI #{m.bill.id} · {m.bill.status}{m.bill.amount ? ` · ${m.bill.amount} ${m.bill.currency ?? ""}` : ""}
                          </Link>
                        )}
                        {m.status === "FAILED" && <div className="text-xs mt-1" style={{ color: "#b91c1c" }} role="alert">Gửi lỗi: {m.send_error}</div>}
                        <button type="button" className="text-xs underline mt-1 opacity-70" onClick={() => setReplyTo(m)}>Trả lời</button>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div className="shrink-0 p-3" style={{ borderTop: border }}>
                {replyTo && (
                  <div className="flex items-center gap-2 text-xs mb-2" style={{ borderLeft: "3px solid #2563eb", paddingLeft: 6 }}>
                    <span className="truncate flex-1">Trả lời {replyTo.sender_name}: {replyTo.text || "[Ảnh]"}</span>
                    <button type="button" className="btn" onClick={() => setReplyTo(null)} aria-label="Huỷ trả lời">✕</button>
                  </div>
                )}
                {image && (
                  <div className="flex items-center gap-2 mb-2">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={image.preview} alt="Ảnh sắp gửi" style={{ height: 64, borderRadius: 6 }} />
                    <button type="button" className="btn" onClick={() => setImage(null)}>Bỏ ảnh</button>
                  </div>
                )}
                {error && <p className="text-xs mb-2" role="alert" style={{ color: "#b91c1c" }}>{error}</p>}
                <div className="flex items-end gap-2">
                  <label className="btn cursor-pointer" title="Chọn ảnh" aria-label="Chọn ảnh để gửi">
                    📎<input type="file" accept="image/jpeg,image/png,image/webp" hidden onChange={(e) => { pickImage(e.target.files?.[0]); e.target.value = ""; }} />
                  </label>
                  <textarea value={text} rows={2} placeholder="Nhập tin nhắn · Enter để gửi, Shift+Enter xuống dòng" aria-label="Nội dung tin nhắn"
                    onChange={(e) => setText(e.target.value)} maxLength={4000}
                    onKeyDown={(e) => { if (isSendKey(e.nativeEvent)) { e.preventDefault(); void send(); } }}
                    onPaste={(e) => { const f = [...e.clipboardData.files].find((x) => x.type.startsWith("image/")); if (f) { e.preventDefault(); pickImage(f); } }}
                    className="flex-1" style={{ padding: "8px 10px", border, borderRadius: 8, background: "var(--surface-2)", resize: "none" }} />
                  <button type="button" className="btn" disabled={sending || (!text.trim() && !image)} onClick={() => void send()}
                    style={{ background: "#2563eb", color: "#fff", fontWeight: 600 }}>{sending ? "Đang gửi…" : "Gửi"}</button>
                </div>
              </div>
            </>
          )}
        </section>

        {/* Cột phải: thông tin khách */}
        <aside className="hidden xl:flex h-full min-h-0 flex-col overflow-y-auto p-3 gap-3" style={{ borderLeft: border }} aria-label="Thông tin khách hàng">
          {!selected && <p className="text-sm opacity-70">Thông tin khách sẽ hiện ở đây.</p>}
          {selected && !detail && <p className="text-sm opacity-70">Đang tải…</p>}
          {detail && detail.customers.length === 0 && <p className="text-sm opacity-70">Hội thoại chưa gắn khách hàng nào.</p>}
          {detail?.customers.map((c) => (
            <div key={c.id} className="text-sm" style={{ border, borderRadius: 10, padding: 10 }}>
              <strong>{c.name}</strong> <span className="opacity-60">#{c.id}</span>
              {c.telegram_username && <div className="text-xs opacity-70">@{c.telegram_username}</div>}
              <div className="mt-2 text-xs font-semibold">Số dư ngân sách</div>
              {Object.keys(c.balances).length === 0 ? <div className="text-xs opacity-70">Chưa có số dư.</div> :
                Object.entries(c.balances).map(([cur, amt]) => <div key={cur} className="text-xs">{Number(amt).toLocaleString("vi-VN")} {cur}</div>)}
              <div className="mt-2 text-xs font-semibold">TK quảng cáo · <span style={{ color: "#047857" }}>{c.live_accounts} LIVE</span> / <span style={{ color: "#b91c1c" }}>{c.die_accounts} DIE</span></div>
              <ul className="text-xs mt-1" style={{ maxHeight: 140, overflowY: "auto" }}>
                {c.ad_accounts.map((a) => <li key={a.act_id} className="truncate">{a.status === "LIVE" ? "🟢" : a.status === "DIE" ? "🔴" : "🟡"} {a.name}</li>)}
              </ul>
              <div className="flex gap-3 mt-2 text-xs">
                <Link href="/customers" className="underline">Khách hàng</Link>
                <Link href="/telegram" className="underline">Bot Telegram</Link>
              </div>
            </div>
          ))}
        </aside>
      </div>
    </div>
  );
}
