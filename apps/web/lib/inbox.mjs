// Hàm thuần cho Hộp thư Live Chat (D-102): parse SSE, tiêu đề tab, cập nhật danh sách. Có test node --test.

/** Parser SSE tăng dần: nạp từng đoạn text, trả về các sự kiện đã hoàn chỉnh. Bỏ qua comment (": keepalive"). */
export function createSseParser() {
  let buffer = "";
  return function feed(chunk) {
    buffer += chunk.replace(/\r\n/g, "\n");
    const events = [];
    let idx;
    while ((idx = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      let name = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (!line || line.startsWith(":")) continue;
        if (line.startsWith("event:")) name = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (!data.length) continue;
      try { events.push({ event: name, data: JSON.parse(data.join("\n")) }); } catch { /* bỏ qua khối hỏng */ }
    }
    return events;
  };
}

export function formatBadge(count) {
  const n = Number(count) || 0;
  if (n <= 0) return "";
  return n > 99 ? "99+" : String(n);
}

export function tabTitle(baseTitle, unread, blinkOn = true) {
  const n = Number(unread) || 0;
  return n > 0 && blinkOn ? `(${n}) Tin nhắn mới` : baseTitle;
}

/** Thời gian chờ nối lại: 1s, 2s, 4s ... tối đa 30s. */
export function reconnectDelay(attempt) {
  return Math.min(30000, 1000 * 2 ** Math.max(0, Math.min(attempt, 5)));
}

export function inboxLink(chatId) {
  return `/inbox?chat_id=${encodeURIComponent(String(chatId))}`;
}

/** Tin mới của khách (INBOUND) hoặc của người khác mới cần báo; tin do chính mình gửi thì không. */
export function shouldNotify(event, currentUserId, activeChatId, tabVisible) {
  if (!event || event.type !== "message" || event.direction !== "INBOUND") return false;
  if (event.sent_by_user_id != null && event.sent_by_user_id === currentUserId) return false;
  return !(tabVisible && activeChatId && String(activeChatId) === String(event.chat_id));
}

export function notificationText(event) {
  return { title: event.sender_name || "Khách hàng", body: event.preview || "Tin nhắn mới" };
}

/** Áp sự kiện `message` vào danh sách hội thoại; trả null nếu hội thoại chưa có (cần tải lại từ API). */
export function applyMessageEvent(items, event, activeChatId) {
  const idx = items.findIndex((c) => String(c.chat_id) === String(event.chat_id));
  if (idx < 0) return null;
  const old = items[idx];
  const inbound = event.direction === "INBOUND";
  const viewing = activeChatId && String(activeChatId) === String(event.chat_id);
  const updated = {
    ...old,
    unread_count: inbound && !viewing ? (old.unread_count || 0) + 1 : inbound ? old.unread_count || 0 : 0,
    status: inbound ? "AWAITING_REPLY" : "REPLIED",
    last_message: {
      ...old.last_message, id: event.message_id, text: event.preview, direction: event.direction,
      sender_name: event.sender_name || old.last_message?.sender_name, sent_at: new Date().toISOString(), has_media: false,
    },
  };
  return [updated, ...items.slice(0, idx), ...items.slice(idx + 1)];
}

export function applyReadEvent(items, chatId) {
  return items.map((c) => (String(c.chat_id) === String(chatId) ? { ...c, unread_count: 0 } : c));
}

const IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"];
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;

export function validateImageFile(file) {
  if (!file) return "Chưa chọn ảnh.";
  if (!IMAGE_TYPES.includes(file.type)) return "Chỉ hỗ trợ ảnh JPEG, PNG hoặc WebP.";
  if (file.size > MAX_IMAGE_BYTES) return "Ảnh vượt quá 5MB.";
  return null;
}

/** Enter gửi, Shift+Enter xuống dòng; không gửi khi đang gõ IME (tiếng Việt). */
export function isSendKey(event) {
  return event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229;
}

export function buildSendBody({ text, replyToId, imageBase64, imageMime }) {
  const body = { text: (text || "").trim() };
  if (replyToId != null) body.reply_to_message_id = replyToId;
  if (imageBase64) { body.image_base64 = imageBase64; body.image_mime = imageMime; }
  return body;
}

/** Danh bạ: tên hiển thị, dòng phụ (#ID · @username · Chat riêng/Nhóm) và nhãn loại chat. */
export function contactTitle(c) {
  return (c.chat_type === "group" ? c.group_title || c.customer_name : c.customer_name || c.telegram_username) || c.chat_id;
}
export function contactKindLabel(c) {
  return c.chat_type === "group" ? "Nhóm" : "Chat riêng";
}
export function contactMeta(c) {
  const parts = [];
  if (c.customer_id != null) parts.push(`#${c.customer_id}`);
  if (c.chat_type === "group" && c.customer_name && c.customer_name !== c.group_title) parts.push(c.customer_name);
  if (c.chat_type === "group" && !c.customer_name && c.customer_count > 1) parts.push(`${c.customer_count} khách`);
  if (c.telegram_username) parts.push(`@${String(c.telegram_username).replace(/^@/, "")}`);
  return parts.join(" · ");
}

// ---- Cột phải: ngữ cảnh khách (D-107) ----

/** Số tiền theo đúng tiền tệ gốc (không quy đổi). null/rỗng/không phải số -> "—" (không bịa 0). */
export function formatAmount(value, currency = "VND") {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  const cur = String(currency || "VND").trim().toUpperCase();
  if (cur === "VND") return `${new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 0 }).format(Math.round(n))} ₫`;
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency: cur, minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n);
  } catch {
    return `${new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n)} ${cur}`;
  }
}

