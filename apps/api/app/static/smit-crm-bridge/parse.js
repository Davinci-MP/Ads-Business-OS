/* Hàm thuần đọc bảng SMIT Ads Check V6 (chạy cả trong content script lẫn node --test). Không đụng DOM ở đây. */
(function (root) {
  "use strict";

  const fold = (text) =>
    String(text == null ? "" : text)
      .replace(/đ/g, "d").replace(/Đ/g, "D")
      .normalize("NFD").replace(/[̀-ͯ]/g, "")
      .toLowerCase().replace(/\s+/g, " ").trim();

  // Khóa cột SMIT (theo adaccount_table_config) -> trường gửi CRM. Bí danh tiêu đề đã bỏ dấu.
  const COLUMN_FIELDS = {
    account: { field: "account", keys: ["account"], titles: ["tai khoan", "ten tai khoan", "account"] },
    owner: { field: "owner", keys: ["owner"], titles: ["id goc", "owner"] },
    account_status: { field: "status_text", keys: ["account_status"], titles: ["trang thai", "status"] },
    balance: { field: "balance", keys: ["balance"], titles: ["so du", "balance"] },
    thresh: { field: "threshold", keys: ["thresh", "threshold"], titles: ["nguong", "threshold"] },
    limit: { field: "daily_limit", keys: ["limit"], titles: ["limit", "han muc"] },
    tong_tieu: { field: "spend", keys: ["tong_tieu"], titles: ["tong tieu", "tong chi tieu"] },
    currency_text: { field: "currency", keys: ["currency_text", "currency"], titles: ["tien te", "currency"] },
    spend_cap: { field: "spend_cap", keys: ["spend_cap"], titles: ["gioi han chi tieu", "spend cap"] },
    tao_tu_bm: { field: "bm_info", keys: ["tao_tu_bm"], titles: ["duoc tao tu bm", "tao tu bm"] },
    disable_reason_text: { field: "disable_reason", keys: ["disable_reason_text", "disable_reason"], titles: ["ly do bi khoa", "ly do"] },
  };

  /** Tiêu đề/khóa cột -> tên trường CRM (hoặc null nếu cột không dùng). Ưu tiên khóa data-*, rồi tiêu đề bỏ dấu. */
  function fieldForColumn(title, key) {
    const k = fold(key).replace(/[\s-]+/g, "_");
    const t = fold(title);
    for (const def of Object.values(COLUMN_FIELDS)) {
      if (k && def.keys.includes(k)) return def.field;
    }
    for (const def of Object.values(COLUMN_FIELDS)) {
      if (t && def.titles.includes(t)) return def.field;
    }
    return null;
  }

  /** Đọc localStorage.adaccount_table_config thành danh sách khóa cột có thứ tự (chỉ để gợi ý, rất khoan dung). */
  function orderedKeysFromConfig(raw) {
    let data = raw;
    if (typeof raw === "string") { try { data = JSON.parse(raw); } catch (e) { return []; } }
    const known = new Set(Object.values(COLUMN_FIELDS).flatMap((d) => d.keys));
    const out = [];
    const take = (value) => {
      if (typeof value === "string" && known.has(value)) out.push(value);
      else if (value && typeof value === "object") {
        const k = value.key || value.field || value.name || value.id || value.dataIndex || value.prop;
        if (typeof k === "string" && known.has(k) && value.visible !== false && value.hidden !== true) out.push(k);
      }
    };
    if (Array.isArray(data)) data.forEach(take);
    else if (data && typeof data === "object") {
      for (const v of Object.values(data)) { if (Array.isArray(v)) { v.forEach(take); if (out.length) break; } }
      if (!out.length) Object.keys(data).forEach((k) => known.has(k) && data[k] && data[k].visible !== false && out.push(k));
    }
    return [...new Set(out)];
  }

  /** Map cột -> trường CRM theo tiêu đề thực tế; khóa data-* và cấu hình chỉ bổ sung khi tiêu đề không nhận ra. */
  function buildColumnMap(headers, configKeys) {
    const map = {};
    headers.forEach((h, i) => {
      const field = fieldForColumn(h.title, h.key);
      if (field && !(field in map)) map[field] = i;
    });
    // Cấu hình chỉ dùng khi số cột khớp tuyệt đối (người dùng chưa kéo thả/ẩn cột lệch với cấu hình).
    if (configKeys && configKeys.length === headers.length) {
      configKeys.forEach((k, i) => {
        const field = fieldForColumn("", k);
        if (field && !(field in map) && !Object.values(map).includes(i)) map[field] = i;
      });
    }
    return map;
  }

  const ACT = /act_(\d{5,25})/i;
  const DIGITS = /(?<!\d)(\d{9,25})(?!\d)/g;

  /** 'Tên TK\n123456789' | 'act_123' | '123456789' -> { id (không có act_), name }. */
  function splitAccountText(raw) {
    const text = String(raw == null ? "" : raw).trim();
    if (!text) return { id: null, name: null };
    let id = null, start = 0, end = 0;
    const m = ACT.exec(text);
    if (m) { id = m[1]; start = m.index; end = m.index + m[0].length; }
    else {
      let last = null, h;
      DIGITS.lastIndex = 0;
      while ((h = DIGITS.exec(text)) !== null) last = h;
      if (last) { id = last[1]; start = last.index; end = last.index + last[0].length; }
    }
    if (!id) return { id: null, name: text };
    const name = (text.slice(0, start) + " " + text.slice(end)).replace(/\s+/g, " ").replace(/^[\s\-–|·:,]+|[\s\-–|·:,]+$/g, "");
    return { id, name: name || null };
  }

  const EMPTY = new Set(["", "-", "—", "–", "n/a", "na", "null", "none"]);

  function roundHalfUp2(intPart, fracPart) {
    const frac = (fracPart + "00").slice(0, 2);
    const nextDigit = fracPart.length > 2 ? Number(fracPart[2]) : 0;
    let digits = (intPart + frac).replace(/^0+(?=\d)/, "");
    if (nextDigit >= 5) {  // cộng 1 đơn vị cuối bằng chuỗi (không dùng float)
      const arr = digits.split("").map(Number);
      let i = arr.length - 1;
      while (i >= 0) { if (arr[i] === 9) { arr[i] = 0; i--; } else { arr[i]++; break; } }
      if (i < 0) arr.unshift(1);
      digits = arr.join("");
    }
    digits = digits.padStart(3, "0");
    return digits.slice(0, -2) + "." + digits.slice(-2);
  }

  /**
   * '1.234.567 ₫', '$1,234.50', '1.234,56' -> chuỗi thập phân '1234567.00' (2 chữ số, ROUND_HALF_UP).
   * 'Không giới hạn' -> '0.00' khi unlimitedAsZero; rỗng/không hiểu -> null. Không dùng số thực.
   */
  function parseMoney(raw, unlimitedAsZero) {
    if (raw == null) return null;
    const text = String(raw).trim();
    if (EMPTY.has(text.toLowerCase())) return null;
    if (/khong\s*gioi\s*han|unlimited|no\s*limit|∞/i.test(fold(text))) return unlimitedAsZero ? "0.00" : null;
    const negative = /^\s*[-−(]/.test(text);
    let core = text.replace(/[^\d.,]/g, "").replace(/^[.,]+|[.,]+$/g, "");
    if (!/\d/.test(core)) return null;
    if (core.includes(".") && core.includes(",")) {
      const dec = core.lastIndexOf(".") > core.lastIndexOf(",") ? "." : ",";
      const thou = dec === "." ? "," : ".";
      core = core.split(thou).join("").replace(dec, ".");
    } else {
      const sep = core.includes(".") ? "." : core.includes(",") ? "," : null;
      if (sep) {
        const parts = core.split(sep);
        if (parts.length > 2 || (parts[parts.length - 1].length === 3 && parts[0].replace(/^0+/, "") !== "")) core = parts.join("");
        else core = parts.join(".");
      }
    }
    const [intPart, fracPart = ""] = core.split(".");
    const out = roundHalfUp2(intPart || "0", fracPart);
    const isZero = /^0\.00$/.test(out);
    return negative && !isZero ? "-" + out : out;
  }

  /** Dòng bảng (mảng text ô) + map cột -> đối tượng gửi CRM; bỏ dòng không có account_id. */
  function parseRow(cells, columnMap) {
    const get = (field) => (field in columnMap && columnMap[field] < cells.length ? String(cells[columnMap[field]]).trim() : "");
    let acct = splitAccountText(get("account"));
    if (!acct.id) acct = splitAccountText(get("owner"));
    if (!acct.id) return null;
    const row = {
      account_id: acct.id,
      name: acct.name || undefined,
      status_text: get("status_text") || undefined,
      balance: parseMoney(get("balance")) ?? undefined,
      spend: parseMoney(get("spend")) ?? undefined,
      spend_cap: parseMoney(get("spend_cap"), true) ?? undefined,
      threshold: parseMoney(get("threshold")) ?? undefined,
      daily_limit: parseMoney(get("daily_limit"), true) ?? undefined,
      currency: get("currency") || undefined,
      bm_info: get("bm_info") || undefined,
      disable_reason: get("disable_reason") || undefined,
    };
    Object.keys(row).forEach((k) => row[k] === undefined && delete row[k]);
    return row;
  }

  /** Gộp trùng theo account_id (dòng sau thắng). */
  function dedupe(rows) {
    const map = new Map();
    rows.forEach((r) => map.set(r.account_id, r));
    return [...map.values()];
  }

  /** JSON chuẩn hóa: khóa object sắp xếp, nên cùng dữ liệu luôn ra cùng chuỗi. */
  function canonical(value) {
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
    if (value && typeof value === "object") {
      return "{" + Object.keys(value).sort().map((k) => JSON.stringify(k) + ":" + canonical(value[k])).join(",") + "}";
    }
    return JSON.stringify(value === undefined ? null : value);
  }

  /** Hash ổn định (cyrb53, 53 bit, hex) của mảng TKQC: sắp theo account_id nên thứ tự dòng không ảnh hưởng. */
  function hashAccounts(accounts) {
    const sorted = [...accounts].sort((a, b) => (a.account_id < b.account_id ? -1 : a.account_id > b.account_id ? 1 : 0));
    const str = canonical(sorted);
    let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (let i = 0; i < str.length; i++) {
      const ch = str.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 2654435761);
      h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(16).padStart(14, "0");
  }

  const api = { canonical, hashAccounts, fold, fieldForColumn, orderedKeysFromConfig, buildColumnMap, splitAccountText, parseMoney, parseRow, dedupe, COLUMN_FIELDS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SmitParse = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
