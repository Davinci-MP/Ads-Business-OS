import test from "node:test";
import assert from "node:assert/strict";
import {
  applyMessageEvent, applyReadEvent, buildSendBody, createSseParser, formatBadge, inboxLink, isSendKey,
  notificationText, reconnectDelay, shouldNotify, tabTitle, validateImageFile,
} from "../lib/inbox.mjs";

test("SSE parser xử lý đoạn bị cắt, keepalive và JSON hỏng", () => {
  const feed = createSseParser();
  assert.deepEqual(feed('event: ready\ndata: {"type":"ready"}\n'), []);
  assert.deepEqual(feed("\n: keepalive\n\n"), [{ event: "ready", data: { type: "ready" } }]);
  const out = feed('event: message\r\ndata: {"chat_id":"-1","preview":"xin chào"}\r\n\r\nevent: x\ndata: {bad\n\n');
  assert.deepEqual(out, [{ event: "message", data: { chat_id: "-1", preview: "xin chào" } }]);
});

test("badge, tiêu đề tab và backoff", () => {
  assert.equal(formatBadge(0), ""); assert.equal(formatBadge(7), "7"); assert.equal(formatBadge(250), "99+");
  assert.equal(tabTitle("Ads OS", 3), "(3) Tin nhắn mới");
  assert.equal(tabTitle("Ads OS", 3, false), "Ads OS");
  assert.equal(tabTitle("Ads OS", 0), "Ads OS");
  assert.deepEqual([0, 1, 2, 5, 9].map(reconnectDelay), [1000, 2000, 4000, 30000, 30000]);
  assert.equal(inboxLink("-100 1"), "/inbox?chat=-100%201");
});

test("shouldNotify bỏ tin của chính mình, tin đang xem và tin OUTBOUND", () => {
  const ev = { type: "message", direction: "INBOUND", chat_id: "-1", sent_by_user_id: null };
  assert.equal(shouldNotify(ev, 5, null, true), true);
  assert.equal(shouldNotify(ev, 5, "-1", true), false);
  assert.equal(shouldNotify(ev, 5, "-1", false), true);
  assert.equal(shouldNotify({ ...ev, direction: "OUTBOUND", sent_by_user_id: 9 }, 5, null, true), false);
  assert.equal(shouldNotify({ type: "read" }, 5, null, true), false);
  assert.deepEqual(notificationText({ preview: "hi" }), { title: "Khách hàng", body: "hi" });
});

test("applyMessageEvent đẩy hội thoại lên đầu và tính chưa đọc", () => {
  const items = [{ chat_id: "a", unread_count: 0, last_message: {} }, { chat_id: "b", unread_count: 2, last_message: {} }];
  const inbound = applyMessageEvent(items, { chat_id: "b", direction: "INBOUND", message_id: 9, preview: "x", sender_name: "K" }, null);
  assert.deepEqual(inbound.map((c) => c.chat_id), ["b", "a"]);
  assert.equal(inbound[0].unread_count, 3); assert.equal(inbound[0].status, "AWAITING_REPLY");
  const viewing = applyMessageEvent(items, { chat_id: "b", direction: "INBOUND", message_id: 9, preview: "x" }, "b");
  assert.equal(viewing[0].unread_count, 2);
  const outbound = applyMessageEvent(items, { chat_id: "b", direction: "OUTBOUND", message_id: 10, preview: "y" }, null);
  assert.equal(outbound[0].unread_count, 0); assert.equal(outbound[0].status, "REPLIED");
  assert.equal(applyMessageEvent(items, { chat_id: "zzz", direction: "INBOUND" }, null), null);
  assert.equal(applyReadEvent(items, "b")[1].unread_count, 0);
});

test("ảnh, phím gửi và body gửi tin", () => {
  assert.equal(validateImageFile({ type: "image/png", size: 10 }), null);
  assert.match(validateImageFile({ type: "image/gif", size: 10 }), /JPEG/);
  assert.match(validateImageFile({ type: "image/png", size: 6 * 1024 * 1024 }), /5MB/);
  assert.equal(isSendKey({ key: "Enter", shiftKey: false }), true);
  assert.equal(isSendKey({ key: "Enter", shiftKey: true }), false);
  assert.equal(isSendKey({ key: "Enter", shiftKey: false, isComposing: true }), false);
  assert.deepEqual(buildSendBody({ text: " hi ", replyToId: 4 }), { text: "hi", reply_to_message_id: 4 });
  assert.deepEqual(buildSendBody({ text: "", imageBase64: "AA", imageMime: "image/png" }), { text: "", image_base64: "AA", image_mime: "image/png" });
});
