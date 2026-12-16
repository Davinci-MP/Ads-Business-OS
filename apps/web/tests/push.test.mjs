import test from "node:test";
import assert from "node:assert/strict";
import { loginUrlFor, parseChatParam, pushUiState, safeNextPath, urlBase64ToUint8Array } from "../lib/push.mjs";

test("safeNextPath chỉ nhận đường dẫn nội bộ", () => {
  assert.equal(safeNextPath("/inbox?chat_id=123"), "/inbox?chat_id=123");
  assert.equal(safeNextPath("/inbox?chat_id=-100%201"), "/inbox?chat_id=-100%201");
  for (const bad of ["//evil.com", "https://evil.com", "javascript:alert(1)", "/\\evil.com", "inbox", "", null, undefined, 5, "/a\nb", "\\\\evil", "///evil.com"]) {
    assert.equal(safeNextPath(bad), "/dashboard", String(bad));
  }
  assert.equal(safeNextPath("//x", "/inbox"), "/inbox");
});

test("loginUrlFor giữ đường dẫn + query và không lặp ở /login", () => {
  assert.equal(loginUrlFor("/inbox", "?chat_id=123"), "/login?next=%2Finbox%3Fchat_id%3D123");
  assert.equal(safeNextPath(decodeURIComponent("%2Finbox%3Fchat_id%3D123")), "/inbox?chat_id=123");
  assert.equal(loginUrlFor("/login", "?next=/x"), "/login");
  assert.equal(loginUrlFor("/dashboard"), "/login?next=%2Fdashboard");
});

test("parseChatParam đọc chat_id (ưu tiên) và chat cũ", () => {
  assert.equal(parseChatParam("?chat_id=-100123"), "-100123");
  assert.equal(parseChatParam("?chat=555"), "555");
  assert.equal(parseChatParam("?chat_id=1&chat=2"), "1");
  assert.equal(parseChatParam("?chat_id="), null);
  assert.equal(parseChatParam(""), null);
  assert.equal(parseChatParam("?chat_id=" + "9".repeat(65)), null);
});

test("urlBase64ToUint8Array giải mã base64url có/không padding", () => {
  assert.deepEqual([...urlBase64ToUint8Array("AQID")], [1, 2, 3]);
  assert.deepEqual([...urlBase64ToUint8Array("-_8")], [251, 255]);
  const key = "BLObqMVvG7F4Rbdosjn5fw_Z_fw8bKrqbExm0HJDVk0PyVuKlfNm5rghHQo8LoYVE6y1y4CuAwo1jdK8_vTnFXE";
  assert.equal(urlBase64ToUint8Array(key).length, 65);
  assert.equal(urlBase64ToUint8Array(key)[0], 4);
});

test("pushUiState: iOS Safari thường, bị chặn, bật/tắt", () => {
  const base = { hasPush: true, isIos: false, standalone: false, permission: "default", serverEnabled: true, subscribed: false };
  assert.equal(pushUiState({ ...base, isIos: true, hasPush: false }), "ios-install");
  assert.equal(pushUiState({ ...base, isIos: true, standalone: true, hasPush: false }), "unsupported");
  assert.equal(pushUiState({ ...base, isIos: true, standalone: true }), "off");
  assert.equal(pushUiState({ ...base, permission: "denied" }), "denied");
  assert.equal(pushUiState({ ...base, serverEnabled: false }), "server-off");
  assert.equal(pushUiState({ ...base, permission: "granted", subscribed: true }), "on");
  assert.equal(pushUiState({ ...base, permission: "granted", subscribed: false }), "off");
});
