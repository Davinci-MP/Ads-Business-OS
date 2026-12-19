import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, existsSync } from "node:fs";

const read = (p) => readFileSync(new URL(`../${p}`, import.meta.url), "utf8");
const tgFiles = readdirSync(new URL("../app/telegram/", import.meta.url)).filter((f) => f.endsWith(".tsx")).map((f) => `app/telegram/${f}`);
const PR4 = ["app/inbox/inbox-client.tsx", "components/inbox-context.tsx", "components/push-controls.tsx", "app/analytics/page.tsx", ...tgFiles];

test("PR4: không gradient/hex/chữ <12px/style inline trong inbox, telegram, analytics", () => {
  for (const f of PR4) {
    const s = read(f);
    assert.ok(!/gradient/.test(s), `${f}: gradient`);
    assert.ok(!/text-\[(9|10|11)px\]/.test(s), `${f}: chữ nhỏ`);
    assert.ok(!/(?:bg|text|border|from|to|fill|stroke)-\[#[0-9a-fA-F]{3,6}\]/.test(s), `${f}: hex trong class`);
    assert.ok(!/"#[0-9a-fA-F]{6}"/.test(s), `${f}: hex literal`);
    assert.ok(!/fontSize: ?(9|10|11)\b/.test(s), `${f}: fontSize nhỏ`);
  }
});

test("PR4: modal telegram dùng Modal chuẩn; inbox chỉ còn panel ngữ cảnh responsive là fixed inset-0", () => {
  for (const f of tgFiles) assert.ok(!/fixed inset-0/.test(read(f)), `${f}: fixed inset-0`);
  assert.match(read("app/telegram/page.tsx"), /<Modal title="Thêm Quy tắc Tự động hóa mới"/);
  assert.match(read("app/telegram/group-directory-panel.tsx"), /<Modal title="Tạo khách mới từ Telegram"/);
  const inbox = read("app/inbox/inbox-client.tsx");
  assert.equal((inbox.match(/fixed inset-0/g) || []).length, 1);
  assert.match(inbox, /ctxOpen \? "fixed inset-0 z-40 flex" : "hidden xl:flex"/);
});

test("PR4: giữ nguyên tính năng Telegram & Inbox", () => {
  const tg = read("app/telegram/page.tsx") + read("app/telegram/group-directory-panel.tsx") + read("app/telegram/staff-send-panel.tsx");
  assert.match(tg, /Gửi ngay/);
  assert.match(tg, /Tạo khách mới/);
  const inbox = read("app/inbox/inbox-client.tsx");
  assert.match(inbox, /EventSource|useInbox/);
  assert.match(inbox, /\+ Nhắn mới/);
});

test("PR4: analytics dùng KpiCard/PageHeader và token màu, trục ≥12px", () => {
  const s = read("app/analytics/page.tsx");
  assert.match(s, /KpiCard/); assert.match(s, /PageHeader/);
  assert.ok(!/fontSize: ?(9|10|11)\b/.test(s));
  assert.match(s, /stroke="var\(--accent\)"/);
});

test("PR4: token --on-solid, topbar ≥12px, không gradient ở trang phụ", () => {
  assert.match(read("app/tokens.css"), /--on-solid:#FFFFFF/);
  assert.ok(!/fontSize: ?"?(8|9|10|11)(px)?"?/.test(read("app/shell.tsx")));
  assert.ok(!/font-size: ?(8|9|10|11)px/.test(read("app/admin.css")));
  for (const f of ["app/tasks/page.tsx", "app/inventory/page.tsx", "app/portal/[token]/page.tsx", "app/login/page.tsx", "app/vias/maxcare/page.tsx"]) assert.ok(!/gradient/.test(read(f)), f);
});

test("PR4: components/ui.tsx đã đổi tên api-hooks, không còn bóng components/ui/", () => {
  assert.ok(!existsSync(new URL("../components/ui.tsx", import.meta.url)));
  assert.match(read("components/api-hooks.tsx"), /export function useApi/);
  assert.match(read("app/campaigns/page.tsx"), /components\/api-hooks/);
});
