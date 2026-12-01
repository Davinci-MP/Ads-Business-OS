(() => {
  const DEFAULT_API_URL = "https://api.vextech.vn";
  const STORAGE_KEY = "adsosBridgeAdsConfig";

  let scanMode = "extension"; // "extension" | "server"
  let currentSession = null;
  let scannedAccounts = [];
  let spendCapTarget = null;

  const $ = (id) => document.getElementById(id);
  const apiUrlInput = $("apiUrlInput");
  const bridgeTokenInput = $("bridgeTokenInput");
  const manualTokenInput = $("manualTokenInput");
  const saveConfigBtn = $("saveConfigBtn");
  const refreshSessionBtn = $("refreshSessionBtn");
  const modeExtensionBtn = $("modeExtensionBtn");
  const modeServerBtn = $("modeServerBtn");
  const scanBtn = $("scanBtn");
  const syncCrmBtn = $("syncCrmBtn");
  const searchInput = $("searchInput");
  const statusFilter = $("statusFilter");
  const summaryText = $("summaryText");
  const noticeBox = $("noticeBox");
  const accountsBody = $("accountsBody");

  const spendCapModal = $("spendCapModal");
  const spendCapInfo = $("spendCapInfo");
  const spendCapInput = $("spendCapInput");
  const spendCapCancelBtn = $("spendCapCancelBtn");
  const spendCapSaveBtn = $("spendCapSaveBtn");

  function showNotice(message, ok = true) {
    noticeBox.textContent = message;
    noticeBox.className = `notice show ${ok ? "ok" : "err"}`;
  }

  function clearNotice() {
    noticeBox.className = "notice";
    noticeBox.textContent = "";
  }

  function normalizeApiBase(raw) {
    return String(raw || DEFAULT_API_URL).trim().replace(/\/+$/, "") || DEFAULT_API_URL;
  }

  function fmtNum(val) {
    if (val === null || val === undefined || val === "") return "—";
    const num = Number(val);
    if (!Number.isFinite(num)) return "—";
    return num.toLocaleString("vi-VN", { maximumFractionDigits: 2 });
  }

  function fmtDsl(val) {
    if (val === null || val === undefined) return "—";
    const num = Number(val);
    if (!Number.isFinite(num)) return "—";
    if (num < 0) return "Không giới hạn";
    return fmtNum(num);
  }

  function statusInfo(acc) {
    const code = Number(acc.account_status ?? 1);
    if (code === 1) return { label: "LIVE", cls: "ok" };
    if (code === 3) return { label: "NỢ / UNSETTLED", cls: "warn" };
    return { label: "DIE / KHÓA", cls: "err" };
  }

  function sendBg(message) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage(message, (resp) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
          return;
        }
        resolve(resp || {});
      });
    });
  }

  async function loadConfig() {
    const data = await chrome.storage.local.get([STORAGE_KEY]);
    const cfg = data[STORAGE_KEY] || {};
    apiUrlInput.value = cfg.apiUrl || DEFAULT_API_URL;
    bridgeTokenInput.value = cfg.bridgeToken || "";
    manualTokenInput.value = cfg.manualToken || "";
    if (cfg.scanMode === "server") {
      setMode("server");
    } else {
      setMode("extension");
    }
  }

  async function saveConfig() {
    const cfg = {
      apiUrl: normalizeApiBase(apiUrlInput.value),
      bridgeToken: bridgeTokenInput.value.trim(),
      manualToken: manualTokenInput.value.trim(),
      scanMode,
    };
    await chrome.storage.local.set({ [STORAGE_KEY]: cfg });
    apiUrlInput.value = cfg.apiUrl;
    showNotice("Đã lưu cài đặt API URL & VIA Bridge Token.", true);
  }

  function setMode(nextMode) {
    scanMode = nextMode === "server" ? "server" : "extension";
    modeExtensionBtn.classList.toggle("active", scanMode === "extension");
    modeServerBtn.classList.toggle("active", scanMode === "server");
  }

  function renderSession(sess) {
    currentSession = sess || null;
    const uid = sess && sess.uid ? sess.uid : "";
    const name = sess && sess.profile_name ? sess.profile_name : "Chưa nhận diện";
    const hasCookie = Boolean(sess && sess.has_cookie);
    const hasToken = Boolean(sess && (sess.access_token || sess.eaag_token || sess.eaab_token));

    $("viaUidBadge").textContent = uid ? `UID: ${uid}` : "UID: —";
    $("viaNameBadge").textContent = `VIA: ${name}`;
    $("viaCookieBadge").textContent = hasCookie ? "Cookie: Có" : "Cookie: Chưa có";
    $("viaCookieBadge").className = `badge ${hasCookie ? "ok" : "warn"}`;
    $("viaTokenBadge").textContent = hasToken ? "Token: Sẵn sàng" : "Token: Chưa có";
    $("viaTokenBadge").className = `badge ${hasToken ? "ok" : "warn"}`;
  }

  async function refreshSession(forceRefresh = false) {
    refreshSessionBtn.disabled = true;
    try {
      const sess = await sendBg({ type: "adsos_bridge_get_session", forceRefresh });
      renderSession(sess);
      if (forceRefresh) {
        showNotice(sess.ok ? `Đã làm mới phiên Facebook UID ${sess.uid}.` : "Chưa phát hiện phiên Facebook đang đăng nhập.", sess.ok);
      }
    } catch (err) {
      showNotice(err.message || "Không đọc được phiên Facebook.", false);
    } finally {
      refreshSessionBtn.disabled = false;
    }
  }

  function renderAccounts() {
    const q = searchInput.value.trim().toLowerCase();
    const stFilter = statusFilter.value;
    const filtered = scannedAccounts.filter((acc) => {
      const st = statusInfo(acc);
      if (stFilter === "LIVE" && st.label !== "LIVE") return false;
      if (stFilter === "DIE" && st.label === "LIVE") return false;
      if (q) {
        const hay = `${acc.act_id || ""} ${acc.name || ""} ${acc.owner_bm_name || ""} ${acc.linked_bm_name || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const liveCount = filtered.filter((a) => Number(a.account_status ?? 1) === 1).length;
    summaryText.textContent = `${filtered.length} TKQC (${liveCount} Live)`;
    syncCrmBtn.disabled = scannedAccounts.length === 0;

    if (!filtered.length) {
      accountsBody.innerHTML = `<tr><td colspan="21" style="text-align:center; padding:24px; color:#64748b;">Không có tài khoản quảng cáo phù hợp.</td></tr>`;
      return;
    }

    accountsBody.innerHTML = "";
    for (const acc of filtered) {
      const tr = document.createElement("tr");
      const st = statusInfo(acc);
      const bm1 = acc.owner_bm_name ? `${acc.owner_bm_name} (${acc.owner_bm_id || ""})` : (acc.owner_bm_id || "—");
      const bm2 = acc.linked_bm_name ? `${acc.linked_bm_name} (${acc.linked_bm_id || ""})` : (acc.linked_bm_id || "—");
      const created = acc.created_time_meta ? String(acc.created_time_meta).slice(0, 10) : "—";
      const tz = acc.timezone_name || "—";
      const capText = Number(acc.spend_cap || 0) > 0 ? fmtNum(acc.spend_cap) : "Không đặt";

      tr.innerHTML = `
        <td><span class="badge ${st.cls}">${st.label}</span></td>
        <td class="mono">${acc.act_id || ""}</td>
        <td><strong>${escapeHtml(acc.name || "")}</strong></td>
        <td>${escapeHtml(acc.account_type || "PERSONAL")}</td>
        <td>${escapeHtml(bm1)}</td>
        <td>${escapeHtml(bm2)}</td>
        <td class="num">${fmtNum(acc.balance)}</td>
        <td class="num">${fmtNum(acc.amount_spent ?? acc.total_spend)}</td>
        <td class="num">${fmtNum(acc.spend_today)}</td>
        <td class="num">${fmtDsl(acc.ad_trust_dsl)}</td>
        <td class="num">${fmtNum(acc.threshold_amount)}</td>
        <td class="num">${fmtNum(acc.threshold_remaining)}</td>
        <td class="num">
          <span>${capText}</span>
          <button type="button" class="btn sm cap-btn" style="margin-left:6px;">+ Đặt giới hạn</button>
        </td>
        <td class="num">${fmtNum(acc.spend_cap_remaining)}</td>
        <td>${escapeHtml(acc.currency || "USD")}</td>
        <td>${escapeHtml(acc.funding_source_summary || "Chưa gắn thẻ")}</td>
        <td class="num">${acc.admin_count ?? "—"}</td>
        <td>${escapeHtml(created)}</td>
        <td>${escapeHtml(acc.business_country_code || "—")}</td>
        <td>${escapeHtml(tz)}</td>
        <td>${acc.disable_reason_code ? `Mã ${acc.disable_reason_code}` : "—"}</td>
      `;

      const capBtn = tr.querySelector(".cap-btn");
      capBtn.addEventListener("click", () => openSpendCapModal(acc));
      accountsBody.appendChild(tr);
    }
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function runScan() {
    clearNotice();
    scanBtn.disabled = true;
    scanBtn.textContent = "Đang quét...";
    try {
      const manualTok = manualTokenInput.value.trim();
      if (scanMode === "extension") {
        const res = await sendBg({ type: "adsos_bridge_scan_extension", manualToken: manualTok });
        if (!res.ok) throw new Error(res.error || "Quét bằng Extension thất bại.");
        if (res.session) renderSession(res.session);
        scannedAccounts = Array.isArray(res.items) ? res.items : [];
        renderAccounts();
        showNotice(`Đã quét ${scannedAccounts.length} TKQC bằng Extension (Cookie + Token trình duyệt).`, true);
      } else {
        const apiBase = normalizeApiBase(apiUrlInput.value);
        const bridgeToken = bridgeTokenInput.value.trim();
        if (!bridgeToken) {
          throw new Error("Vui lòng nhập VIA Bridge Token để dùng chế độ Token / API Server.");
        }
        const resp = await fetch(`${apiBase}/api/v1/adscheck/bridge-fallback-scan`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Bridge-Token": bridgeToken,
          },
          body: JSON.stringify({
            access_token: manualTok || null,
            via_uid: currentSession && currentSession.uid ? currentSession.uid : null,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || `Server trả lỗi HTTP ${resp.status}`);
        scannedAccounts = Array.isArray(data.items) ? data.items : [];
        renderAccounts();
        showNotice(`Đã quét ${scannedAccounts.length} TKQC qua Server (${data.source || "api"}).`, true);
      }
    } catch (err) {
      showNotice(err.message || "Lỗi khi quét TKQC.", false);
    } finally {
      scanBtn.disabled = false;
      scanBtn.textContent = "Quét TKQC";
    }
  }

  async function syncToCrm() {
    clearNotice();
    const apiBase = normalizeApiBase(apiUrlInput.value);
    const bridgeToken = bridgeTokenInput.value.trim();
    if (!bridgeToken) {
      showNotice("Vui lòng nhập VIA Bridge Token trước khi đồng bộ lên CRM.", false);
      return;
    }
    const sess = currentSession || (await sendBg({ type: "adsos_bridge_get_session", forceRefresh: false }));
    if (!sess || !sess.uid) {
      showNotice("Chưa nhận diện được UID Facebook đang mở trên Chrome.", false);
      return;
    }
    syncCrmBtn.disabled = true;
    syncCrmBtn.textContent = "Đang đồng bộ...";
    try {
      const payload = {
        fb_uid: sess.uid,
        profile_name: sess.profile_name || `VIA ${sess.uid}`,
        cookie: sess.cookie || "",
        eaab_token: sess.eaab_token || null,
        eaag_token: sess.eaag_token || null,
        access_token: sess.access_token || manualTokenInput.value.trim() || null,
        fb_dtsg: sess.fb_dtsg || null,
        ad_accounts: scannedAccounts,
      };
      const resp = await fetch(`${apiBase}/api/v1/vias/bridge-sync`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Bridge-Token": bridgeToken,
        },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok || data.ok === false) {
        throw new Error(data.detail || data.message || `Đồng bộ thất bại (HTTP ${resp.status})`);
      }
      showNotice(`Đã đồng bộ VIA ${sess.uid} và ${scannedAccounts.length} TKQC lên CRM thành công.`, true);
    } catch (err) {
      showNotice(err.message || "Lỗi đồng bộ lên CRM.", false);
    } finally {
      syncCrmBtn.disabled = scannedAccounts.length === 0;
      syncCrmBtn.textContent = "Đồng bộ lên CRM";
    }
  }

  function openSpendCapModal(acc) {
    spendCapTarget = acc;
    spendCapInfo.textContent = `TKQC: ${acc.act_id} (${acc.name || ""}) · Tiền tệ: ${acc.currency || "USD"}`;
    spendCapInput.value = Number(acc.spend_cap || 0) > 0 ? String(acc.spend_cap) : "";
    spendCapModal.classList.add("open");
  }

  function closeSpendCapModal() {
    spendCapModal.classList.remove("open");
    spendCapTarget = null;
  }

  async function saveSpendCap() {
    if (!spendCapTarget) return;
    const raw = spendCapInput.value.trim();
    const val = raw === "" || Number(raw) <= 0 ? 0 : Number(raw);
    spendCapSaveBtn.disabled = true;
    spendCapSaveBtn.textContent = "Đang lưu...";
    try {
      const manualTok = manualTokenInput.value.trim();
      const apiBase = normalizeApiBase(apiUrlInput.value);
      const bridgeToken = bridgeTokenInput.value.trim();

      if (scanMode === "extension") {
        const res = await sendBg({
          type: "adsos_bridge_update_spend_cap",
          actId: spendCapTarget.act_id,
          spendCap: val,
          currency: spendCapTarget.currency || "USD",
          manualToken: manualTok,
        });
        if (!res.ok) throw new Error(res.error || "Không cập nhật được Spend Cap trên Meta.");
        spendCapTarget.spend_cap = val;
        spendCapTarget.spend_cap_remaining = val > 0 ? Math.max(0, Number((val - Number(spendCapTarget.amount_spent || 0)).toFixed(2))) : null;
        if (bridgeToken) {
          await fetch(`${apiBase}/api/v1/adscheck/bridge-spend-cap`, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Bridge-Token": bridgeToken },
            body: JSON.stringify({ act_id: spendCapTarget.act_id, spend_cap: val, update_on_meta: false }),
          }).catch(() => {});
        }
      } else {
        if (!bridgeToken) throw new Error("Cần VIA Bridge Token để cập nhật qua Server.");
        const resp = await fetch(`${apiBase}/api/v1/adscheck/bridge-spend-cap`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Bridge-Token": bridgeToken },
          body: JSON.stringify({ act_id: spendCapTarget.act_id, spend_cap: val, update_on_meta: true }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "Không cập nhật được Spend Cap qua Server.");
        spendCapTarget.spend_cap = val;
      }
      renderAccounts();
      showNotice(`Đã cập nhật giới hạn chi tiêu cho ${spendCapTarget.act_id}.`, true);
      closeSpendCapModal();
    } catch (err) {
      showNotice(err.message || "Lỗi cập nhật giới hạn chi tiêu.", false);
    } finally {
      spendCapSaveBtn.disabled = false;
      spendCapSaveBtn.textContent = "Lưu giới hạn";
    }
  }

  saveConfigBtn.addEventListener("click", () => void saveConfig());
  refreshSessionBtn.addEventListener("click", () => void refreshSession(true));
  modeExtensionBtn.addEventListener("click", () => setMode("extension"));
  modeServerBtn.addEventListener("click", () => setMode("server"));
  scanBtn.addEventListener("click", () => void runScan());
  syncCrmBtn.addEventListener("click", () => void syncToCrm());
  searchInput.addEventListener("input", renderAccounts);
  statusFilter.addEventListener("change", renderAccounts);
  spendCapCancelBtn.addEventListener("click", closeSpendCapModal);
  spendCapSaveBtn.addEventListener("click", () => void saveSpendCap());

  void loadConfig().then(() => refreshSession(false));
})();
