import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

const read = (rel) => readFileSync(new URL(`../${rel}`, import.meta.url), "utf8");
const MAT = readdirSync(new URL("../app/materials/", import.meta.url)).filter((f) => f.endsWith(".tsx")).map((f) => `app/materials/${f}`);
const SCOPE = [
  ...MAT, "app/adscheck/page.tsx", "app/adscheck/AdsCheckActions.tsx", "app/adscheck/OfficialAccountAction.tsx", "app/adscheck/SharedAccountAction.tsx",
  "components/ViaSheetWritebackModal.tsx", "components/AutoSetCampModal.tsx", "components/ControlHubNodesBar.tsx",
  ...readdirSync(new URL("../components/workspace/", import.meta.url)).filter((f) => /\.(tsx|ts)$/.test(f)).map((f) => `components/workspace/${f}`),
];

test("PR3: /materials, /adscheck, workspace và 3 modal: không gradient, modal tự dựng, chữ <12px, hex cứng, tím", () => {
  for (const f of SCOPE) {
    const src = read(f);
    assert.ok(!/bg-gradient|gradient\(|\bgradient:/.test(src), `${f}: còn gradient`);
    assert.ok(!/fixed inset-0/.test(src), `${f}: còn modal tự dựng`);
    assert.ok(!/text-\[(9|10|11)px\]/.test(src), `${f}: còn chữ <12px`);
    assert.ok(!/\b(?:bg|text|border|divide|ring|accent|from|to|via)-\[#[0-9a-fA-F]{3,8}\]/.test(src), `${f}: còn hex cứng`);
    assert.ok(!/(?:violet|purple|fuchsia)/.test(src), `${f}: còn màu tím`);
    assert.ok(!/style=\{\{/.test(src), `${f}: còn style={{}}`);
  }
});

test("PR3: workspace.css trong @layer components, không gradient/pill/tím, chữ ≥12px, biến --ws-* đọc token", () => {
  const css = read("components/workspace/workspace.css").replace(/\/\*[\s\S]*?\*\//g, "");
  assert.ok(css.trimStart().startsWith("@layer components {"));
  assert.ok(!/gradient\(/.test(css) && !/999px/.test(css.replace(/\.ws-live,\.ws-die[^}]*}|\.ws-greeting-status,\.ws-app-badge[^}]*}/g, "")), "còn gradient/pill nút");
  assert.ok(!/font-size:\s*(9|10|11)px/.test(css));
  assert.match(css, /--ws-accent:\s*var\(--accent\)/);
  assert.match(css, /--ws-panel:\s*var\(--surface\)/);
  assert.ok(!/#0754c3|#7c3aed|#9333ea|#db2777/i.test(css.split('data-workspace-theme="dark"')[0]));
});

test("PR3: dropdown trạng thái dùng class tone (xanh = LIVE/Đã TT, đỏ = DIE/Chưa TT), không inline style", () => {
  const shared = read("app/materials/shared.tsx");
  assert.ok(!/SELECT_STYLE|style=\{\{/.test(shared));
  assert.match(shared, /select-tone \$\{tone\}/);
  const css = read("app/components.css");
  assert.match(css, /\.select-tone\.ok\s*\{[^}]*var\(--success/);
  assert.match(css, /\.select-tone\.bad\s*\{[^}]*var\(--danger/);
});

test("PR3: /materials dùng PageHeader + tabs gạch chân; phân quyền Admin giữ nguyên (2 điểm)", () => {
  const page = read("app/materials/page.tsx");
  assert.match(page, /<PageHeader\b/);
  assert.match(page, /className="tab"/);
  assert.ok(!/<h1\b/.test(page));
  assert.equal([...page.matchAll(/\badmin &&[^\n]*/g)].length, 2);
});

test("PR3: cột tiền /materials dùng class num (căn phải + tabular-nums)", () => {
  assert.match(read("app/materials/shared.tsx"), /export const tdMoney = "num"/);
  assert.match(read("app/components.css"), /\.num, td\.num, th\.num \{[^}]*tabular-nums/);
});
