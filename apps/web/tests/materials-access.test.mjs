import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

const dir = new URL("../app/materials/", import.meta.url);
const files = readdirSync(dir).filter((f) => f.endsWith(".tsx"));

test("D-117: không tab nghiệp vụ nào ẩn nút bằng isAdmin; chỉ page.tsx dùng `admin` cho Phân quyền và Nhật ký", () => {
  for (const f of files) {
    const src = readFileSync(new URL(f, dir), "utf8");
    if (f === "page.tsx") continue;
    assert.ok(!/\bisAdmin\b/.test(src), `${f} còn dùng isAdmin`);
  }
  const page = readFileSync(new URL("page.tsx", dir), "utf8");
  const gated = [...page.matchAll(/\badmin &&[^\n]*/g)].map((m) => m[0]);
  assert.equal(gated.length, 2, gated.join("\n"));
  assert.ok(gated.some((l) => l.includes("Phân quyền nhân viên")));
  assert.ok(gated.some((l) => l.includes("<AuditTab")));
});

test("Nút Import VIA / Import TKQC / Xoá / Hiện không nằm sau điều kiện quyền", () => {
  const vias = readFileSync(new URL("vias-tab.tsx", dir), "utf8");
  const sales = readFileSync(new URL("sales-tab.tsx", dir), "utf8");
  assert.ok(/<button[^\n]*?>\+ Import VIA<\/button>/.test(vias) && !/&& <button[^\n]*?>\+ Import VIA/.test(vias));
  assert.ok(!/&& <button[^\n]*?>Hiện</.test(vias));
  assert.ok(!/&& <button[^\n]*?>Xoá</.test(sales));
});
