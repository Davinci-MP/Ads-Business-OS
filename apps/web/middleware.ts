import { NextResponse, type NextRequest } from "next/server";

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

  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
