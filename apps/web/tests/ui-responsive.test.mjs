import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (p) => readFileSync(new URL(`../${p}`, import.meta.url), "utf8");

test("viewport-fit=cover bật cho iOS safe-area", () => {
  assert.match(read("app/layout.tsx"), /viewportFit:\s*"cover"/);
});

test("responsive.css: safe-area, bottom nav, breakpoint iPad/iPhone", () => {
  const css = read("app/responsive.css");
  for (const side of ["top", "bottom", "left", "right"]) assert.match(css, new RegExp(`env\\(safe-area-inset-${side}`));
  assert.match(css, /\.bottom-nav/);
  assert.match(css, /max-width:\s*767px/);
  assert.match(css, /min-width:\s*768px\)\s*and\s*\(max-width:\s*1279px/);
  assert.match(css, /-webkit-overflow-scrolling:\s*touch/);
  assert.match(css, /position:\s*sticky/);
  assert.match(css, /dialog\.admin-modal\[open\]/);
  assert.match(css, /pointer:\s*coarse/);
});

test("globals.css: input >=16px dưới 768px để iOS không tự zoom", () => {
  const css = read("app/globals.css");
  assert.match(css, /responsive\.css/);
  assert.match(css, /max-width:\s*767px[\s\S]*font-size:\s*16px\s*!important/);
});

test("bottom-nav: 4 mục + Thêm, lọc theo quyền", () => {
  const src = read("components/bottom-nav.tsx");
  for (const h of ["/dashboard", "/inbox", "/customers", "/materials"]) assert.ok(src.includes(h), h);
  assert.match(src, /Thêm/);
  assert.match(src, /canAccessPath/);
  assert.match(src, /aria-current/);
});

test("shell dùng BottomNav và icon rail cho iPad", () => {
  const src = read("app/shell.tsx");
  assert.match(src, /<BottomNav/);
  assert.match(src, /min-width:\s*768px\)\s*and\s*\(max-width:\s*1279px\)/);
});

test("admin.css: drawer chỉ áp dụng dưới 768px", () => {
  const css = read("app/admin.css");
  const i = css.indexOf("@media (max-width:1023px){");
  const j = css.indexOf("@media (max-width:767px){", i);
  assert.ok(i >= 0 && j > i);
  assert.doesNotMatch(css.slice(i, j), /\.mobile-menu|sidebar-backdrop/);
  assert.match(css, /@media \(max-width:\s*767px\)[\s\S]*\.mobile-menu/);
});
