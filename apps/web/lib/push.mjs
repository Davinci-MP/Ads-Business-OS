// Hàm thuần cho PWA/Web Push (D-106): redirect an toàn, chat_id, khóa VAPID, trạng thái thiết bị. Có test node --test.

/** Chỉ nhận đường dẫn nội bộ ("/..." không phải "//", không có "\\", không scheme); sai -> fallback. */
export function safeNextPath(next, fallback = "/dashboard") {
  if (typeof next !== "string") return fallback;
  const value = next.trim();
  if (!value.startsWith("/") || value.startsWith("//") || value.includes("\\") || /[\u0000-\u001f]/.test(value)) return fallback;
  try {
    const url = new URL(value, "http://internal.invalid");
    if (url.origin !== "http://internal.invalid") return fallback;
  } catch { return fallback; }
  return value;
}

/** /login?next=<đường dẫn hiện tại>; không lặp lại khi đang ở /login. */
export function loginUrlFor(pathname, search = "") {
  const target = `${pathname}${search || ""}`;
  if (pathname === "/login" || !safeNextPath(target, "")) return "/login";
  return `/login?next=${encodeURIComponent(target)}`;
}

/** chat_id từ query (?chat_id= ưu tiên, ?chat= cũ); chuỗi rỗng/quá dài -> null. */
export function parseChatParam(search) {
  const params = new URLSearchParams(search || "");
  const value = (params.get("chat_id") ?? params.get("chat") ?? "").trim();
  return value && value.length <= 64 ? value : null;
}

/** applicationServerKey: base64url -> Uint8Array. */
export function urlBase64ToUint8Array(base64) {
  const padded = String(base64).replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(String(base64).length / 4) * 4, "=");
  const raw = atob(padded);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

/**
 * Trạng thái nút thông báo: unsupported | ios-install | denied | server-off | off | on.
 * ios-install: iOS chưa ở chế độ standalone (Safari thường) -> hướng dẫn Thêm vào Màn hình chính.
 */
export function pushUiState({ hasPush, isIos, standalone, permission, serverEnabled, subscribed }) {
  if (isIos && !standalone) return "ios-install";
  if (!hasPush) return "unsupported";
  if (permission === "denied") return "denied";
  if (serverEnabled === false) return "server-off";
  return subscribed && permission === "granted" ? "on" : "off";
}

export const IOS_INSTALL_HINT = "Trên iPhone/iPad: bấm Chia sẻ (Share) → Thêm vào Màn hình chính (Add to Home Screen), rồi mở app từ màn hình chính để bật thông báo.";
export const DENIED_HINT = "Thông báo đang bị chặn. Hãy mở cài đặt trình duyệt/trang web (biểu tượng ổ khóa cạnh địa chỉ) và cho phép Thông báo, rồi tải lại trang.";
