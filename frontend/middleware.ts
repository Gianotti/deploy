// The whole site is behind login (Google SSO): any page without a session cookie goes to /login,
// which sends the user back afterwards (?next=). The cookie is only checked for presence here;
// the backend validates the token on every API call and a 401 also lands on /login.
import { NextResponse, type NextRequest } from "next/server";

export function middleware(req: NextRequest) {
  if (req.cookies.get("access_token")?.value) return NextResponse.next();
  const url = req.nextUrl.clone();
  const next = req.nextUrl.pathname + req.nextUrl.search;
  url.pathname = "/login";
  url.search = next && next !== "/" ? `?next=${encodeURIComponent(next)}` : "";
  return NextResponse.redirect(url);
}

export const config = {
  // Everything but the login page, the public maintenance page (panic button), the API proxy
  // (it answers 401 itself) and static assets.
  matcher: ["/((?!login|mantenimiento/|api/|_next/|icon\\.svg|favicon\\.ico|robots\\.txt).*)"],
};
