import test from "node:test";
import assert from "node:assert/strict";
import { filterSelectOptions, selectAllVisible } from "../lib/compact-selection.ts";

const options = [{ id: 1, name: "Lê Trần Khánh Tùng" }, { id: 2, name: "Đặng Thị Mai", description: "@mai" }];
test("compact picker searches Vietnamese names without accents, IDs and descriptions", () => {
  assert.deepEqual(filterSelectOptions(options, "  LE tran  "), [options[0]]);
  assert.deepEqual(filterSelectOptions(options, "DANG"), [options[1]]);
  assert.deepEqual(filterSelectOptions(options, "2"), [options[1]]);
  assert.deepEqual(filterSelectOptions(options, "@mai"), [options[1]]);
  assert.deepEqual(filterSelectOptions(options, "không có"), []);
});
test("select all in filtered picker preserves other selections and avoids duplicates", () => {
  assert.deepEqual(selectAllVisible([99, 1], options), [99, 1, 2]);
  assert.deepEqual(selectAllVisible([99, 1], []), [99, 1]);
});
