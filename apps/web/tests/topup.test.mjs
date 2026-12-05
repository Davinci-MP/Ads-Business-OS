import { strict as assert } from "node:assert";
import { test } from "node:test";
import { filterTopup } from "../lib/topup.mjs";

const row = (id, remaining_budget, is_negative, extra = {}) => ({
  customer_id: id, customer_name: `K${id}`, remaining_budget, is_negative, sheet_error: null, meta_error: null, ...extra,
});
const rows = [
  row(1, "960000.00", false),
  row(2, "-290000.00", true),
  row(3, null, null, { sheet_error: "Không đọc được Sheet của khách." }),
  row(4, "-5000000.00", true, { meta_error: "Thiếu dữ liệu" }),
  row(5, "750000.00", null, { meta_error: "Thiếu dữ liệu" }),
];
const ids = (filter) => filterTopup(rows, filter).map((r) => r.customer_id);

test("default list keeps only confirmed deficits, worst first", () => {
  assert.deepEqual(ids("negative"), [4, 2]);
});

test("all customers stay selectable with unknown balances last", () => {
  assert.deepEqual(ids("all"), [4, 2, 5, 1, 3]);
});

test("problem tab gathers Sheet and Meta errors", () => {
  assert.deepEqual(ids("problem"), [4, 5, 3]);
});
