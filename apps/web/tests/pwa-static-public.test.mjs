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
const { middleware, config } = loadTs("../middleware.ts", { "./lib/rbac": {}, "./lib/push.mjs": await import("../lib/push.mjs") });
const { NextRequest } = require("next/server");
const req = (path, host = "crm.vextech.vn", cookie) =>
  new NextRequest(`https://${host}${path}`, { headers: { host, ...(cookie ? { cookie } : {}) } });

const PWA = ["/sw.js", "/manifest.webmanifest", "/manifest.json", "/favicon.ico", "/icon.png", "/apple-touch-icon.png",
  "/apple-touch-icon-precomposed.png", "/icons/icon-192.png", "/icons/maskable/512.png", "/vextech-icon-192.png"];

test("PWA tĩnh không bị redirect /login (không cookie) — sự cố sw.js 307 trên production", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("Không được gọi API xác thực cho file PWA"); };
  try {
    for (const path of PWA) {
      const res = await middleware(req(path));
      assert.equal(res.status, 200, `${path} phải đi thẳng (NextResponse.next)`);
      assert.equal(res.headers.get("location"), null, `${path} không được redirect`);
      assert.equal(res.headers.get("x-middleware-next"), "1", path);
    }
  } finally { globalThis.fetch = originalFetch; }
});

test("PWA tĩnh cũng công khai trên host app.vextech.vn (không bị đẩy sang /adscheck)", async () => {
  for (const path of ["/sw.js", "/manifest.webmanifest"]) {
    const res = await middleware(req(path, "app.vextech.vn"));
    assert.equal(res.headers.get("location"), null, path);
  }
});

test("trang thường vẫn bị redirect /login khi chưa đăng nhập (kể cả đường dẫn na ná file PWA)", async () => {
  for (const path of ["/inbox", "/dashboard", "/sw.js.map", "/x/sw.js", "/manifest.webmanifest.bak", "/icons"]) {
    const res = await middleware(req(path));
    assert.equal(res.status, 307, path);
    assert.match(res.headers.get("location"), /\/login\?next=/, path);
  }
});

test("matcher bỏ qua file PWA nhưng vẫn bảo vệ trang khác", () => {
  const re = new RegExp(`^${config.matcher[0]}$`);
  for (const open of PWA) assert.equal(re.test(open), false, `${open} phải bị loại khỏi middleware`);
  for (const guarded of ["/inbox", "/sw.js.map", "/x/sw.js", "/manifest.webmanifest.bak"]) assert.equal(re.test(guarded), true, guarded);
});

test("/sw.js giữ header no-cache và Service-Worker-Allowed: /", async () => {
  const mod = await import("../next.config.mjs");
  const rules = await mod.default.headers();
  const sw = rules.find((r) => r.source === "/sw.js");
  const h = Object.fromEntries(sw.headers.map((x) => [x.key.toLowerCase(), x.value]));
  assert.equal(h["cache-control"], "no-cache, no-store, must-revalidate");
  assert.equal(h["service-worker-allowed"], "/");
  assert.match(h["content-type"], /javascript/);
});