const STATUS_RANK = { LIVE: 0, DIE: 2 };
/** LIVE lên đầu, DIE cuối, trạng thái khác ở giữa; ổn định theo tên. */
export function sortAccounts(accounts) {
  return [...accounts].sort((a, b) =>
    (STATUS_RANK[a.status] ?? 1) - (STATUS_RANK[b.status] ?? 1) || String(a.name || "").localeCompare(String(b.name || ""), "vi"));
}
export function filterAccounts(accounts, onlyLive) {
  const sorted = sortAccounts(accounts);
  return onlyLive ? sorted.filter((a) => a.status === "LIVE") : sorted;
}
export function accountCounts(accounts) {
  return { live: accounts.filter((a) => a.status === "LIVE").length, die: accounts.filter((a) => a.status === "DIE").length };
}
export function accountDot(status) {
  return status === "LIVE" ? "🟢" : status === "DIE" ? "🔴" : "🟡";
}
/** "Chi tiêu / Cap": tổng đã chi (theo tiền tệ TK) và hạn mức nếu có. */
export function spendCapText(a) {
  const spent = formatAmount(a.total_spend, a.currency);
  return a.spend_cap ? `${spent} / ${formatAmount(a.spend_cap, a.currency)}` : spent;
}
const BILL_LABELS = { PENDING: "Chờ duyệt", APPROVED: "Đã duyệt", REJECTED: "Từ chối" };
export function billStatusLabel(status) { return BILL_LABELS[status] || String(status || "—"); }
export function pendingBillCount(bills) { return bills.filter((b) => b.status === "PENDING").length; }

/** Badge bot: chuyển tiếp TG (allow_bot_inbox) + đã nhắn bot chưa (bot_started: true/false/null). */
export function botBadges(customer) {
  const started = customer.bot_started;
  return [
    { key: "forward", text: `Chuyển tiếp TG: ${customer.allow_bot_inbox ? "Bật" : "Tắt"}`, tone: customer.allow_bot_inbox ? "ok" : "off" },
    { key: "start", text: started === true ? "Đã /start bot" : started === false ? "Chưa /start bot" : "Chưa có chat riêng", tone: started === true ? "ok" : "off" },
  ];
}
/** Kênh của khách, chat riêng trước nhóm; đánh dấu kênh đang mở. */
export function channelChips(channels, selected) {
  return [...channels]
    .sort((a, b) => (a.type === b.type ? 0 : a.type === "private" ? -1 : 1))
    .map((c) => ({ ...c, active: c.chat_id === selected, text: c.type === "group" ? `Nhóm: ${c.label}` : `Chat riêng: ${c.label}` }));
}
/** Chép vào clipboard; trả true/false. Có fallback execCommand cho HTTP/WebView cũ. */
export async function copyText(text, env = globalThis) {
  try {
    if (env.navigator?.clipboard?.writeText) { await env.navigator.clipboard.writeText(text); return true; }
  } catch { /* thử cách dự phòng */ }
  try {
    const doc = env.document;
    if (!doc) return false;
    const ta = doc.createElement("textarea");
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
    doc.body.appendChild(ta); ta.select();
    const ok = doc.execCommand("copy");
    doc.body.removeChild(ta);
    return Boolean(ok);
  } catch { return false; }
}
/** Chỉ cho mở link http(s) (Sheet) ở tab mới. */
export function safeExternalUrl(url) {
  try { const u = new URL(String(url || "")); return u.protocol === "https:" || u.protocol === "http:" ? u.toString() : null; } catch { return null; }
}

const SHEET_STATUS_TEXT = {
  NO_SHEET: "Khách chưa có link Sheet khách xem",
  NO_MONTH_TAB: "Không thấy tab tháng trong Sheet khách xem",
  READ_ERROR: "Không đọc được Sheet khách xem",
};
/** Chi tiêu tháng + số dư từ Sheet khách xem (D-119): map tiền tệ → chuỗi; null khi thiếu (không hiện 0 giả). */
export function sheetAmounts(map) {
  const entries = Object.entries(map || {});
  return entries.length ? entries.map(([cur, amt]) => formatAmount(amt, cur)).join(" · ") : "—";
}
export function sheetStatusHint(status) { return SHEET_STATUS_TEXT[status] || null; }
/** Meta không kết nối trực tiếp → số Meta chỉ là tham khảo (làm mờ, ghi chú "Nguồn Meta (cũ)"). */
export function metaIsStale(finance) { return String(finance?.meta_mode || "").toLowerCase() !== "live"; }
