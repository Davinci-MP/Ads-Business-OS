(() => {
  const REQ_TYPE = "ADSOS_BRIDGE_REQ";
  const RES_TYPE = "ADSOS_BRIDGE_RES";
  const pending = new Map();
  let seq = 0;

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.type !== RES_TYPE) return;
    const { id, response } = event.data;
    const resolver = pending.get(id);
    if (resolver) {
      pending.delete(id);
      resolver(response);
    }
  });

  function callBridge(action, payload) {
    return new Promise((resolve) => {
      const id = `adsos_${Date.now()}_${++seq}`;
      const timer = setTimeout(() => {
        if (pending.has(id)) {
          pending.delete(id);
          resolve({ ok: false, error: "Extension Bridge timeout" });
        }
      }, 45000);
      pending.set(id, (resp) => {
        clearTimeout(timer);
        resolve(resp);
      });
      window.postMessage({ type: REQ_TYPE, id, action, payload: payload || {} }, "*");
    });
  }

  window.AdsosExtensionBridge = {
    version: "2.3.2",
    getSession: (forceRefresh = false) => callBridge("getSession", { forceRefresh }),
    getSecurityTokens: (forceRefresh = true) => callBridge("getSecurityTokens", { forceRefresh }),
    scanAccounts: (manualToken = "") => callBridge("scanAccounts", { manualToken }),
    updateSpendCap: (actId, spendCap, currency = "USD", manualToken = "") =>
      callBridge("updateSpendCap", { actId, spendCap, currency, manualToken }),
  };

  window.dispatchEvent(new Event("adsos-bridge-ready"));
})();
