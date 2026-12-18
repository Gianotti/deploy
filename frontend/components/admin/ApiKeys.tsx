"use client";

/**
 * Admin → API Keys: keys for scripts / third parties to call the API without logging in.
 * Header `X-API-Key: dwm_…` (or `Authorization: Bearer dwm_…`); a key acts with its role.
 * The plain key is shown only once, right after creating it.
 */
import { useEffect, useState } from "react";
import { createApiKey, deleteApiKey, extractError, getApiKeys, revokeApiKey, type ApiKeyItem, type ApiKeyRole } from "@/lib/api";

const muted = "text-gray-500 dark:text-gray-400";
const ROLE_LABEL: Record<ApiKeyRole, string> = {
  reader: "Lectura (solo GET)",
  admin_readonly: "Admin solo lectura (lee todo, no modifica)",
  comercial: "Comercial (lectura + promociones)",
  admin: "Admin (todo menos API keys)",
};
const ROLE_SHORT: Record<ApiKeyRole, string> = {
  reader: "lectura", admin_readonly: "admin solo lectura", comercial: "comercial", admin: "admin",
};
const EXPIRY = [
  { value: "30", label: "30 días" }, { value: "90", label: "90 días" }, { value: "365", label: "1 año" }, { value: "", label: "Nunca" },
];
const STATE: Record<ApiKeyItem["state"], { label: string; cls: string }> = {
  active: { label: "Activa", cls: "bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400" },
  revoked: { label: "Revocada", cls: "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400" },
  expired: { label: "Vencida", cls: "bg-gray-100 text-gray-600 dark:bg-navy-700 dark:text-gray-300" },
};

const fmt = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString("es-AR", { dateStyle: "short", timeStyle: "short" }) : "—";

