(() => {
  const REQ_TYPE = "ADSOS_BRIDGE_REQ";
  const RES_TYPE = "ADSOS_BRIDGE_RES";

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.type !== REQ_TYPE) return;
    const { id, action, payload } = event.data;
    if (!id || !action) return;

    let msg = null;
    if (action === "getSession") {
      msg = { type: "adsos_bridge_get_session", forceRefresh: Boolean(payload && payload.forceRefresh) };
    } else if (action === "getSecurityTokens") {
      msg = { type: "adsos_bridge_get_security_tokens", forceRefresh: payload ? payload.forceRefresh !== false : true };
    } else if (action === "scanAccounts") {
      msg = { type: "adsos_bridge_scan_extension", manualToken: payload && payload.manualToken ? payload.manualToken : "" };
    } else if (action === "updateSpendCap") {
      msg = {
        type: "adsos_bridge_update_spend_cap",
        actId: payload && payload.actId,
        spendCap: payload && payload.spendCap,
        currency: (payload && payload.currency) || "USD",
        manualToken: payload && payload.manualToken ? payload.manualToken : "",
      };
    } else {
      window.postMessage({ type: RES_TYPE, id, response: { ok: false, error: "Unsupported bridge action" } }, "*");
      return;
    }

    chrome.runtime.sendMessage(msg, (resp) => {
      if (chrome.runtime.lastError) {
        window.postMessage(
          { type: RES_TYPE, id, response: { ok: false, error: chrome.runtime.lastError.message } },
          "*"
        );
        return;
      }
      window.postMessage({ type: RES_TYPE, id, response: resp || { ok: false, error: "Empty response" } }, "*");
    });
  });
})();
