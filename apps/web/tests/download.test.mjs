import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { filenameFromDisposition, SMIT_INSTALL_STEPS } from "../lib/download.mjs";

test("filenameFromDisposition: tên trong ngoặc kép, filename*, đường dẫn bị cắt, fallback", () => {
  assert.equal(filenameFromDisposition('attachment; filename="smit-crm-bridge-v1.1.0.zip"', "x.zip"), "smit-crm-bridge-v1.1.0.zip");
  assert.equal(filenameFromDisposition("attachment; filename=a.zip", "x.zip"), "a.zip");
  assert.equal(filenameFromDisposition("attachment; filename*=UTF-8''t%C3%AAn.zip", "x.zip"), "tên.zip");
  assert.equal(filenameFromDisposition('attachment; filename="../../etc/passwd"', "x.zip"), "passwd");
  assert.equal(filenameFromDisposition(null, "x.zip"), "x.zip");
  assert.equal(filenameFromDisposition("inline", "x.zip"), "x.zip");
});

test("hướng dẫn 3 bước và nút chỉ gọi endpoint download, không nhúng/ lộ token", () => {
  assert.equal(SMIT_INSTALL_STEPS.length, 3);
  assert.match(SMIT_INSTALL_STEPS.join(" "), /chrome:\/\/extensions/);
  const comp = readFileSync(new URL("../components/SmitBridgeDownload.tsx", import.meta.url), "utf8");
  assert.match(comp, /isAdminUser/);
  assert.equal(/getBridgeToken|\bbridge_token\b/i.test(comp), false);
  const api = readFileSync(new URL("../lib/api.ts", import.meta.url), "utf8");
  assert.match(api, /\/api\/v1\/adscheck\/smit-bridge-extension\/download/);
});
