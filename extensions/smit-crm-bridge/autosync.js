/* Bộ điều khiển đồng bộ ngầm (thuần logic, test được bằng node): debounce -> bỏ qua 0 dòng -> chống trùng bằng hash. */
(function (root) {
  "use strict";

  const DEBOUNCE_MS = 3000;

  /**
   * deps: { readAccounts(), hash(accounts), send(accounts, source) -> Promise<{ok,...}>, isEnabled() -> Promise<bool>,
   *         getLastHash() -> Promise<string|null>, setLastHash(h) -> Promise, setTimer?, clearTimer? }
   */
  function createAutoSync(deps) {
    const setT = deps.setTimer || ((fn, ms) => setTimeout(fn, ms));
    const clearT = deps.clearTimer || ((id) => clearTimeout(id));
    let timer = null;
    let running = null;
    let rerun = false;

    async function run(force) {
      const accounts = deps.readAccounts();
      if (!accounts.length) return { skipped: "empty" };           // F5 đang tải / bảng trống: không gửi payload rỗng
      const hash = deps.hash(accounts);
      if (!force && hash === (await deps.getLastHash())) return { skipped: "same-hash" };
      const result = await deps.send(accounts, force ? "force" : "auto");
      if (result && result.ok) await deps.setLastHash(hash);        // lỗi thì KHÔNG nhớ hash để lần sau thử lại
      return { sent: true, hash, result };
    }

    // Single-flight: nếu đang gửi mà DOM đổi tiếp thì chạy lại 1 lần sau khi xong.
    async function guarded(force) {
      if (running) { rerun = true; return running; }
      running = run(force).finally(() => { running = null; });
      const out = await running;
      if (rerun) { rerun = false; await guarded(false); }
      return out;
    }

    return {
      /** DOM thay đổi: chỉ bắt đầu parse sau khi yên tĩnh DEBOUNCE_MS. */
      notify() {
        if (timer !== null) clearT(timer);
        timer = setT(async () => {
          timer = null;
          if (!(await deps.isEnabled())) return;
          await guarded(false);
        }, DEBOUNCE_MS);
      },
      /** Ép đồng bộ ngay, bỏ qua hash và công tắc tự động (do người dùng bấm). */
      async force() {
        if (timer !== null) { clearT(timer); timer = null; }
        const out = await guarded(true);
        return out && out.skipped === "empty" ? { skipped: "empty" } : out;
      },
    };
  }

  const api = { DEBOUNCE_MS, createAutoSync };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SmitAutoSync = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
