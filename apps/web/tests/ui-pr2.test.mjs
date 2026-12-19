import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (rel) => readFileSync(new URL(`../${rel}`, import.meta.url), "utf8");
const SCOPE = [
  "app/dashboard/page.tsx", "app/customers/page.tsx", "app/customers-total.tsx", "app/balances/page.tsx",
  "app/sheets/page.tsx", "app/sheets/customer-setup.tsx", "app/sheets/link-review.tsx", "app/sheets/saved-sources.tsx",
  "components/DashboardKpiCard.tsx", "components/DashboardCustomerFinance.tsx",
];

test("PR2: 3 cụm trang không còn gradient, modal tự dựng, chữ <12px, màu hex cứng trong class", () => {
  for (const f of SCOPE) {
    const src = read(f);
    assert.ok(!/bg-gradient|gradient\(/.test(src), `${f}: còn gradient`);
    assert.ok(!/fixed inset-0/.test(src), `${f}: còn modal tự dựng`);
    assert.ok(!/text-\[(9|10|11)px\]/.test(src), `${f}: còn chữ <12px`);
    assert.ok(!/\b(?:bg|text|border|divide|ring)-\[#[0-9a-fA-F]{3,8}\]/.test(src), `${f}: còn hex cứng`);
  }
});

test("PR2: tiêu đề trang dùng PageHeader chuẩn, không h1 tự dựng", () => {
  for (const f of ["app/dashboard/page.tsx", "app/customers/page.tsx", "app/sheets/page.tsx"]) {
    const src = read(f);
    assert.ok(/<PageHeader\b/.test(src), `${f}: thiếu PageHeader`);
    assert.ok(!/<h1\b/.test(src) && !/<PageHeading\b/.test(src), `${f}: còn h1/PageHeading cũ`);
  }
});

test("PR2: KPI dashboard dùng KpiCard chuẩn (vạch trái), không viền amber/rose cả thẻ", () => {
  const src = read("components/DashboardKpiCard.tsx");
  assert.match(src, /from "\.\/ui\/index"/);
  assert.ok(!/border-(rose|amber)/.test(src));
});

test("PR2: chip lọc rounded-full giữ pill, chỉ nút CTA nền đặc bị ép 6px", () => {
  const css = read("app/legacy-remap.css");
  const rule = css.match(/\.app-content button\[class\*="rounded-full"\]:is\(([^)]*)\)\s*\{\s*border-radius:6px;\s*\}/);
  assert.ok(rule, "thiếu luật ép 6px có điều kiện");
  assert.match(rule[1], /bg-indigo-6/);
  assert.ok(!/\.app-content button\[class\*="rounded-full"\]\s*\{/.test(css), "luật ép 6px vô điều kiện còn sót");
});

test("PR2: cỡ chữ dữ liệu dùng chung ≥ 12px (D-123)", () => {
  const css = read("app/admin.css");
  for (const sel of [".table-muted", ".mono {", ".pagination {", ".btn.sm", ".status {", ".count-badge"]) {
    const line = css.split("\n").find((l) => l.trim().startsWith(sel));
    assert.ok(line, sel);
    for (const m of line.matchAll(/font-size:\s*(\d+)px/g)) assert.ok(Number(m[1]) >= 12, `${sel}: ${m[1]}px`);
  }
});
