import test from "node:test";
import assert from "node:assert/strict";
import { formatApiError, formatValidationDetail, usernameProblem } from "../lib/api-error.mjs";
import { assignableCustomers, DEFAULT_COMMISSION_PCT } from "../lib/assignment.mjs";
import { clearSession, getSessionToken, getSessionUser, saveSession } from "../lib/session.mjs";

test("422 detail becomes Vietnamese field messages without echoing input", () => {
  const detail = [
    { loc: ["body", "username"], type: "string_pattern_mismatch", msg: "String should match pattern", input: "bad name" },
    { loc: ["body", "password"], type: "string_too_short", ctx: { min_length: 8 }, input: "hunter2" },
  ];
  const text = formatApiError(422, { detail });
  assert.match(text, /Tên đăng nhập: chỉ gồm chữ không dấu/);
  assert.match(text, /Mật khẩu: cần ít nhất 8 ký tự/);
  assert.doesNotMatch(text, /object Object|hunter2|bad name|String should/);
  assert.equal(formatApiError(409, { detail: "Đã tồn tại" }), "Đã tồn tại");
  assert.equal(formatApiError(400, { detail: { error: "Lỗi ví" } }), "Lỗi ví");
  assert.equal(formatApiError(422, { detail: [{ msg: "x" }] }), "Thông tin nhập chưa hợp lệ.");
  assert.equal(formatValidationDetail("x"), null);
});

test("username rule matches the API pattern", () => {
  assert.equal(usernameProblem("nv.an_01-b"), "");
  for (const bad of ["nv an", "nvấn", "a@b", "ab"]) assert.notEqual(usernameProblem(bad), "", bad);
});

test("assigned customers are not offered again and commission defaults to zero", () => {
  const all = [{ id: 19, name: "ALEX" }, { id: 20, name: "BO" }, { id: 21, name: "CY" }];
  const rows = [{ customer_id: 19 }, { customer_id: 21 }];
  assert.deepEqual(assignableCustomers(all, rows).map((c) => c.id), [20]);
  assert.deepEqual(assignableCustomers(all, rows, 19).map((c) => c.id), [19]);
  assert.equal(DEFAULT_COMMISSION_PCT, "0");
});

test("session lives in a browser-session cookie and sessionStorage only", () => {
  const store = () => {
    const map = new Map();
    return { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)), removeItem: (k) => map.delete(k), size: () => map.size };
  };
  const writes = [];
  let jar = "";
  globalThis.window = {};
  globalThis.location = { protocol: "https:" };
  globalThis.localStorage = store();
  globalThis.sessionStorage = store();
  globalThis.document = {
    get cookie() { return jar; },
    set cookie(value) { writes.push(value); jar = value.includes("max-age=0") ? "" : value.split(";")[0]; },
  };
  try {
    localStorage.setItem("adsos_auth_token", "legacy");
    localStorage.setItem("adsos_auth_user", "{}");
    assert.equal(getSessionToken(), null);
    assert.equal(localStorage.size(), 0);

    saveSession("tok.sig", { id: 7 });
    assert.equal(getSessionToken(), "tok.sig");
    assert.deepEqual(getSessionUser(), { id: 7 });
    assert.equal(localStorage.size(), 0);
    assert.doesNotMatch(writes.at(-1), /max-age|expires/i);
    assert.match(writes.at(-1), /Secure/);

    sessionStorage.removeItem("adsos_auth_token"); // tab mới: lấy lại từ cookie phiên
    assert.equal(getSessionToken(), "tok.sig");
    assert.equal(getSessionUser(), null);

    jar = ""; // đã đăng xuất ở tab khác
    assert.equal(getSessionToken(), null);
    assert.equal(sessionStorage.size(), 0);

    saveSession("tok.sig", { id: 7 });
    clearSession();
    assert.equal(getSessionToken(), null);
    assert.match(writes.at(-1), /max-age=0/);
  } finally {
    for (const key of ["window", "location", "localStorage", "sessionStorage", "document"]) delete globalThis[key];
  }
});
