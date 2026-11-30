import test from "node:test";
import assert from "node:assert/strict";
import { ApiError, fetchJson, postJson, putJson } from "../lib/api.ts";

test("validation feedback is Vietnamese and never echoes submitted secrets", async () => {
  const original=globalThis.fetch;
  globalThis.fetch=async()=>new Response(JSON.stringify({detail:[{msg:"Invalid input",input:"do-not-show-fixture"}]}),{status:422});
  try { await assert.rejects(postJson("/fixture",{}), error=>error.message.includes("Thông tin nhập chưa hợp lệ")&&!error.message.includes("do-not-show-fixture")); }
  finally { globalThis.fetch=original; }
});
test("network feedback is actionable and abort remains distinguishable", async () => {
  const original=globalThis.fetch;
  try {
    globalThis.fetch=async()=>{throw new TypeError("Failed to fetch")};
    await assert.rejects(fetchJson("/fixture"),/Không thể kết nối máy chủ/);
    globalThis.fetch=async()=>{throw new DOMException("aborted","AbortError")};
    await assert.rejects(fetchJson("/fixture"),error=>error.name==="AbortError");
  } finally { globalThis.fetch=original; }
});

test("customer forms can request FastAPI detail and HTTP status without echoing raw input", async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json({ detail: "Account assignment denied" }, { status: 403 });
    await assert.rejects(putJson("/customers/1/ad-accounts", {}, { detailedErrors: true }),
      error => error instanceof ApiError && error.status === 403 && error.message === "Account assignment denied");
    await assert.rejects(fetchJson("/vias/ads-check"),
      error => error instanceof ApiError && error.status === 403 && error.message.includes("không có quyền"));

    globalThis.fetch = async () => Response.json({ detail: [
      { loc: ["body", "name"], msg: "Field required", input: "do-not-show-fixture" },
    ] }, { status: 422 });
    await assert.rejects(postJson("/customers", {}, { detailedErrors: true }),
      error => error instanceof ApiError && error.status === 422 && error.message === "name: Field required");
  } finally { globalThis.fetch = original; }
});
