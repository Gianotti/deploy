"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import type { UserRole } from "@/types";
import Navbar from "./Navbar";

interface Props {
  children: React.ReactNode;
  allowedRoles?: UserRole[];
  /** Usa más ancho de pantalla (tablas densas como el admin). */
  wide?: boolean;
}

export default function AuthGuard({ children, allowedRoles, wide = false }: Props) {
  const { user, loading } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (loading) return;
    if (!user) {
      router.replace(`/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`);
      return;
    }
    if (allowedRoles && !allowedRoles.includes(user.role)) router.replace("/dashboard");
  }, [user, loading, router, allowedRoles]);

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-50 dark:bg-navy-900">
        <div className="text-4xl animate-pulse">🚀</div>
      </div>
    );
  }

  if (!user) return null;

  return (
    <div className="min-h-screen bg-gray-50 dark:bg-navy-900">
      <Navbar wide={wide} />
      <main className={`${wide ? "max-w-screen-2xl sm:px-6" : "max-w-6xl"} mx-auto px-4 py-8`}>{children}</main>
    </div>
  );
}
