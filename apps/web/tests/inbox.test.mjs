import { sheetAmounts, sheetStatusHint, metaIsStale } from "../lib/inbox.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import {
  contactKindLabel, contactMeta, contactTitle, applyMessageEvent, applyReadEvent, buildSendBody, createSseParser, formatBadge, inboxLink, isSendKey,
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
  assert.equal(inboxLink("-100 1"), "/inbox?chat_id=-100%201");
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

test("danh bạ: tiêu đề, nhãn loại chat và dòng phụ", () => {
  const priv = { chat_id: "1", chat_type: "private", customer_id: 7, customer_name: "TOMMY", telegram_username: "tommy", group_title: null, customer_count: 1 };
  assert.equal(contactTitle(priv), "TOMMY"); assert.equal(contactKindLabel(priv), "Chat riêng"); assert.equal(contactMeta(priv), "#7 · @tommy");
  const grp = { chat_id: "-2", chat_type: "group", customer_id: 7, customer_name: "TOMMY", telegram_username: null, group_title: "Nhóm TOMMY ads", customer_count: 1 };
  assert.equal(contactTitle(grp), "Nhóm TOMMY ads"); assert.equal(contactKindLabel(grp), "Nhóm"); assert.equal(contactMeta(grp), "#7 · TOMMY");
  const multi = { chat_id: "-3", chat_type: "group", customer_id: null, customer_name: null, telegram_username: null, group_title: "Nhóm chung", customer_count: 3 };
  assert.equal(contactMeta(multi), "3 khách");
  assert.equal(contactTitle({ chat_id: "9", chat_type: "private", customer_name: null, telegram_username: "u" }), "u");
});

// ---- D-107: cột phải ngữ cảnh khách ----
import * as ctxLib from "../lib/inbox.mjs";

test("sortAccounts/filterAccounts: LIVE lên đầu, DIE cuối, lọc Chỉ LIVE", () => {
  const list = [{ status: "DIE", name: "d" }, { status: "WARNING", name: "w" }, { status: "LIVE", name: "b" }, { status: "LIVE", name: "a" }];
  assert.deepEqual(ctxLib.sortAccounts(list).map((a) => a.name), ["a", "b", "w", "d"]);
  assert.deepEqual(ctxLib.filterAccounts(list, true).map((a) => a.name), ["a", "b"]);
  assert.equal(ctxLib.filterAccounts(list, false).length, 4);
  assert.equal(list[0].name, "d", "không đổi mảng gốc");
  assert.deepEqual(ctxLib.accountCounts(list), { live: 2, die: 1 });
  assert.equal(ctxLib.accountDot("LIVE"), "🟢"); assert.equal(ctxLib.accountDot("DIE"), "🔴");
});

test("formatAmount giữ riêng từng tiền tệ, thiếu dữ liệu -> — (không bịa 0)", () => {
  assert.equal(ctxLib.formatAmount("1500000", "VND"), "1.500.000 ₫");
  assert.equal(ctxLib.formatAmount("20", "USD"), "$20.00");
  assert.equal(ctxLib.formatAmount(null, "VND"), "—");
  assert.equal(ctxLib.formatAmount("abc", "VND"), "—");
  assert.equal(ctxLib.formatAmount("0", "VND"), "0 ₫");
  assert.match(ctxLib.formatAmount("5", "ZZZZZZ"), /5\.00 ZZZZZZ/);
  assert.equal(ctxLib.spendCapText({ total_spend: "400.00", spend_cap: "1000.00", currency: "USD" }), "$400.00 / $1,000.00");
  assert.equal(ctxLib.spendCapText({ total_spend: "400.00", spend_cap: null, currency: "USD" }), "$400.00");
});

test("bill: nhãn trạng thái và đếm Chờ duyệt", () => {
  assert.equal(ctxLib.billStatusLabel("PENDING"), "Chờ duyệt");
  assert.equal(ctxLib.billStatusLabel("APPROVED"), "Đã duyệt");
  assert.equal(ctxLib.billStatusLabel("REJECTED"), "Từ chối");
  assert.equal(ctxLib.pendingBillCount([{ status: "PENDING" }, { status: "APPROVED" }, { status: "PENDING" }]), 2);
});

test("botBadges và channelChips: chat riêng trước nhóm, đánh dấu kênh đang mở, link chuyển kênh", () => {
  const b = ctxLib.botBadges({ allow_bot_inbox: false, bot_started: null });
  assert.deepEqual(b.map((x) => x.text), ["Chuyển tiếp TG: Tắt", "Chưa có chat riêng"]);
  assert.equal(ctxLib.botBadges({ allow_bot_inbox: true, bot_started: true })[1].text, "Đã /start bot");
  const chips = ctxLib.channelChips([{ chat_id: "-100", type: "group", label: "Nhóm X" }, { chat_id: "5", type: "private", label: "#5 · @a" }], "-100");
  assert.deepEqual(chips.map((c) => [c.chat_id, c.active, c.text]), [["5", false, "Chat riêng: #5 · @a"], ["-100", true, "Nhóm: Nhóm X"]]);
  assert.equal(ctxLib.inboxLink("-100"), "/inbox?chat_id=-100");
});

test("copyText: clipboard, fallback execCommand, thất bại -> false", async () => {
  let copied = "";
  assert.equal(await ctxLib.copyText("act_1", { navigator: { clipboard: { writeText: async (t) => { copied = t; } } } }), true);
  assert.equal(copied, "act_1");
  const ta = { setAttribute() {}, style: {}, select() {} };
  const doc = { createElement: () => ta, body: { appendChild() {}, removeChild() {} }, execCommand: () => true };
  assert.equal(await ctxLib.copyText("act_2", { navigator: { clipboard: { writeText: async () => { throw new Error("denied"); } } }, document: doc }), true);
  assert.equal(ta.value, "act_2");
  assert.equal(await ctxLib.copyText("x", {}), false);
});

test("safeExternalUrl chỉ nhận http(s)", () => {
  assert.equal(ctxLib.safeExternalUrl("https://docs.google.com/spreadsheets/d/1"), "https://docs.google.com/spreadsheets/d/1");
  assert.equal(ctxLib.safeExternalUrl("javascript:alert(1)"), null);
  assert.equal(ctxLib.safeExternalUrl(""), null);
});

test("D-119: số liệu Sheet khách xem không bịa 0 và Meta cũ bị làm mờ", () => {
  assert.equal(sheetAmounts(null), "—");
  assert.equal(sheetAmounts({}), "—");
  assert.match(sheetAmounts({ VND: "1234567" }), /1\.234\.567/);
  assert.equal(sheetStatusHint("NO_SHEET"), "Khách chưa có link Sheet khách xem");
  assert.equal(sheetStatusHint("OK"), null);
  assert.equal(metaIsStale({ meta_mode: "mock" }), true);
  assert.equal(metaIsStale({ meta_mode: "LIVE" }), false);
  assert.equal(metaIsStale(undefined), true);
});
