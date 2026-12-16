import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const require = createRequire(import.meta.url);
const webRoot = fileURLToPath(new URL("..", import.meta.url));
const read = (rel) => readFileSync(join(webRoot, rel), "utf8");

function loadTs(rel, imports = {}) {
  const { outputText } = ts.transpileModule(read(rel), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  new Function("require", "module", "exports", outputText)((name) => imports[name] || require(name), module, module.exports);
  return module.exports;
}

function pngSize(file) {
  const buf = readFileSync(file);
  assert.equal(buf.subarray(0, 8).toString("hex"), "89504e470d0a1a0a", `${file} không phải PNG`);
  return [buf.readUInt32BE(16), buf.readUInt32BE(20)];
}

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    if (["node_modules", ".next", ".next-build", "tests"].includes(name)) continue;
    const full = join(dir, name);
    statSync(full).isDirectory() ? walk(full, out) : /\.(tsx|ts|css)$/.test(name) && out.push(full);
  }
  return out;
}

test("bộ asset VEX TECH có đủ file với đúng kích thước", () => {
  for (const size of [16, 32, 48, 128, 192, 512]) {
    assert.deepEqual(pngSize(join(webRoot, `public/vextech-icon-${size}.png`)), [size, size]);
  }
  assert.deepEqual(pngSize(join(webRoot, "public/vextech-logo-512.png")), [512, 512]);
  assert.deepEqual(pngSize(join(webRoot, "app/icon.png")), [192, 192]);
  assert.equal(readFileSync(join(webRoot, "app/favicon.ico")).subarray(0, 4).toString("hex"), "00000100", "favicon.ico sai header ICO");
});

test("mọi đường dẫn /vextech-*.png trong mã nguồn đều trỏ tới file có trong public/", () => {
  const refs = new Set();
  for (const file of walk(join(webRoot, "app")).concat(walk(join(webRoot, "components")))) {
    for (const m of readFileSync(file, "utf8").matchAll(/["'`](\/vextech-[a-z0-9-]+\.png)["'`]/g)) refs.add([m[1], relative(webRoot, file)].join(" @ "));
  }
  assert.ok(refs.size >= 4, "phải dùng logo ở loading, sidebar, login và workspace");
  for (const entry of refs) {
    const [url] = entry.split(" @ ");
    assert.ok(existsSync(join(webRoot, "public", url)), `404: ${entry} không có trong public/`);
  }
});

test("middleware không chặn logo/favicon khi chưa đăng nhập nhưng vẫn bảo vệ trang khác", async () => {
  const { config } = loadTs("middleware.ts", { "./lib/rbac": {}, "./lib/push.mjs": await import("../lib/push.mjs") });
  const re = new RegExp(`^${config.matcher[0]}$`);
  for (const open of ["/favicon.ico", "/icon.png", "/vextech-icon-512.png", "/vextech-icon-128.png", "/vextech-logo-512.png", "/_next/static/a.js"]) {
    assert.equal(re.test(open), false, `${open} phải được bỏ qua middleware (công khai)`);
  }
  for (const guarded of ["/", "/dashboard", "/login", "/vias", "/vextech-secret.json", "/vextech-icon-512.png.bak", "/x/icon.png"]) {
    assert.equal(re.test(guarded), true, `${guarded} vẫn phải đi qua middleware`);
  }
});

test("màn chờ xác minh phiên hiển thị logo VEX TECH thay cho dòng chữ trơn", () => {
  const shell = read("app/shell.tsx");
  assert.equal(shell.includes("<p role=\"status\""), false, "không còn <p> chữ trơn");
  assert.equal((shell.match(/<SessionLoading \/>/g) || []).length, 1);
  assert.match(shell, /vextech-icon-512\.png/);
  assert.match(shell, /Đang kiểm tra phiên đăng nhập…/);
  const css = read("app/admin.css");
  assert.match(css, /\.session-loading\s*\{[^}]*position:fixed[^}]*inset:0/);
  assert.match(css, /animation:session-loading-in[^;]*\.15s/, "phải trễ ~150ms để không chớp khi kiểm tra nhanh");
  assert.match(css, /prefers-reduced-motion:reduce/);
});

test("không còn logo cũ 'a.' / ADSOS ở sidebar, breadcrumb và trang đăng nhập", () => {
  assert.equal(/a<span[^>]*>\.<\/span>/.test(read("app/sidebar.tsx")), false);
  assert.equal(/a<span[^>]*>\.<\/span>/.test(read("app/login/page.tsx")), false);
  assert.match(read("app/sidebar.tsx"), /brand-mark-logo[\s\S]*?\/vextech-icon-128\.png/);
  assert.match(read("app/login/page.tsx"), /\/vextech-icon-192\.png/);
  const shell = read("app/shell.tsx");
  assert.match(shell, /brand="VEX TECH"/);
  assert.equal(shell.includes("ADSOS"), false, "shell không còn nhãn ADSOS");
  assert.match(read("components/workspace/WorkspaceShell.tsx"), /\/vextech-icon-48\.png/);
});
