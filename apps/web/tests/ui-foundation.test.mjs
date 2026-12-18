import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { KNOWN_STATUS_CODES, TONES, statusInfo } from "../lib/status-labels.mjs";

const read = (rel) => readFileSync(new URL(`../${rel}`, import.meta.url), "utf8");
const CSS = ["app/globals.css", "app/tokens.css", "app/components.css", "app/admin.css", "app/legacy-remap.css"];

test("CSS chung (D-123): không gradient, không tím/indigo/violet/fuchsia, không bộ màu Spotify/vibrant", () => {
  for (const f of CSS) {
    const css = read(f).replace(/\/\*[\s\S]*?\*\//g, "");
    // @theme trong globals.css CỐ Ý ánh xạ violet/purple/indigo/fuchsia → thang xanh; bỏ khối đó khi quét tên màu
    const scan = f === "app/globals.css" ? css.replace(/@theme\s*\{[\s\S]*?\n\}/, "") : css;
    assert.ok(!/gradient\(/.test(scan), `${f} còn gradient`);
    // legacy-remap.css buộc phải nhắc tên class Tailwind (text-violet-*…) để ánh xạ về token; chỉ cấm ở các file còn lại
    if (f !== "app/legacy-remap.css") assert.ok(!/\b(violet|purple|fuchsia)\b/i.test(scan), `${f} còn tên màu tím`);
    assert.ok(!/--(spotify|vb|ux)-/.test(scan), `${f} còn token cũ`);
  }
});

test("Thứ tự layer: base < legacy < components < utilities < remap; layout chỉ nạp globals.css", () => {
  const g = read("app/globals.css");
  assert.match(g, /@layer theme, base, legacy, components, utilities, remap;/);
  assert.ok(g.indexOf("@layer theme") < g.indexOf('@import "tailwindcss"'));
  assert.match(g, /@import "\.\/admin\.css" layer\(legacy\)/);
  assert.match(g, /@import "\.\/components\.css" layer\(components\)/);
  assert.match(g, /@import "\.\/legacy-remap\.css" layer\(remap\)/);
  const layout = read("app/layout.tsx");
  assert.ok(/import "\.\/globals\.css"/.test(layout) && !/admin\.css|vibrant\.css/.test(layout));
});

test("admin.css (legacy) không còn luật nhắm thẳng thẻ trần hay selector [class*=] (đã chuyển sang base/remap)", () => {
  const css = read("app/admin.css").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.ok(!/\[class[*^$]?=/.test(css));
  for (const m of css.matchAll(/(^|\})\s*([^{}@]+)\{/g)) {
    const sel = m[2].trim();
    assert.ok(!/^(table|th|td|h[1-4]|p|input|select|textarea)(\s*,\s*(table|th|td|h[1-4]|p|input|select|textarea))*$/.test(sel), `luật thẻ trần còn sót: ${sel}`);
  }
});

test("tokens.css có đủ token DESIGN.md và màu nhấn #0B6BCB; dark mode dùng cùng tên token", () => {
  const t = read("app/tokens.css");
  for (const name of ["--bg", "--surface", "--surface-2", "--border", "--text", "--text-2", "--text-muted", "--accent", "--accent-hover", "--accent-soft", "--accent-bright", "--success", "--warning", "--danger", "--info", "--neutral", "--ring", "--r-control", "--r-card", "--r-modal", "--shadow-pop", "--shadow-modal"]) {
    assert.ok(new RegExp(`${name}:`).test(t), `thiếu ${name}`);
  }
  assert.match(t, /--accent:#0B6BCB/);
  assert.match(t, /--accent-bright:#0185ED/);
  assert.match(t, /:root\[data-theme="dark"\]/);
});

test("statusInfo: nhãn Việt, sắc thái ngữ nghĩa, mã gốc giữ lại; mã lạ không bị nuốt", () => {
  assert.deepEqual(statusInfo("source_rows_classified"), { label: "Đã phân loại", tone: "success", code: "source_rows_classified" });
  assert.equal(statusInfo("NEEDS_REVIEW").tone, "warning");
  assert.equal(statusInfo("DIE").label, "Chết");
  assert.equal(statusInfo("PAUSED").tone, "neutral");
  assert.deepEqual(statusInfo("SOMETHING_ERROR"), { label: "Lỗi", tone: "danger", code: "SOMETHING_ERROR" });
  assert.deepEqual(statusInfo("WEIRD"), { label: "WEIRD", tone: "warning", code: "WEIRD" });
  assert.equal(statusInfo(null).label, "Chưa rõ");
  for (const code of KNOWN_STATUS_CODES) assert.ok(TONES.includes(statusInfo(code).tone), code);
});

test("component gốc tồn tại và được export", () => {
  const files = readdirSync(new URL("../components/ui/", import.meta.url));
  for (const f of ["Button.tsx", "Badge.tsx", "Card.tsx", "DataTable.tsx", "Field.tsx", "Modal.tsx", "PageHeader.tsx", "index.ts"]) assert.ok(files.includes(f), f);
  const idx = read("components/ui/index.ts");
  for (const n of ["Button", "Badge", "StatusBadge", "Card", "KpiCard", "DataTable", "Field", "Modal", "PageHeader"]) assert.ok(idx.includes(n), n);
});