export default function ApiKeysTab() {
  const [items, setItems] = useState<ApiKeyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<ApiKeyRole>("reader");
  const [expiry, setExpiry] = useState("90");
  const [saving, setSaving] = useState(false);
  const [created, setCreated] = useState<{ name: string; key: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const origin = typeof window !== "undefined" ? window.location.origin : "";

  async function load() {
    try { setItems(await getApiKeys()); setError(""); } catch (e) { setError(extractError(e)); } finally { setLoading(false); }
  }
  useEffect(() => { load(); }, []);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true); setError(""); setCopied(false);
    try {
      const k = await createApiKey({ name, role, expires_in_days: expiry ? Number(expiry) : null });
      setCreated({ name: k.name, key: k.key });
      setName("");
      await load();
    } catch (err) { setError(extractError(err)); } finally { setSaving(false); }
  }

  async function revoke(k: ApiKeyItem) {
    if (!confirm(`¿Revocar "${k.name}"? Deja de funcionar en el acto.`)) return;
    try { await revokeApiKey(k.id); await load(); } catch (e) { setError(extractError(e)); }
  }
  async function remove(k: ApiKeyItem) {
    if (!confirm(`¿Eliminar "${k.name}" del listado?`)) return;
    try { await deleteApiKey(k.id); await load(); } catch (e) { setError(extractError(e)); }
  }
  async function copy(text: string) {
    try { await navigator.clipboard.writeText(text); setCopied(true); } catch { /* user can select it */ }
  }

  return (
    <div className="space-y-6">
      <form onSubmit={create} className="card p-6 space-y-5">
        <div>
          <h2 className="font-semibold text-gray-900 dark:text-white">API Keys</h2>
          <p className={`text-sm ${muted} mt-1`}>
            Para que scripts o terceros consulten la API sin loguearse. Cada key actúa con el rol elegido. Se guarda solo un hash:
            la key completa se muestra una única vez al crearla.
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <div>
            <label className="field-label">Nombre</label>
            <input className="field" required maxLength={100} placeholder="ej. Monitoreo Faraday" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <label className="field-label">Permisos</label>
            <select className="field" value={role} onChange={(e) => setRole(e.target.value as ApiKeyRole)}>
              {(Object.keys(ROLE_LABEL) as ApiKeyRole[]).map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
            </select>
          </div>
          <div>
            <label className="field-label">Vence</label>
            <select className="field" value={expiry} onChange={(e) => setExpiry(e.target.value)}>
              {EXPIRY.map((o) => <option key={o.label} value={o.value}>{o.label}</option>)}
            </select>
          </div>
        </div>
        {error && <p className="text-red-500 text-sm">{error}</p>}
        <button type="submit" disabled={saving || !name.trim()} className="btn-primary">{saving ? "Creando..." : "+ Crear API key"}</button>

        {created && (
          <div className="rounded-xl border border-amber-300 bg-amber-50 dark:bg-amber-900/20 dark:border-amber-700 p-4 space-y-3">
            <p className="text-sm font-semibold text-amber-800 dark:text-amber-200">
              Copiá la key de &ldquo;{created.name}&rdquo; ahora: no se vuelve a mostrar.
            </p>
            <div className="flex gap-2 items-center">
              <code className="flex-1 min-w-0 break-all rounded-lg bg-white dark:bg-navy-900 border border-amber-200 dark:border-navy-700 px-3 py-2 text-sm font-mono text-gray-900 dark:text-gray-100">{created.key}</code>
              <button type="button" onClick={() => copy(created.key)} className="btn-secondary shrink-0">{copied ? "Copiada ✓" : "Copiar"}</button>
            </div>
            <button type="button" onClick={() => setCreated(null)} className={`text-xs underline ${muted}`}>Ya la guardé, ocultar</button>
          </div>
        )}
      </form>

      <div className="card p-6 space-y-3">
        <h3 className="font-semibold text-gray-900 dark:text-white">Cómo usarla</h3>
        <p className={`text-sm ${muted}`}>Mandala en el header <code className="font-mono">X-API-Key</code> (o como <code className="font-mono">Authorization: Bearer</code>). Las rutas son las de la API con el prefijo <code className="font-mono">/api</code>:</p>
        <pre className="whitespace-pre-wrap break-all text-xs bg-gray-50 dark:bg-navy-900 border border-gray-200 dark:border-navy-700 rounded-xl p-4 text-gray-700 dark:text-gray-300">{`curl -H "X-API-Key: dwm_…" ${origin}/api/public/status
curl -H "X-API-Key: dwm_…" "${origin}/api/deploy-status/today?client_id=1"
curl -H "X-API-Key: dwm_…" "${origin}/api/integrators/traffic?minutes=60"`}</pre>
      </div>

      <div className="card p-6 space-y-3">
        <h3 className="font-semibold text-gray-900 dark:text-white">Keys creadas</h3>
        {loading && <p className="text-gray-400 text-sm">Cargando…</p>}
        {!loading && items.length === 0 && <p className={`text-sm ${muted}`}>Todavía no hay API keys.</p>}
        {items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className={`text-left text-xs ${muted} border-b border-gray-200 dark:border-navy-700`}>
                  <th className="py-2 pr-3 font-medium">Nombre</th>
                  <th className="py-2 pr-3 font-medium">Key</th>
                  <th className="py-2 pr-3 font-medium">Permisos</th>
                  <th className="py-2 pr-3 font-medium">Estado</th>
                  <th className="py-2 pr-3 font-medium">Último uso</th>
                  <th className="py-2 pr-3 font-medium">Vence</th>
                  <th className="py-2 pr-3 font-medium">Creada</th>
                  <th className="py-2" />
                </tr>
              </thead>
              <tbody>
                {items.map((k) => (
                  <tr key={k.id} className="border-b border-gray-100 dark:border-navy-800 text-gray-700 dark:text-gray-200 align-top">
                    <td className="py-2 pr-3 font-medium text-gray-900 dark:text-white">{k.name}</td>
                    <td className="py-2 pr-3 font-mono text-xs whitespace-nowrap">{k.prefix}…</td>
                    <td className="py-2 pr-3 whitespace-nowrap">{ROLE_SHORT[k.role] ?? k.role}</td>
                    <td className="py-2 pr-3"><span className={`rounded-full px-2 py-0.5 text-xs ${STATE[k.state].cls}`}>{STATE[k.state].label}</span></td>
                    <td className="py-2 pr-3 whitespace-nowrap">{fmt(k.last_used_at)}</td>
                    <td className="py-2 pr-3 whitespace-nowrap">{k.expires_at ? fmt(k.expires_at) : "Nunca"}</td>
                    <td className="py-2 pr-3 whitespace-nowrap">{fmt(k.created_at)}<span className={`block text-xs ${muted}`}>{k.created_by}</span></td>
                    <td className="py-2 text-right whitespace-nowrap">
                      {k.state === "active"
                        ? <button type="button" onClick={() => revoke(k)} className="btn-secondary hover:!text-red-500">Revocar</button>
                        : <button type="button" onClick={() => remove(k)} className="btn-secondary">Eliminar</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
