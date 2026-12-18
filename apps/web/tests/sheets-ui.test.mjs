import assert from "node:assert/strict";
import test from "node:test";
import { isNegativeAmount, matchesQuickFilter, sameName, statusBadge, totalsRow } from "../lib/sheets-ui.mjs";

test("nhãn trạng thái tiếng Việt giữ mã gốc cho tooltip", () => {
  assert.deepEqual(statusBadge("SOURCE_ROWS_CLASSIFIED"), { label: "Đã phân loại", tone: "good", code: "SOURCE_ROWS_CLASSIFIED" });
  assert.equal(statusBadge("NEEDS_REVIEW").label, "Cần kiểm tra");
  assert.equal(statusBadge("PARTIAL").tone, "warn");
  assert.equal(statusBadge("STRUCTURE_ERROR").tone, "bad");
  assert.deepEqual([statusBadge("WEIRD_ERROR").label, statusBadge("WEIRD_ERROR").tone], ["Lỗi", "bad"]);
  assert.equal(statusBadge(null).label, "Chưa rõ");
});

test("chip lọc nhanh", () => {
  const rows = [
    { tab: { issues: [{}] }, customerName: "A", closing: "100" },
    { tab: { completeness_status: "NEEDS_REVIEW" }, customerName: null, closing: "-5000" },
    { tab: {}, customerName: "C", closing: "0" },
  ];
  const pick = (f) => rows.filter((r) => matchesQuickFilter(r, f)).length;
  assert.deepEqual(["all", "review", "negative", "unlinked"].map(pick), [3, 2, 1, 1]);
  assert.equal(isNegativeAmount("-0"), false);
  assert.equal(isNegativeAmount(undefined), false);
});

test("khớp tên hồ sơ nội bộ", () => {
  assert.equal(sameName("TOMMY #4", " tommy  #4 "), true);
  assert.equal(sameName("TOMMY #4", "TOMMY"), false);
  assert.equal(sameName("", ""), false);
});

test("dòng TỔNG cộng chính xác bằng BigInt, bỏ qua ô trống", () => {
  const t = totalsRow([{ opening: "0.1", spend: "1000000", fee: "40000", closing: "-200" }, { opening: "0.2", spend: "250000.5", fee: null, closing: "500" }]);
  assert.deepEqual(t, { opening: "0.3", spend: "1250000.5", fee: "40000", closing: "300" });
});
