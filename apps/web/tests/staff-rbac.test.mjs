import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import ts from "typescript";

const require = createRequire(import.meta.url);
function loadTs(path, imports = {}) {
  const source = readFileSync(new URL(path, import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
  const module = { exports: {} };
  new Function("require", "module", "exports", outputText)((name) => imports[name] || require(name), module, module.exports);
  return module.exports;
}
const rbac = loadTs("../lib/rbac.ts", { "./session.mjs": await import("../lib/session.mjs") });
const { middleware } = loadTs("../middleware.ts", { "./lib/rbac": rbac, "./lib/push.mjs": await import("../lib/push.mjs") });
const { NextRequest } = require("next/server");
const staff = { id: 2, role: "STAFF_OPS", permissions: ["can_share_bm", "can_view_finance"] };
function request(path, cookies = "adsos_session=signed-fixture") {
  return new NextRequest(`http://localhost:3000${path}`, { headers: { cookie: cookies, host: "localhost:3000" } });
}

test("staff page policy denies unknown/global routes and honors BM permission", () => {
  assert.equal(rbac.canAccessPath(staff, "/dashboard"), true);
  assert.equal(rbac.canAccessPath(staff, "/bms"), true);
  for (const path of ["/staff", "/settings/staff", "/vias", "/customers/finance", "/operations", "/dashboard-admin", "/new-admin-page"]) {
    assert.equal(rbac.canAccessPath(staff, path), false, path);
  }
  assert.equal(rbac.canAccessPath({ ...staff, permissions: [] }, "/bms"), false);
  assert.equal(rbac.canAccessPath(null, "/dashboard"), false);
  assert.equal(rbac.canAccessPath({ id: 1, role: "ADMIN" }, "/staff"), true);
});

test("unsigned admin cookies cannot bypass server session validation", async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("Must not fetch without a session"); };
  try {
    const response = await middleware(request("/staff", "adsos_role=admin; adsos_perms=can_share_bm"));
    assert.equal(response.status, 307);
    assert.match(response.headers.get("location"), /\/login(\?next=%2Fstaff)?$/);
  } finally { globalThis.fetch = original; }
});

test("middleware uses current server permissions and returns actual 403", async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    assert.match(url, /\/api\/v1\/auth\/me$/);
    assert.equal(options.headers.Authorization, "Bearer signed-fixture");
    assert.equal(options.cache, "no-store");
    return Response.json(staff);
  };
  try {
    assert.equal((await middleware(request("/dashboard"))).status, 200);
    assert.equal((await middleware(request("/bms"))).status, 200);
    assert.equal((await middleware(request("/staff", "adsos_session=signed-fixture; adsos_role=admin"))).status, 403);
    assert.equal((await middleware(request("/settings/staff"))).status, 403);
  } finally { globalThis.fetch = original; }
});

test("telegram page follows can_send_telegram and redirects others to dashboard", async () => {
  const sender = { ...staff, permissions: ["can_send_telegram"] };
  assert.equal(rbac.canAccessPath(sender, "/telegram"), true);
  assert.equal(rbac.canAccessPath(sender, "/telegram/anything"), false);
  assert.equal(rbac.canAccessPath(sender, "/config"), false);
  assert.equal(rbac.canAccessPath(staff, "/telegram"), false);
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json(sender);
    assert.equal((await middleware(request("/telegram"))).status, 200);
    globalThis.fetch = async () => Response.json(staff);
    const denied = await middleware(request("/telegram"));
    assert.equal(denied.status, 307);
    assert.match(denied.headers.get("location"), /\/dashboard$/);
  } finally { globalThis.fetch = original; }
});

test("revoked sessions clear cookie and server errors fail closed", async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response("", { status: 401 });
    const response = await middleware(request("/dashboard"));
    assert.equal(response.status, 307);
    assert.match(response.headers.get("set-cookie"), /adsos_session=;/);
    globalThis.fetch = async () => new Response("", { status: 500 });
    assert.equal((await middleware(request("/staff"))).status, 503);
    globalThis.fetch = async () => { throw new Error("Offline"); };
    assert.equal((await middleware(request("/staff"))).status, 503);
    assert.equal((await middleware(request("/login", ""))).status, 200);
  } finally { globalThis.fetch = original; }
});

test("kho nguyên liệu (D-113) chỉ mở cho Staff có quyền riêng; Admin luôn vào được", () => {
  const seller = { ...staff, permissions: ["can_manage_materials"] };
  assert.equal(rbac.canAccessPath(seller, "/materials"), true);
  assert.equal(rbac.canAccessPath(staff, "/materials"), false);
  assert.equal(rbac.canAccessPath(seller, "/materials/anything"), false);
  assert.equal(rbac.canAccessPath({ id: 1, role: "OWNER" }, "/materials"), true);
  assert.ok(rbac.STAFF_PERMISSION_OPTIONS.some((o) => o.key === "can_manage_materials"));
});
