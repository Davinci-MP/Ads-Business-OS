import assert from "node:assert/strict";
import test from "node:test";
import { chartRows, currencyOptions, disableReasonLabel, pickSpendSource } from "../lib/analytics.mjs";

const sheets = { source: "Sheets đối soát", has_data: true, total_spend: "370000.50", total_fee: "10800.02", available_currencies: ["USD"], trend: [{ business_date: "2026-12-01", spend: "270000.50", fee: "10800.02" }], by_customer: [{ name: "A", spend: "1", fee: "0" }] };

test("Meta không live → dùng Sheets đối soát, giữ nhãn nguồn", () => {
  const r = pickSpendSource({ preferred: "sheets", sheets, meta: null });
  assert.equal(r.source, "Sheets đối soát");
  assert.equal(r.hasData, true);
  assert.equal(r.totalSpend, "370000.50");
  assert.equal(r.alsoSheets, false);
});

test("Meta live có số → ưu tiên Meta và nhãn riêng", () => {
  const meta = { source: "Meta API", total_spend: "5.00", total_fee: "0.20", trend: [{ business_date: "2026-12-01", spend: "5.00", fee: "0.20" }], by_customer: [] };
  const r = pickSpendSource({ preferred: "meta", sheets, meta });
  assert.equal(r.source, "Meta API");
  assert.equal(r.alsoSheets, true);
});

test("nguồn trống chỉ trống ở khối của nó", () => {
  assert.equal(pickSpendSource({ preferred: "sheets", sheets: { source: "Sheets đối soát", trend: [], by_customer: [] }, meta: null }).hasData, false);
  assert.equal(pickSpendSource(undefined).hasData, false);
});

test("helper phụ", () => {
  assert.deepEqual(chartRows(sheets.trend), [{ date: "2026-12-01", spend: 270000.5, fee: 10800.02 }]);
  assert.deepEqual(currencyOptions({ sheets }), ["VND", "USD"]);
  assert.equal(disableReasonLabel("policy"), "Vi phạm chính sách");
  assert.equal(disableReasonLabel("X_OTHER"), "X_OTHER");
});
