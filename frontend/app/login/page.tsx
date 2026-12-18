"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { extractError, getGoogleConfig } from "@/lib/api";
import { useTheme } from "@/lib/theme";

declare global {
  interface Window { google?: any }
}

const GSI_SRC = "https://accounts.google.com/gsi/client";

function loadGsi(): Promise<void> {
  if (window.google?.accounts?.id) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${GSI_SRC}"]`);
    const s = existing ?? Object.assign(document.createElement("script"), { src: GSI_SRC, async: true, defer: true });
    s.addEventListener("load", () => resolve());
    s.addEventListener("error", () => reject(new Error("No se pudo cargar Google")));
    if (!existing) document.head.appendChild(s);
  });
}

/** Botón oficial "Sign in with Google". No se muestra si el backend no tiene GOOGLE_CLIENT_ID. */
function GoogleButton({ dark, onCredential, onError }: {
  dark: boolean; onCredential: (c: string) => void; onError: (m: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [domains, setDomains] = useState<string[] | null>(null);
  const cb = useRef(onCredential);
  cb.current = onCredential;

  useEffect(() => {
    let cancelled = false;
    getGoogleConfig()
      .then(async cfg => {
        if (!cfg.client_id || cancelled) return;
        await loadGsi();
        if (cancelled || !ref.current) return;
        window.google.accounts.id.initialize({
          client_id: cfg.client_id,
          callback: (r: { credential: string }) => cb.current(r.credential),
          hd: cfg.domains.length === 1 ? cfg.domains[0] : undefined,   // sugiere la cuenta del dominio
          ux_mode: "popup",
        });
        window.google.accounts.id.renderButton(ref.current, {
          theme: dark ? "filled_black" : "outline", size: "large", shape: "pill",
          text: "signin_with", width: ref.current.offsetWidth || 320, locale: "es",
        });
        setDomains(cfg.domains);
      })
      .catch(() => { if (!cancelled) onError("No se pudo cargar el ingreso con Google"); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dark]);

  return (
    <div className={domains ? "space-y-2" : "hidden"}>
      <div ref={ref} className="flex justify-center min-h-[44px]" />
      {domains && domains.length > 0 && (
        <p className="text-center text-xs text-gray-400">Con tu cuenta {domains.map(d => "@" + d).join(" o ")}</p>
      )}
      <div className="flex items-center gap-3 text-xs text-gray-400 pt-2">
        <span className="h-px flex-1 bg-gray-200 dark:bg-navy-700" />
        o con email y contraseña
        <span className="h-px flex-1 bg-gray-200 dark:bg-navy-700" />
      </div>
    </div>
  );
}

/** Where to go after logging in: the page that sent the user here (?next=), same-site paths only. */
function afterLogin(): string {
  const next = new URLSearchParams(window.location.search).get("next") || "";
  return next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/login") ? next : "/dashboard";
}

export default function LoginPage() {
  const { login, loginWithGoogle } = useAuth();
  const { theme, toggle } = useTheme();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      await login(email, password);
      router.push(afterLogin());
    } catch {
      setError("Credenciales incorrectas");
    } finally {
      setLoading(false);
    }
  }

  async function handleGoogle(credential: string) {
    setError("");
    setLoading(true);
    try {
      await loginWithGoogle(credential);
      router.push(afterLogin());
    } catch (err) {
      setError(extractError(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center px-4 bg-gray-50 dark:bg-navy-900">
      {/* Theme toggle */}
      <button
        onClick={toggle}
        className="fixed top-4 right-4 w-9 h-9 flex items-center justify-center rounded-lg text-lg
                   text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-navy-700 transition"
      >
        {theme === "dark" ? "☀️" : "🌙"}
      </button>

      <div className="w-full max-w-md">
        <div className="text-center mb-8">
          <div className="text-6xl mb-3">🚀</div>
          <h1 className="text-3xl font-bold text-gray-900 dark:text-white">Deploy Manager</h1>
          <p className="text-gray-500 dark:text-gray-400 mt-2 text-sm">
            Ventanas de deploy por calendario de promociones
          </p>
        </div>

        <form onSubmit={handleSubmit} className="card p-8 space-y-4">
          <GoogleButton dark={theme === "dark"} onCredential={handleGoogle} onError={setError} />
          <div>
            <label className="field-label">Email</label>
            <input
              type="email" value={email} onChange={(e) => setEmail(e.target.value)}
              required className="field" placeholder="tu@email.com"
            />
          </div>
          <div>
            <label className="field-label">Contraseña</label>
            <input
              type="password" value={password} onChange={(e) => setPassword(e.target.value)}
              required className="field" placeholder="••••••••"
            />
          </div>

          {error && (
            <p className="text-red-500 text-sm bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-lg px-4 py-2">
              {error}
            </p>
          )}

          <button type="submit" disabled={loading} className="btn-primary w-full py-3">
            {loading ? "Ingresando..." : "Ingresar"}
          </button>
        </form>

      </div>
    </div>
  );
}
