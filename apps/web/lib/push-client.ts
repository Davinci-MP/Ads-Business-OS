import { API_BASE, apiFetch } from "./api";
import { urlBase64ToUint8Array } from "./push.mjs";

export const pushSupported = () =>
  typeof window !== "undefined" && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

export async function getRegistration(): Promise<ServiceWorkerRegistration | undefined> {
  if (typeof navigator === "undefined" || !("serviceWorker" in navigator)) return undefined;
  return (await navigator.serviceWorker.getRegistration("/")) ?? (await navigator.serviceWorker.register("/sw.js", { scope: "/" }));
}

async function post(path: string, body?: unknown): Promise<Response> {
  return apiFetch(`${API_BASE}/api/v1/inbox/push/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** Đăng ký push cho thiết bị này (cần quyền Notification đã được cấp hoặc sẽ được hỏi). */
export async function subscribeThisDevice(publicKey: string): Promise<void> {
  const permission = await Notification.requestPermission();
  if (permission !== "granted") throw new Error("Chưa được cấp quyền thông báo.");
  const reg = await getRegistration();
  if (!reg) throw new Error("Trình duyệt không hỗ trợ Service Worker.");
  await navigator.serviceWorker.ready;
  const sub = (await reg.pushManager.getSubscription()) ??
    (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToUint8Array(publicKey) as BufferSource }));
  const json = sub.toJSON();
  const res = await post("subscribe", { endpoint: json.endpoint, keys: json.keys });
  if (!res.ok) throw new Error((await res.json().catch(() => ({})))?.detail || "Không đăng ký được thông báo.");
}

/** Hủy push của thiết bị này (server rồi trình duyệt). Dùng cho nút Tắt và khi Đăng xuất; không bao giờ ném lỗi. */
export async function unsubscribeThisDevice(): Promise<void> {
  try {
    if (!pushSupported()) return;
    const reg = await navigator.serviceWorker.getRegistration("/");
    const sub = await reg?.pushManager.getSubscription();
    if (!sub) return;
    await Promise.race([
      post("unsubscribe", { endpoint: sub.endpoint }).catch(() => undefined),
      new Promise((resolve) => setTimeout(resolve, 3000)),
    ]);
    await sub.unsubscribe().catch(() => undefined);
  } catch { /* đăng xuất vẫn phải tiếp tục */ }
}

export async function sendTestPush(): Promise<{ enabled: boolean; sent: number; failed: number; devices?: number }> {
  const res = await post("test");
  if (!res.ok) throw new Error("Không gửi được thông báo thử.");
  return res.json();
}
