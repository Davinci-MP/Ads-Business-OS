/* Service Worker VEX TECH (D-106): chỉ Web Push + mở đúng hội thoại. KHÔNG cache HTML/API/SSE để tránh session cũ. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch { data = { body: event.data ? event.data.text() : "" }; }
  const title = data.title || "Tin nhắn mới";
  const chatId = data.chat_id || "";
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || "",
    icon: "/vextech-icon-192.png",
    badge: "/vextech-icon-48.png",
    tag: data.tag || (chatId ? `inbox-${chatId}` : "inbox"),
    renotify: true,
    data: { url: data.url || "/inbox", chat_id: chatId },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const info = event.notification.data || {};
  let target = "/inbox";
  try {
    const url = new URL(info.url || "/inbox", self.location.origin);
    if (url.origin === self.location.origin) target = url.pathname + url.search;  // chỉ đường dẫn cùng origin
  } catch { /* giữ /inbox */ }
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const open = all.find((c) => new URL(c.url).pathname.startsWith("/inbox"));
    if (open) {
      await open.focus();
      open.postMessage({ type: "open-chat", chat_id: info.chat_id || "" });
      return;
    }
    await self.clients.openWindow(target);
  })());
});
