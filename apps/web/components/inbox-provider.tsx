"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { API_BASE, apiFetch, fetchJson } from "../lib/api";
import { canAccessPath, type AuthUser } from "../lib/rbac";
import {
  createSseParser, inboxLink, notificationText, reconnectDelay, shouldNotify, tabTitle,
} from "../lib/inbox.mjs";

export type InboxEvent = {
  type: string; chat_id?: string; message_id?: number; direction?: string; preview?: string;
  sender_name?: string | null; sent_by_user_id?: number | null; status?: string;
};

type InboxContextValue = {
  enabled: boolean;
  unread: number;
  connected: boolean;
  soundOn: boolean;
  setSoundOn: (value: boolean) => void;
  notifyPermission: NotificationPermission | "unsupported";
  requestNotifications: () => void;
  subscribe: (listener: (event: InboxEvent) => void) => () => void;
  refreshUnread: () => void;
  setActiveChat: (chatId: string | null) => void;
};

const noop = () => undefined;
const InboxContext = createContext<InboxContextValue>({
  enabled: false, unread: 0, connected: false, soundOn: true, setSoundOn: noop, notifyPermission: "unsupported",
  requestNotifications: noop, subscribe: () => noop, refreshUnread: noop, setActiveChat: noop,
});

export const useInbox = () => useContext(InboxContext);

function beep() {
  try {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine"; osc.frequency.value = 880;
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.35);
    osc.connect(gain); gain.connect(ctx.destination);
    osc.start(); osc.stop(ctx.currentTime + 0.35);
    osc.onended = () => void ctx.close();
  } catch { /* trình duyệt chặn âm thanh khi chưa có tương tác */ }
}

export function InboxProvider({ authUser, children }: { authUser: AuthUser | null; children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const enabled = canAccessPath(authUser, "/inbox");
  const userId = authUser?.id ?? null;
  const [unread, setUnread] = useState(0);
  const [connected, setConnected] = useState(false);
  const [soundOn, setSoundState] = useState(true);
  const [notifyPermission, setNotifyPermission] = useState<NotificationPermission | "unsupported">("unsupported");
  const listeners = useRef(new Set<(event: InboxEvent) => void>());
  const activeChat = useRef<string | null>(null);
  const soundRef = useRef(true);
  const [blink, setBlink] = useState(true);
  const baseTitle = useRef("");

  useEffect(() => {
    const stored = localStorage.getItem("adsos.inbox.sound");
    const on = stored !== "off";
    soundRef.current = on; setSoundState(on);
    setNotifyPermission(typeof Notification === "undefined" ? "unsupported" : Notification.permission);
  }, []);

  const setSoundOn = useCallback((value: boolean) => {
    soundRef.current = value; setSoundState(value);
    localStorage.setItem("adsos.inbox.sound", value ? "on" : "off");
  }, []);

  const refreshUnread = useCallback(() => {
    if (!enabled) return;
    fetchJson<{ unread_messages: number }>("/inbox/unread-count")
      .then((r) => setUnread(r.unread_messages)).catch(() => undefined);
  }, [enabled]);

  const requestNotifications = useCallback(() => {
    if (typeof Notification === "undefined") return;
    void Notification.requestPermission().then((p) => setNotifyPermission(p));
  }, []);

  const subscribe = useCallback((listener: (event: InboxEvent) => void) => {
    listeners.current.add(listener);
    return () => { listeners.current.delete(listener); };
  }, []);
  const setActiveChat = useCallback((chatId: string | null) => { activeChat.current = chatId; }, []);

  // Kết nối SSE bằng fetch (EventSource không gửi được header Authorization), tự nối lại với backoff.
  useEffect(() => {
    if (!enabled) { setUnread(0); setConnected(false); return; }
    const controller = new AbortController();
    let attempt = 0;
    let everConnected = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const handle = (event: InboxEvent) => {
      if (event.type === "resync") refreshUnread();
      if (event.type === "message" && event.direction === "INBOUND") setUnread((n) => n + 1);
      // Trả lời/đánh dấu đọc làm giảm chưa đọc: lấy số chính xác từ máy chủ.
      if (event.type === "read" || (event.type === "message" && event.direction === "OUTBOUND")) refreshUnread();
      if (shouldNotify(event, userId, activeChat.current, document.visibilityState === "visible")) {
        if (soundRef.current) beep();
        if (typeof Notification !== "undefined" && Notification.permission === "granted" && document.visibilityState !== "visible") {
          const { title, body } = notificationText(event);
          const n = new Notification(title, { body, tag: `inbox-${event.chat_id}` });
          n.onclick = () => { window.focus(); router.push(inboxLink(String(event.chat_id))); n.close(); };
        }
      }
      listeners.current.forEach((fn) => fn(event));
    };

    const run = async () => {
      try {
        const response = await apiFetch(`${API_BASE}/api/v1/inbox/stream`, {
          headers: { Accept: "text/event-stream" }, cache: "no-store", signal: controller.signal,
        });
        if (response.status === 401 || response.status === 403) return; // hết quyền/phiên: không nối lại
        if (!response.ok || !response.body) throw new Error("stream");
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        const feed = createSseParser();
        setConnected(true); attempt = 0; refreshUnread();
        // Sau khi nối lại, tin có thể đã tới lúc mất kết nối: yêu cầu trang /inbox tải lại để không sót.
        if (everConnected) listeners.current.forEach((fn) => fn({ type: "resync" }));
        everConnected = true;
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          for (const item of feed(decoder.decode(value, { stream: true }))) handle(item.data as InboxEvent);
        }
      } catch { /* mất kết nối: nối lại bên dưới */ }
      if (controller.signal.aborted) return;
      setConnected(false);
      timer = setTimeout(run, reconnectDelay(attempt++));
    };
    refreshUnread();
    void run();
    return () => { controller.abort(); if (timer) clearTimeout(timer); };
  }, [enabled, userId, refreshUnread, router]);

  // Dự phòng khi SSE mất kết nối: hỏi số chưa đọc mỗi 8 giây (và báo trang /inbox tải lại) cho tới khi nối lại được.
  useEffect(() => {
    if (!enabled || connected) return;
    const id = setInterval(() => {
      refreshUnread();
      listeners.current.forEach((fn) => fn({ type: "resync" }));
    }, 8000);
    return () => clearInterval(id);
  }, [enabled, connected, refreshUnread]);

  // Tiêu đề tab nhấp nháy "(N) Tin nhắn mới" khi còn tin chưa đọc.
  useEffect(() => {
    if (!baseTitle.current) baseTitle.current = document.title;
  }, [pathname]);
  useEffect(() => {
    if (unread <= 0) { setBlink(true); document.title = baseTitle.current || document.title.replace(/^\(\d+\) Tin nhắn mới$/, ""); return; }
    const id = setInterval(() => setBlink((b) => !b), 1200);
    return () => clearInterval(id);
  }, [unread]);
  useEffect(() => {
    if (unread <= 0) return;
    if (!baseTitle.current || /^\(\d+\) Tin nhắn mới$/.test(baseTitle.current)) baseTitle.current = "Ads Business OS";
    document.title = tabTitle(baseTitle.current, unread, blink);
  }, [unread, blink]);

  const value = useMemo<InboxContextValue>(() => ({
    enabled, unread, connected, soundOn, setSoundOn, notifyPermission, requestNotifications, subscribe, refreshUnread, setActiveChat,
  }), [enabled, unread, connected, soundOn, setSoundOn, notifyPermission, requestNotifications, subscribe, refreshUnread, setActiveChat]);

  return <InboxContext.Provider value={value}>{children}</InboxContext.Provider>;
}
