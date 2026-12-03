import { NextResponse, type NextRequest } from "next/server";

const ADMIN_ONLY_PREFIXES = [
  "/config",
  "/staff",
  "/vias",
  "/system",
  "/settings",
  "/teams",
  "/telegram",
  "/analytics",
  "/vcc-risk",
  "/risk",
];

function staffAllowedForPath(pathname: string, perms: Set<string>): boolean {
  if (ADMIN_ONLY_PREFIXES.some((prefix) => pathname.startsWith(prefix))) {
    return false;
  }
  if (pathname.startsWith("/bms")) {
    return perms.has("can_share_bm") || perms.has("can_revoke_bm");
  }
  if (pathname.startsWith("/sheets")) {
    return perms.has("can_sync_sheets");
  }
  if (pathname.startsWith("/auto-set-camp") || pathname.startsWith("/ads/")) {
    return perms.has("can_auto_set_camp");
  }
  if (pathname.startsWith("/balances") || pathname.startsWith("/reports") || pathname.startsWith("/reviews")) {
    return perms.has("can_view_finance");
  }
  return true;
}

export function middleware(request: NextRequest) {
  const host = (request.headers.get("host") || "").split(":")[0].toLowerCase();
  const { pathname } = request.nextUrl;

  if (host === "app.vextech.vn") {
    if (
      pathname.startsWith("/_next") ||
      pathname.startsWith("/api") ||
      pathname === "/favicon.ico" ||
      pathname.startsWith("/adscheck")
    ) {
      return NextResponse.next();
    }
    const target = request.nextUrl.clone();
    target.pathname = "/adscheck";
    if (!target.searchParams.has("ext") && !target.searchParams.has("popup")) {
      target.searchParams.set("ext", "1");
    }
    return NextResponse.redirect(target);
  }

  const roleCookie = request.cookies.get("adsos_role")?.value;
  if (roleCookie === "staff") {
    const rawPerms = decodeURIComponent(request.cookies.get("adsos_perms")?.value || "");
    const perms = new Set(rawPerms.split(",").map((p) => p.trim()).filter(Boolean));
    if (!staffAllowedForPath(pathname, perms)) {
      const target = request.nextUrl.clone();
      target.pathname = "/dashboard";
      target.search = "";
      return NextResponse.redirect(target);
    }
  }

  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
