import test from "node:test";
import assert from "node:assert/strict";
import {
  applyCombinedFilters, countByStatus, matchesBmId, missingAccountIds, normalizeAccountId, parseAccountIdList,
} from "../lib/account-filters.ts";

const A = (act_id, account_status, extra = {}) => ({ id: Number(act_id), act_id, account_status, ...extra });
const accounts = [
  A("1001", 1, { owner_bm_id: "900" }),
  A("1002", 1, { owner_bm_id: "901", linked_bm_id: "900" }),
  A("1003", 3, { bm_id: "900" }),
  A("1004", 2, { owner_bm_id: "902" }),
  A("1005", 7),
  A("1006", 100, { linked_bm_id: "902" }),
];
const none = { bmId: "", idList: { ids: [], exclude: false }, statuses: [] };
const ids = (rows) => rows.map((r) => r.act_id);

test("parseAccountIdList: tách dòng/phẩy, bỏ act_, khoảng trắng, rỗng và trùng", () => {
  assert.deepEqual(parseAccountIdList("act_1001\n 1002 ,1001;\r\n\n act_1003 "), ["1001", "1002", "1003"]);
  assert.deepEqual(parseAccountIdList("   \n "), []);
  assert.equal(normalizeAccountId(" ACT_55 "), "55");
});

test("lọc BM khớp cả BM sở hữu, BM client và bm_id", () => {
  assert.deepEqual(ids(applyCombinedFilters(accounts, { ...none, bmId: "900" })), ["1001", "1002", "1003"]);
  assert.deepEqual(ids(applyCombinedFilters(accounts, { ...none, bmId: "902" })), ["1004", "1006"]);
  assert.equal(matchesBmId(accounts[0], ""), true);
  assert.deepEqual(applyCombinedFilters(accounts, { ...none, bmId: "999" }), []);
});

test("lọc gộp nhiều trạng thái + số đếm", () => {
  assert.deepEqual(ids(applyCombinedFilters(accounts, { ...none, statuses: ["LIVE", "UNSETTLED"] })), ["1001", "1002", "1003"]);
  assert.deepEqual(ids(applyCombinedFilters(accounts, { ...none, statuses: ["DIE", "IN_REVIEW"] })), ["1004", "1005", "1006"]);
  assert.deepEqual(countByStatus(accounts, none), { LIVE: 2, UNSETTLED: 1, IN_REVIEW: 1, DIE: 2 });
  // số đếm tính trên tập đã qua BM, không phụ thuộc trạng thái đang tick
  assert.deepEqual(countByStatus(accounts, { bmId: "900", idList: none.idList }), { LIVE: 2, UNSETTLED: 1, IN_REVIEW: 0, DIE: 0 });
});

test("List ID: giữ đúng ID, Loại trừ đảo kết quả, list rỗng thì không lọc", () => {
  const list = { ids: ["1001", "1004"], exclude: false };
  assert.deepEqual(ids(applyCombinedFilters(accounts, { ...none, idList: list })), ["1001", "1004"]);
  assert.deepEqual(ids(applyCombinedFilters(accounts, { ...none, idList: { ...list, exclude: true } })), ["1002", "1003", "1005", "1006"]);
  assert.equal(applyCombinedFilters(accounts, { ...none, idList: { ids: [], exclude: true } }).length, accounts.length);
  assert.deepEqual(missingAccountIds(accounts, ["1001", "9999"]), ["9999"]);
});

test("3 bộ lọc kết hợp AND (kể cả Loại trừ) và tập 'Tự động tích chọn' = đúng các dòng khớp", () => {
  const f = { bmId: "900", idList: { ids: ["1002"], exclude: true }, statuses: ["LIVE", "UNSETTLED"] };
  const matched = applyCombinedFilters(accounts, f);
  assert.deepEqual(ids(matched), ["1001", "1003"]);
  // Tự động tích chọn dùng key `account:${id}` của chính các dòng khớp
  assert.deepEqual(new Set(matched.map((a) => `account:${a.id}`)), new Set(["account:1001", "account:1003"]));
  assert.deepEqual(ids(applyCombinedFilters(accounts, { bmId: "900", idList: { ids: ["1002"], exclude: false }, statuses: ["DIE"] })), []);
});
