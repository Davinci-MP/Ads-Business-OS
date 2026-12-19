import { NextResponse, type NextRequest } from "next/server";
import { canAccessPath, type AuthUser } from "./lib/rbac";
import { loginUrlFor } from "./lib/push.mjs";

// File PWA tĩnh: trình duyệt tải KHÔNG kèm phiên đăng nhập (SW update check, manifest, icon) → không bao giờ redirect /login hay 403.
const PWA_STATIC = /^\/(sw\.js|manifest\.webmanifest|manifest\.json|favicon\.ico|icon\.png|apple-touch-icon[^/]*\.png|icons\/.+|vextech-[a-z0-9-]+\.png)$/;

export async function middleware(request: NextRequest) {
  const host = (request.headers.get("host") || "").split(":")[0].toLowerCase();
  const { pathname } = request.nextUrl;
  const publicPath = PWA_STATIC.test(pathname) || pathname.startsWith("/_next/") || pathname.startsWith("/api/") ||
    pathname === "/favicon.ico" || pathname === "/login" || pathname.startsWith("/portal/");

  if (host === "app.vextech.vn") {
    if (publicPath || pathname === "/adscheck") return NextResponse.next();
    const target = request.nextUrl.clone();
    target.pathname = "/adscheck";
    if (!target.searchParams.has("ext") && !target.searchParams.has("popup")) target.searchParams.set("ext", "1");
    return NextResponse.redirect(target);
  }
  if (publicPath || (pathname === "/adscheck" && request.nextUrl.searchParams.get("ext") === "1")) {
    return NextResponse.next();
  }
  const token = request.cookies.get("adsos_session")?.value;
  const loginUrl = new URL(loginUrlFor(pathname, request.nextUrl.search), request.url);  // giữ ?chat_id= qua màn đăng nhập
  if (!token) return NextResponse.redirect(loginUrl);
  try {
    const base = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";
    const response = await fetch(`${base}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    if (response.status === 401) {
      const redirect = NextResponse.redirect(loginUrl);
      redirect.cookies.delete("adsos_session");
      return redirect;
    }
    if (!response.ok) return new NextResponse("Không thể xác minh phiên đăng nhập.", { status: 503 });
    const user = await response.json() as AuthUser;
    if (!canAccessPath(user, pathname) && pathname.startsWith("/telegram")) {
      return NextResponse.redirect(new URL("/dashboard", request.url));
    }
    if (!canAccessPath(user, pathname)) return new NextResponse("403 — Bạn không có quyền truy cập trang này.", { status: 403 });
    return NextResponse.next();
  } catch {
    return new NextResponse("Không thể xác minh phiên đăng nhập.", { status: 503 });
  }
}

export const config = {
  // Logo/favicon VEX TECH phải tải được cả khi chưa đăng nhập (màn /login, màn chờ phiên) → không qua middleware.
  // + File PWA tĩnh (sw.js, manifest, icon): trình duyệt tải không kèm cookie → không được qua guard đăng nhập.
  matcher: ["/((?!_next/static|_next/image|favicon.ico|icon\\.png$|sw\\.js$|manifest\\.webmanifest$|manifest\\.json$|apple-touch-icon[^/]*\\.png$|icons/|vextech-[a-z0-9-]+\\.png$).*)"],
};
