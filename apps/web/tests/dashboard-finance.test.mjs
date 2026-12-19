import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import ts from "typescript";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import * as money from "../lib/admin-utils.mjs";

const require = createRequire(import.meta.url);
function load(path, imports = {}) {
  const { outputText } = ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  });
  const module = { exports: {} };
  new Function("require", "module", "exports", outputText)((name) => imports[name] || require(name), module, module.exports);
  return module.exports;
}
const card = load("../components/DashboardKpiCard.tsx", { "./ui/index": load("../components/ui/Card.tsx") });
const { CustomerFinanceTiles } = load("../components/DashboardCustomerFinance.tsx", {
  "./DashboardKpiCard": card, "../lib/admin-utils.mjs": money,
  "../lib/api": { fetchJson() { throw new Error("Must not fetch in render test"); } },
});
const row = (customer_id, amount) => ({ customer_id, customer_name: "Khách hàng tên rất dài ".repeat(8), amount, currency: "VND" });
const data = {
  budget_month: "2026-11", budget_by_currency: { VND: "9007199254740993", USD: "12.34" },
  sheet_spend_by_currency: { VND: "12345" }, top_debt: { VND: [row(1, "-100")] },
  top_surplus: {}, top_discrepancy: { VND: [row(2, "300"), row(3, "-200"), row(4, "100")] },
  coverage: { customers: 5, budget: 4, spend: 3, reconciliation: 3 },
};
const render = (props = {}) => renderToStaticMarkup(createElement(CustomerFinanceTiles, { data, loading: false, month: "2026-11", ...props }));

test("finance tiles share five-column grid (KpiCard chuẩn) and show exact amounts, signed deltas and IDs", () => {
  const html = render();
  assert.equal((html.match(/class="kpi[ "]/g) || []).length, 5);
  for (const cls of ["sm:grid-cols-2", "lg:grid-cols-5", "h-full", "truncate", "text-right", "tabular-nums"]) assert.ok(html.includes(cls), cls);
  for (const text of ["9.007.199.254.740.993 đ", "+300 đ", "-200 đ", "#2", "Tháng 2026-11", "3/5 khách có dữ liệu", "Chưa đủ"]) assert.ok(html.includes(text), text);
  assert.ok(html.indexOf("#2") < html.indexOf("#3"));
  assert.ok(html.includes('<option value="USD">USD</option>') || html.includes('<option>USD</option>'));
  assert.ok(!html.includes("12,34 USD")); // explicit currency selector, no cross-currency sum
});

test("unknown values, empty rankings, loading and errors stay distinct", () => {
  const unknown = render({ data: undefined });
  assert.ok(unknown.includes("Chưa có dữ liệu"));
  assert.ok(!unknown.includes("0 đ"));
  assert.ok(render({ data: undefined, loading: true }).includes("Đang tải…"));
  const empty = render({ data: { ...data, budget_by_currency: { VND: "0" }, sheet_spend_by_currency: { VND: "0" },
    top_debt: {}, top_discrepancy: {}, coverage: { customers: 1, budget: 1, spend: 1, reconciliation: 1 } } });
  assert.ok(empty.includes("0 đ") && empty.includes("Chưa có khách nợ ngân sách.") && empty.includes("Chưa có chênh lệch đối soát."));
  const stale = render({ error: "Không tải được Sheet." });
  assert.ok(stale.includes('role="alert"') && stale.includes("chưa xác minh lại"));
  assert.ok(stale.includes("9.007.199.254.740.993 đ"));
});

test("dashboard mounts finance tiles immediately before Action Queue and aligns upper KPI wrappers", () => {
  const source = readFileSync(new URL("../app/dashboard/page.tsx", import.meta.url), "utf8");
  assert.match(source, /<DashboardCustomerFinance[^>]+\/>\s*\{\/\* Tầng 3:/);
  assert.match(source, /mb-5 grid grid-cols-1 items-stretch.*lg:grid-cols-5/);
  assert.equal((source.match(/h-full min-w-0 cursor-pointer/g) || []).length, 3);
});
