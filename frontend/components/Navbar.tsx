"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { useTheme } from "@/lib/theme";
import UserMenu, { linksFor } from "./UserMenu";

export default function Navbar({ wide = false }: { wide?: boolean }) {
  const pathname = usePathname();
  const { user } = useAuth();
  const { theme, toggle } = useTheme();
  const links = linksFor(user?.role).map((l) => ({ href: l.href, label: `${l.icon} ${l.label}` }));

  return (
    <nav className="bg-white dark:bg-navy-800 border-b border-gray-200 dark:border-navy-700 sticky top-0 z-40">
      <div className={`${wide ? "max-w-screen-2xl sm:px-6" : "max-w-6xl"} mx-auto px-4 flex items-center justify-between h-16`}>
        <div className="flex items-center gap-6">
          <Link href="/landing" className="font-bold text-gray-900 dark:text-white text-lg">🚀 Deploy</Link>
          <div className="hidden sm:flex gap-1">
            {links.map((l) => (
              <Link
                key={l.href}
                href={l.href}
                className={`px-4 py-2 rounded-lg text-sm font-medium transition ${
                  pathname.startsWith(l.href)
                    ? "bg-accent text-white"
                    : "text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-navy-700"
                }`}
              >
                {l.label}
              </Link>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* Theme toggle */}
          <button
            onClick={toggle}
            title={theme === "dark" ? "Cambiar a modo claro" : "Cambiar a modo oscuro"}
            className="w-9 h-9 flex items-center justify-center rounded-lg text-lg transition
                       text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-navy-700"
          >
            {theme === "dark" ? "☀️" : "🌙"}
          </button>

          <UserMenu />
        </div>
      </div>

      {/* Mobile bottom nav */}
      <div className="sm:hidden flex overflow-x-auto border-t border-gray-200 dark:border-navy-700">
        {links.map((l) => (
          <Link
            key={l.href}
            href={l.href}
            className={`flex-1 min-w-[4.5rem] py-3 text-center text-xs font-medium whitespace-nowrap transition ${
              pathname.startsWith(l.href)
                ? "text-accent"
                : "text-gray-400 dark:text-gray-500"
            }`}
          >
            {l.label}
          </Link>
        ))}
      </div>
    </nav>
  );
}
