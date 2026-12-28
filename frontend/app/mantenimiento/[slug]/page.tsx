// Public maintenance page that a store is redirected to by the panic button (/security →
// Antipánico). No login (excluded in middleware.ts). Rendered on the server and cached 30 s, so a
// redirected store's traffic barely reaches the backend.
import type { Metadata } from "next";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";
const FALLBACK = "Estamos haciendo tareas de mantenimiento. Volvé a intentar en unos minutos.";

export const revalidate = 30;

interface Data { name: string; message: string; has_logo: boolean }

async function load(slug: string): Promise<Data | null> {
  try {
    const r = await fetch(`${BACKEND}/maintenance/${encodeURIComponent(slug)}`, { next: { revalidate: 30 } });
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

export async function generateMetadata({ params }: { params: { slug: string } }): Promise<Metadata> {
  const d = await load(params.slug);
  return { title: d ? `${d.name} · En mantenimiento` : "En mantenimiento", robots: { index: false, follow: false } };
}

export default async function Maintenance({ params }: { params: { slug: string } }) {
  const d = await load(params.slug);
  return (
    <main className="min-h-screen flex items-center justify-center px-4 bg-gray-50 dark:bg-navy-900">
      <div className="w-full max-w-md text-center space-y-5 rounded-2xl border border-gray-200 dark:border-navy-700 bg-white dark:bg-navy-800 p-8 shadow-sm">
        {d?.has_logo && (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={`/api/maintenance/${encodeURIComponent(params.slug)}/logo`} alt={d.name} className="mx-auto h-16 w-auto object-contain" />
        )}
        <div className="mx-auto h-12 w-12 rounded-full bg-amber-100 dark:bg-amber-900/40 flex items-center justify-center text-2xl" aria-hidden>🛠️</div>
        <div className="space-y-2">
          <h1 className="text-2xl font-bold text-gray-900 dark:text-white">{d ? `${d.name} está en mantenimiento` : "Sitio en mantenimiento"}</h1>
          <p className="text-gray-600 dark:text-gray-300 whitespace-pre-line">{d?.message || FALLBACK}</p>
        </div>
        <p className="text-xs text-gray-400">Gracias por tu paciencia.</p>
      </div>
    </main>
  );
}
