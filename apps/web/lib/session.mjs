// Phiên đăng nhập kết thúc khi đóng trình duyệt.
// Cookie `adsos_session` (không Max-Age/Expires) là nguồn chung cho mọi tab và cho middleware;
// sessionStorage là bản sao của tab hiện tại. Không có gì được ghi vào localStorage.
const TOKEN = "adsos_auth_token";
const USER = "adsos_auth_user";
const COOKIE = "adsos_session";

function purgeLegacy() {
  try {
    localStorage.removeItem(TOKEN);
    localStorage.removeItem(USER);
  } catch { /* trình duyệt chặn storage */ }
}

function cookieToken() {
  const found = document.cookie.split("; ").find((part) => part.startsWith(`${COOKIE}=`));
  return found ? decodeURIComponent(found.slice(COOKIE.length + 1)) : "";
}

function writeCookie(token) {
  const secure = location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${COOKIE}=${encodeURIComponent(token)}; path=/; SameSite=Lax${secure}${token ? "" : "; max-age=0"}`;
}

export function getSessionToken() {
  if (typeof window === "undefined") return null;
  purgeLegacy();
  const shared = cookieToken();
  if (!shared) {
    // Tab khác đã đăng xuất hoặc cookie bị xóa.
    sessionStorage.removeItem(TOKEN);
    sessionStorage.removeItem(USER);
    return null;
  }
  if (sessionStorage.getItem(TOKEN) !== shared) {
    sessionStorage.setItem(TOKEN, shared);
    sessionStorage.removeItem(USER);
  }
  return shared;
}

export function getSessionUser() {
  if (!getSessionToken()) return null;
  try {
    const raw = sessionStorage.getItem(USER);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function saveSession(token, user) {
  purgeLegacy();
  sessionStorage.setItem(TOKEN, token);
  sessionStorage.setItem(USER, JSON.stringify(user));
  writeCookie(token);
}

export function clearSession() {
  if (typeof window === "undefined") return;
  purgeLegacy();
  sessionStorage.removeItem(TOKEN);
  sessionStorage.removeItem(USER);
  writeCookie("");
}
