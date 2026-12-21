"use client";

/**
 * User avatar + dropdown shared by the app navbar and the /landing header: who is logged in,
 * links to every section the role can open (including the landing) and "Salir".
 */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useAuth } from "@/lib/auth";
import type { UserRole } from "@/types";

const ALL: UserRole[] = ["admin", "reader", "comercial"];

export const NAV_LINKS: { href: string; label: string; icon: string; roles: UserRole[] }[] = [
  { href: "/landing",    label: "Estado",       icon: "📡", roles: ALL },
  { href: "/dashboard",  label: "Inicio",       icon: "🚦", roles: ALL },
  { href: "/calendar",   label: "Calendario",   icon: "📅", roles: ALL },
  { href: "/promotions", label: "Promociones",  icon: "🏷️", roles: ALL },
  { href: "/executive",  label: "Negocio",      icon: "📈", roles: ALL },
  { href: "/security",   label: "Seguridad",    icon: "🛡️", roles: ["admin"] },
  { href: "/admin",      label: "Admin",        icon: "⚙️", roles: ["admin", "reader"] },
];

const ROLE_LABEL: Record<UserRole, string> = { admin: "Admin", reader: "Lectura", comercial: "Comercial" };

export function linksFor(role: UserRole | undefined) {
  return NAV_LINKS.filter((l) => !role || l.roles.includes(role));
}

function initials(name: string, email: string) {
  const parts = (name || email).replace(/@.*/, "").split(/[\s._-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "?") + (parts[1]?.[0] ?? "")).toUpperCase();
}

export function Avatar({ name, email, url, size = 32 }: { name: string; email: string; url?: string | null; size?: number }) {
  const [broken, setBroken] = useState(false);
  const style = { width: size, height: size };
  if (url && !broken) {
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={url} alt="" style={style} referrerPolicy="no-referrer" onError={() => setBroken(true)}
                className="rounded-full object-cover shrink-0" />;
  }
  return (
    <span style={{ ...style, fontSize: size * 0.4 }} aria-hidden
          className="rounded-full bg-accent text-white font-semibold flex items-center justify-center shrink-0 select-none">
      {initials(name, email)}
    </span>
  );
}

export default function UserMenu() {
  const { user, logout } = useAuth();
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => { setOpen(false); }, [pathname]);
  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onClick);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onClick); document.removeEventListener("keydown", onKey); };
  }, [open]);

  if (!user) return null;

  return (
    <div ref={ref} className="relative">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}
              title={user.full_name}
              className="flex items-center rounded-full ring-offset-2 ring-offset-card hover:ring-2 hover:ring-line focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
        <Avatar name={user.full_name} email={user.email} url={user.avatar_url} />
        <span className="sr-only">Menú de {user.full_name}</span>
      </button>

      {open && (
        <div role="menu"
             className="absolute right-0 mt-2 w-64 rounded-xl border border-line bg-card shadow-lg z-50 overflow-hidden text-sm">
          <div className="flex items-center gap-3 px-4 py-3 border-b border-line">
            <Avatar name={user.full_name} email={user.email} url={user.avatar_url} size={40} />
            <div className="min-w-0">
              <p className="font-semibold text-ink truncate">{user.full_name}</p>
              <p className="text-xs text-ink-3 truncate">{user.email}</p>
              <span className="mt-1 inline-block text-[11px] rounded-full bg-canvas border border-line px-2 py-px text-ink-2">{ROLE_LABEL[user.role] ?? user.role}</span>
            </div>
          </div>
          <nav className="py-1">
            {linksFor(user.role).map((l) => {
              const active = pathname === l.href || pathname.startsWith(l.href + "/");
              return (
                <Link key={l.href} href={l.href} role="menuitem" aria-current={active ? "page" : undefined}
                      className={`flex items-center gap-3 px-4 py-2 transition ${active ? "text-accent font-medium" : "text-ink-2 hover:bg-canvas hover:text-ink"}`}>
                  <span aria-hidden className="w-5 text-center">{l.icon}</span>{l.label}
                </Link>
              );
            })}
          </nav>
          <div className="border-t border-line py-1">
            <button type="button" role="menuitem" onClick={logout}
                    className="w-full flex items-center gap-3 px-4 py-2 text-ink-2 hover:bg-canvas hover:text-accent transition">
              <span aria-hidden className="w-5 text-center">↩</span>Salir
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
