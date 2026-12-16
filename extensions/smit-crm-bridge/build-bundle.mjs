// Chép mã chạy của extension vào apps/api/app/static/smit-crm-bridge/ để image Docker của API (context chỉ là apps/api)
// vẫn tải được gói. Chạy lại mỗi khi sửa extension: node build-bundle.mjs  (pytest có test báo lệch nếu quên).
import { cpSync, mkdirSync, readdirSync, rmSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const dest = join(here, "..", "..", "apps", "api", "app", "static", "smit-crm-bridge");
const skip = new Set(["tests", "node_modules", "__pycache__", ".DS_Store", "build-bundle.mjs"]);

rmSync(dest, { recursive: true, force: true });
mkdirSync(dest, { recursive: true });
for (const name of readdirSync(here)) {
  if (skip.has(name) || name.endsWith(".test.mjs") || !statSync(join(here, name)).isFile()) continue;
  cpSync(join(here, name), join(dest, name));
}
console.log("Đã chép bundle ->", dest);
