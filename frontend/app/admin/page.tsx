"use client";

import { useEffect, useState } from "react";
import AuthGuard from "@/components/AuthGuard";
import ClientAvatar from "@/components/ClientAvatar";
import { IntegratorsAdmin } from "@/components/integrators";
import EndpointSecurity from "@/components/admin/EndpointSecurity";
import ApiKeysTab from "@/components/admin/ApiKeys";
import { useAuth } from "@/lib/auth";
import {
  getCountries, createCountry, deleteCountry,
  getClients, createClient, deleteClient, updateClient, updateClientGA4, uploadClientLogo, deleteClientLogo,
  getDeployRules, createDeployRule, deleteDeployRule,
  getNotificationConfig, saveNotificationConfig, sendNotificationNow,
  getGA4CredentialsStatus, saveGA4Credentials, deleteGA4Credentials, getGA4Realtime,
  getGA4Access, getGA4AccessAll, type GA4Access, type GA4AccessUser,
  getCloudflareStatus, saveCloudflareCredentials, deleteCloudflareCredentials, getCloudflareZones, getCloudflareTraffic,
  getRepositories, createRepository, deleteRepository, addClientToRepository, removeClientFromRepository,
  getTeams, createTeam, updateTeam, deleteTeam, addTeamChannel, removeTeamChannel,
  addTeamSlot, updateTeamSlot, deleteTeamSlot, testTeamNotify,
  getExecDigestConfig, saveExecDigestConfig, testExecDigest, previewExecDigest, type ExecDigestConfig,
  extractError,
  type NotificationConfig, type GA4RealtimeData, type GA4CredentialsStatus,
  type CloudflareCredentialsStatus, type CloudflareZone, type CloudflareTraffic,
} from "@/lib/api";
import type { Country, Client, DeployRule, PromoType, DeployStatus, Repository, Team } from "@/types";

type Tab = "countries" | "clients" | "rules" | "notifications" | "ga4" | "cloudflare" | "repositories" | "teams" | "integrators" | "apikeys";

const PROMO_TYPES: PromoType[] = ["PROMO_ESPECIAL", "PROMO_NORMAL"];
const DEPLOY_STATUSES: DeployStatus[] = ["LIBRE", "RESTRINGIDO", "BLOQUEADO"];

const PROMO_LABEL: Record<PromoType, string> = {
  PROMO_ESPECIAL: "Promo Especial 🔴 (bloquea el día)",
  PROMO_NORMAL:   "Comunicación 🟡 (deploy con aviso)",
};

const STATUS_STYLE: Record<DeployStatus, string> = {
  LIBRE:       "text-green-500",
  RESTRINGIDO: "text-yellow-500",
  BLOQUEADO:   "text-red-500",
};

const TIMEZONES: { group: string; zones: { value: string; label: string }[] }[] = [
  { group: "América del Sur", zones: [
    { value: "America/Argentina/Buenos_Aires", label: "Argentina — Buenos Aires" },
    { value: "America/Argentina/Cordoba",      label: "Argentina — Córdoba" },
    { value: "America/Argentina/Mendoza",      label: "Argentina — Mendoza" },
    { value: "America/Sao_Paulo",              label: "Brasil — São Paulo" },
    { value: "America/Santiago",               label: "Chile — Santiago" },
    { value: "America/Bogota",                 label: "Colombia — Bogotá" },
    { value: "America/Lima",                   label: "Perú — Lima" },
    { value: "America/Caracas",                label: "Venezuela — Caracas" },
    { value: "America/La_Paz",                 label: "Bolivia — La Paz" },
    { value: "America/Asuncion",               label: "Paraguay — Asunción" },
    { value: "America/Montevideo",             label: "Uruguay — Montevideo" },
    { value: "America/Guayaquil",              label: "Ecuador — Guayaquil" },
  ]},
  { group: "América Central y México", zones: [
    { value: "America/Mexico_City",  label: "México — Ciudad de México" },
    { value: "America/Monterrey",    label: "México — Monterrey" },
    { value: "America/Tijuana",      label: "México — Tijuana" },
    { value: "America/Guatemala",    label: "Guatemala" },
    { value: "America/Costa_Rica",   label: "Costa Rica" },
    { value: "America/Panama",       label: "Panamá" },
    { value: "America/El_Salvador",  label: "El Salvador" },
    { value: "America/Tegucigalpa",  label: "Honduras" },
    { value: "America/Managua",      label: "Nicaragua" },
  ]},
  { group: "América del Norte", zones: [
    { value: "America/New_York",    label: "EE.UU. — Nueva York (ET)" },
    { value: "America/Chicago",     label: "EE.UU. — Chicago (CT)" },
    { value: "America/Denver",      label: "EE.UU. — Denver (MT)" },
    { value: "America/Los_Angeles", label: "EE.UU. — Los Ángeles (PT)" },
    { value: "America/Toronto",     label: "Canadá — Toronto" },
  ]},
  { group: "Caribe", zones: [
    { value: "America/Santo_Domingo", label: "Rep. Dominicana" },
    { value: "America/Havana",        label: "Cuba — La Habana" },
    { value: "America/Puerto_Rico",   label: "Puerto Rico" },
  ]},
  { group: "Europa", zones: [
    { value: "Europe/Madrid",    label: "España — Madrid" },
    { value: "Europe/London",    label: "Reino Unido — Londres" },
    { value: "Europe/Paris",     label: "Francia — París" },
    { value: "Europe/Lisbon",    label: "Portugal — Lisboa" },
  ]},
  { group: "Otros", zones: [
    { value: "UTC", label: "UTC" },
    { value: "Australia/Sydney", label: "Australia — Sídney" },
  ]},
];

// ─── Countries ────────────────────────────────────────────────────────────────

function CountriesTab() {
  const [countries, setCountries] = useState<Country[]>([]);
  const [loading, setLoading] = useState(true);
  const [form, setForm] = useState({ name: "", iso_code: "", timezone: "" });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setLoading(true);
    try { setCountries(await getCountries()); } finally { setLoading(false); }
  }
  useEffect(() => { load(); }, []);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault(); setError("");
    if (countries.some(c => c.iso_code === form.iso_code)) {
      setError(`El código ISO "${form.iso_code}" ya existe`); return;
    }
    setSaving(true);
    try { await createCountry(form); setForm({ name: "", iso_code: "", timezone: "" }); load(); }
    catch (err: any) { setError(extractError(err)); }
    finally { setSaving(false); }
  }

  async function handleDelete(id: number, name: string) {
    if (!confirm(`¿Eliminar "${name}"?`)) return;
    try { await deleteCountry(id); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  return (
    <div className="space-y-6">
      <form onSubmit={handleCreate} className="card p-6 space-y-4">
        <h2 className="font-semibold text-gray-900 dark:text-white">Nuevo país</h2>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <div>
            <label className="field-label">Nombre</label>
            <input className="field" required value={form.name}
              onChange={e => setForm({ ...form, name: e.target.value })} placeholder="Brasil" />
          </div>
          <div>
            <label className="field-label">Código ISO</label>
            <input className="field" required maxLength={3} value={form.iso_code}
              onChange={e => setForm({ ...form, iso_code: e.target.value.toUpperCase() })} placeholder="BRA" />
          </div>
          <div>
            <label className="field-label">Timezone</label>
            <select className="field" required value={form.timezone}
              onChange={e => setForm({ ...form, timezone: e.target.value })}>
              <option value="">Seleccioná un timezone...</option>
              {TIMEZONES.map(g => (
                <optgroup key={g.group} label={g.group}>
                  {g.zones.map(z => <option key={z.value} value={z.value}>{z.label}</option>)}
                </optgroup>
              ))}
            </select>
          </div>
        </div>
        {error && <p className="text-red-500 text-sm">{error}</p>}
        <button type="submit" disabled={saving} className="btn-primary">{saving ? "Guardando..." : "+ Agregar país"}</button>
      </form>

      <div className="space-y-2">
        {loading && <p className="text-gray-400 text-sm">Cargando...</p>}
        {countries.map(c => (
          <div key={c.id} className="card px-5 py-3 flex items-center justify-between">
            <div>
              <span className="font-medium text-gray-900 dark:text-white">{c.name}</span>
              <span className="ml-3 text-xs bg-gray-100 dark:bg-navy-700 text-gray-500 dark:text-gray-400 px-2 py-0.5 rounded-full">{c.iso_code}</span>
              <span className="ml-2 text-gray-400 text-sm">{c.timezone}</span>
            </div>
            <button onClick={() => handleDelete(c.id, c.name)} className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-xl px-2">×</button>
          </div>
        ))}
      </div>
    </div>
  );
}

// ─── Clients ──────────────────────────────────────────────────────────────────

function ClientsTab() {
  const [clients, setClients] = useState<Client[]>([]);
  const [countries, setCountries] = useState<Country[]>([]);
  const [loading, setLoading] = useState(true);
  const [form, setForm] = useState({ name: "", country_id: "" });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [editingThreshold, setEditingThreshold] = useState<Record<number, string>>({});
  const [savingThreshold, setSavingThreshold] = useState<number | null>(null);
  const [msg, setMsg] = useState("");

  async function load() {
    setLoading(true);
    try {
      const [cls, cts] = await Promise.all([getClients(), getCountries()]);
      setClients(cls); setCountries(cts);
      const map: Record<number, string> = {};
      cls.forEach(c => { map[c.id] = c.user_threshold != null ? String(c.user_threshold) : ""; });
      setEditingThreshold(map);
      if (cts.length && !form.country_id) setForm(f => ({ ...f, country_id: String(cts[0].id) }));
    } finally { setLoading(false); }
  }
  useEffect(() => { load(); }, []);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault(); setError(""); setSaving(true);
    try { await createClient({ name: form.name, country_id: Number(form.country_id) }); setForm(f => ({ ...f, name: "" })); load(); }
    catch (err: any) { setError(extractError(err)); }
    finally { setSaving(false); }
  }

  async function handleDelete(id: number, name: string) {
    if (!confirm(`¿Eliminar "${name}"?`)) return;
    try { await deleteClient(id); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  async function handleSaveThreshold(id: number) {
    setSavingThreshold(id);
    try {
      const raw = editingThreshold[id]?.trim();
      const value = raw === "" ? null : Number(raw);
      await updateClient(id, { user_threshold: value });
      setMsg("Umbral guardado ✅");
    } catch (err: any) { setError(extractError(err)); }
    finally { setSavingThreshold(null); setTimeout(() => setMsg(""), 3000); }
  }

  return (
    <div className="space-y-6">
      <form onSubmit={handleCreate} className="card p-6 space-y-4">
        <h2 className="font-semibold text-gray-900 dark:text-white">Nuevo cliente</h2>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="field-label">Nombre</label>
            <input className="field" required value={form.name}
              onChange={e => setForm({ ...form, name: e.target.value })} placeholder="Banco Nación" />
          </div>
          <div>
            <label className="field-label">País</label>
            <select className="field" value={form.country_id}
              onChange={e => setForm({ ...form, country_id: e.target.value })}>
              {countries.map(c => <option key={c.id} value={c.id}>{c.name} ({c.iso_code})</option>)}
            </select>
          </div>
        </div>
        {error && <p className="text-red-500 text-sm">{error}</p>}
        <button type="submit" disabled={saving || !countries.length} className="btn-primary">
          {saving ? "Guardando..." : "+ Agregar cliente"}
        </button>
      </form>

      {/* Umbrales de tráfico */}
      <div className="card p-6 space-y-4">
        <div>
          <h2 className="font-semibold text-gray-900 dark:text-white">Umbral de usuarios activos</h2>
          <p className="text-sm text-gray-500 dark:text-gray-400 mt-1">
            Si los usuarios activos superan el umbral configurado, el deploy se bloquea automáticamente. Dejá vacío para desactivar.
          </p>
        </div>
        {msg && <p className="text-green-500 text-sm">{msg}</p>}
        {error && <p className="text-red-500 text-sm">{error}</p>}
        <div className="space-y-2">
          {clients.map(c => (
            <div key={c.id} className="flex items-center gap-3 flex-wrap">
              <div className="flex items-center gap-2 w-48 flex-shrink-0">
                {c.has_logo ? (
                  <div className="w-7 h-7 rounded-md overflow-hidden flex-shrink-0 bg-gray-50 dark:bg-navy-900 border border-gray-200 dark:border-navy-700">
                    <img src={`/api/clients/${c.id}/logo`} alt={c.name} className="object-contain w-full h-full" />
                  </div>
                ) : (
                  <ClientAvatar name={c.name} size="sm" />
                )}
                <div className="min-w-0">
                  <p className="text-sm font-medium text-gray-900 dark:text-white truncate">{c.name}</p>
                  <p className="text-xs text-gray-400">{c.country.iso_code}</p>
                </div>
              </div>
              <div className="flex items-center gap-2 flex-1 min-w-0">
                <div className="relative flex-1 max-w-xs">
                  <input
                    type="number" min="1" step="1"
                    className="field pr-16"
                    placeholder="Sin umbral"
                    value={editingThreshold[c.id] ?? ""}
                    onChange={e => setEditingThreshold({ ...editingThreshold, [c.id]: e.target.value })}
                  />
                  <span className="absolute right-3 top-1/2 -translate-y-1/2 text-xs text-gray-400 pointer-events-none">usuarios</span>
                </div>
                <button onClick={() => handleSaveThreshold(c.id)} disabled={savingThreshold === c.id}
                  className="btn-primary text-xs py-2 px-3 flex-shrink-0">
                  {savingThreshold === c.id ? "..." : "Guardar"}
                </button>
                {c.user_threshold != null && (
                  <span className="text-xs font-semibold px-2 py-1 rounded-full bg-orange-100 dark:bg-orange-900/30 text-orange-600 dark:text-orange-400 border border-orange-200 dark:border-orange-800/40 flex-shrink-0">
                    bloquea en ≥ {c.user_threshold}
                  </span>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="space-y-2">
        <h2 className="font-semibold text-gray-900 dark:text-white text-sm uppercase tracking-wide px-1">Clientes</h2>
        {loading && <p className="text-gray-400 text-sm">Cargando...</p>}
        {clients.map(c => (
          <div key={c.id} className="card px-5 py-3 flex items-center justify-between gap-4">
            <div className="flex items-center gap-3 min-w-0">
              {/* Logo preview */}
              {c.has_logo ? (
                <div className="w-10 h-10 rounded-lg overflow-hidden flex-shrink-0 bg-white dark:bg-navy-900 border border-gray-200 dark:border-navy-700">
                  <img src={`/api/clients/${c.id}/logo`} alt={c.name} className="object-contain w-full h-full" />
                </div>
              ) : (
                <ClientAvatar name={c.name} size="sm" />
              )}
              <div className="min-w-0">
                <span className="font-medium text-gray-900 dark:text-white">{c.name}</span>
                <span className="ml-3 text-gray-400 text-sm">{c.country.name}</span>
                <span className="ml-2 text-xs bg-gray-100 dark:bg-navy-700 text-gray-500 dark:text-gray-400 px-2 py-0.5 rounded-full">{c.country.iso_code}</span>
                {c.user_threshold != null && (
                  <span className="ml-2 text-xs bg-orange-50 dark:bg-orange-900/20 text-orange-500 px-2 py-0.5 rounded-full border border-orange-200 dark:border-orange-800/40">
                    umbral: {c.user_threshold}
                  </span>
                )}
              </div>
            </div>
            <div className="flex items-center gap-2 flex-shrink-0">
              {c.has_logo ? (
                <button onClick={async () => { if (!confirm("¿Eliminar logo?")) return; try { await deleteClientLogo(c.id); load(); } catch (err: any) { alert(extractError(err)); } }}
                  className="text-xs text-red-500 hover:underline">Quitar logo</button>
              ) : (
                <label className="cursor-pointer flex items-center gap-1 px-3 py-1.5 rounded-lg border border-dashed border-gray-300 dark:border-navy-600 text-xs text-gray-500 dark:text-gray-400 hover:border-accent hover:text-accent transition">
                  🖼 Logo
                  <input type="file" className="hidden" accept="image/png,image/jpeg,image/webp,image/gif,image/svg+xml"
                    onChange={async e => { const f = e.target.files?.[0]; if (!f) return; try { await uploadClientLogo(c.id, f); load(); } catch (err: any) { alert(extractError(err)); } e.target.value = ""; }} />
                </label>
              )}
              <button onClick={() => handleDelete(c.id, c.name)} className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-xl px-2">×</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

// ─── Deploy Rules ─────────────────────────────────────────────────────────────

const EMPTY_RULE = {
  promo_type: "PROMO_ESPECIAL" as PromoType,
  min_criticality: 1,
  deploy_status: "BLOQUEADO" as DeployStatus,
  window_start: "", window_end: "", description: "",
};

function RulesTab() {
  const [rules, setRules] = useState<DeployRule[]>([]);
  const [loading, setLoading] = useState(true);
  const [form, setForm] = useState(EMPTY_RULE);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setLoading(true);
    try { setRules(await getDeployRules()); } finally { setLoading(false); }
  }
  useEffect(() => { load(); }, []);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault(); setError(""); setSaving(true);
    try {
      const payload = form.promo_type === "PROMO_ESPECIAL"
        ? { ...form, deploy_status: "BLOQUEADO" as DeployStatus, min_criticality: 1, window_start: undefined, window_end: undefined }
        : { ...form, window_start: form.window_start || undefined, window_end: form.window_end || undefined };
      await createDeployRule({ ...payload, description: form.description || undefined });
      setForm(EMPTY_RULE); load();
    } catch (err: any) { setError(extractError(err)); }
    finally { setSaving(false); }
  }

  async function handleDelete(id: number) {
    if (!confirm("¿Eliminar esta regla?")) return;
    await deleteDeployRule(id); load();
  }

  return (
    <div className="space-y-6">
      <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl px-4 py-3 text-sm text-blue-700 dark:text-gray-400">
        Defaults sin regla: <span className="text-red-500 font-semibold">PROMO_ESPECIAL → BLOQUEADO</span> ·
        <span className="text-yellow-500 font-semibold"> Comunicación → RESTRINGIDO</span>
      </div>

      <form onSubmit={handleCreate} className="card p-6 space-y-5">
        <h2 className="font-semibold text-gray-900 dark:text-white">Nueva regla</h2>

        <div>
          <label className="field-label">Tipo de promo</label>
          <select className="field sm:w-72" value={form.promo_type}
            onChange={e => {
              const t = e.target.value as PromoType;
              setForm({ ...form, promo_type: t, deploy_status: t === "PROMO_ESPECIAL" ? "BLOQUEADO" : form.deploy_status, min_criticality: 1 });
            }}>
            {PROMO_TYPES.map(t => <option key={t} value={t}>{PROMO_LABEL[t]}</option>)}
          </select>
        </div>

        {form.promo_type === "PROMO_ESPECIAL" && (
          <div className="bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-xl px-4 py-3 text-sm text-red-600 dark:text-red-400">
            🔴 Promo Especial siempre bloquea el deploy. No requiere configurar criticidad ni ventana horaria.
          </div>
        )}

        {form.promo_type === "PROMO_NORMAL" && (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="field-label">Criticidad mínima</label>
              <select className="field" value={form.min_criticality}
                onChange={e => setForm({ ...form, min_criticality: Number(e.target.value) })}>
                {[1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n}</option>)}
              </select>
            </div>
            <div>
              <label className="field-label">Estado resultante</label>
              <select className="field" value={form.deploy_status}
                onChange={e => setForm({ ...form, deploy_status: e.target.value as DeployStatus })}>
                {DEPLOY_STATUSES.filter(s => s !== "BLOQUEADO").map(s => <option key={s} value={s}>{s}</option>)}
              </select>
            </div>
          </div>
        )}

        {form.promo_type === "PROMO_NORMAL" && form.deploy_status === "RESTRINGIDO" && (
          <div className="grid grid-cols-2 gap-4">
            <div>
              <label className="field-label">Ventana inicio</label>
              <input className="field" type="time" value={form.window_start}
                onChange={e => setForm({ ...form, window_start: e.target.value })} />
            </div>
            <div>
              <label className="field-label">Ventana fin</label>
              <input className="field" type="time" value={form.window_end}
                onChange={e => setForm({ ...form, window_end: e.target.value })} />
            </div>
          </div>
        )}

        <div>
          <label className="field-label">Descripción (opcional)</label>
          <input className="field" value={form.description}
            onChange={e => setForm({ ...form, description: e.target.value })}
            placeholder="Ej: Comunicación alta criticidad → ventana nocturna" />
        </div>

        {error && <p className="text-red-500 text-sm">{error}</p>}
        <button type="submit" disabled={saving} className="btn-primary">{saving ? "Guardando..." : "+ Agregar regla"}</button>
      </form>

      <div className="space-y-2">
        {loading && <p className="text-gray-400 text-sm">Cargando...</p>}
        {rules.map(r => (
          <div key={r.id} className="card px-5 py-3 flex items-start justify-between gap-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-xs font-bold text-accent">{PROMO_LABEL[r.promo_type] ?? r.promo_type}</span>
                {r.promo_type === "PROMO_NORMAL" && (
                  <span className="text-gray-400 text-xs">crit ≥ {r.min_criticality}</span>
                )}
                <span className="text-gray-400 text-xs">→</span>
                <span className={`text-sm font-bold ${STATUS_STYLE[r.deploy_status]}`}>{r.deploy_status}</span>
                {r.window_start && <span className="text-yellow-500 font-mono text-xs">{r.window_start}–{r.window_end}</span>}
              </div>
              {r.description && <p className="text-gray-500 dark:text-gray-400 text-sm">{r.description}</p>}
            </div>
            <button onClick={() => handleDelete(r.id)} className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-xl flex-shrink-0">×</button>
          </div>
        ))}
        {!loading && rules.length === 0 && <p className="text-gray-400 text-sm">No hay reglas — se usan los defaults del motor.</p>}
      </div>
    </div>
  );
}

// ─── Notifications ───────────────────────────────────────────────────────────

function NotificationsTab() {
  const [config, setConfig] = useState<NotificationConfig | null>(null);
  const [saving, setSaving] = useState(false);
  const [sending, setSending] = useState(false);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    getNotificationConfig().then(setConfig).catch(() => setConfig({ id: 1, webhook_url: "", time_1: null, time_2: null, time_3: null, is_active: false }));
  }, []);

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (!config) return;
    setError(""); setSaving(true);
    try {
      const saved = await saveNotificationConfig({ webhook_url: config.webhook_url, time_1: config.time_1 || null, time_2: config.time_2 || null, time_3: config.time_3 || null, is_active: config.is_active });
      setConfig(saved); setMsg("Configuración guardada ✅");
    } catch (err: any) { setError(extractError(err)); }
    finally { setSaving(false); setTimeout(() => setMsg(""), 3000); }
  }

  async function handleSendNow() {
    setSending(true); setError("");
    try {
      const res = await sendNotificationNow();
      setMsg("Mensaje enviado ✅");
    } catch (err: any) { setError(extractError(err)); }
    finally { setSending(false); setTimeout(() => setMsg(""), 4000); }
  }

  if (!config) return <div className="text-gray-400 text-sm">Cargando...</div>;

  return (
    <div className="space-y-6">
      <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl px-4 py-3 text-sm text-blue-700 dark:text-gray-400">
        Configurá un webhook de Google Chat para recibir el estado de deploy de todos los clientes en hasta 3 horarios por día (hora UTC).
      </div>

      <form onSubmit={handleSave} className="card p-6 space-y-5">
        <h2 className="font-semibold text-gray-900 dark:text-white">Configuración de notificaciones</h2>

        <div>
          <label className="field-label">URL del Webhook de Google Chat</label>
          <input className="field" type="url" placeholder="https://chat.googleapis.com/v1/spaces/.../messages?key=..." value={config.webhook_url}
            onChange={e => setConfig({ ...config, webhook_url: e.target.value })} />
          <p className="text-xs text-gray-400 mt-1">En Google Chat: Manage Webhooks → Add Webhook → copiar URL</p>
        </div>

        <div className="grid grid-cols-3 gap-4">
          {([1, 2, 3] as const).map(n => (
            <div key={n}>
              <label className="field-label">Horario {n} (UTC)</label>
              <input className="field" type="time"
                value={(config as any)[`time_${n}`] ?? ""}
                onChange={e => setConfig({ ...config, [`time_${n}`]: e.target.value || null } as any)} />
            </div>
          ))}
        </div>

        <div className="flex items-center gap-3">
          <button type="button" onClick={() => setConfig({ ...config, is_active: !config.is_active })}
            className={`relative w-11 h-6 rounded-full transition-colors ${config.is_active ? "bg-green-500" : "bg-gray-300 dark:bg-gray-600"}`}>
            <span className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow transition-transform ${config.is_active ? "translate-x-5" : ""}`} />
          </button>
          <span className="text-sm text-gray-600 dark:text-gray-300">{config.is_active ? "Notificaciones activas" : "Notificaciones desactivadas"}</span>
        </div>

        {error && <p className="text-red-500 text-sm">{error}</p>}
        {msg && <p className="text-green-500 text-sm">{msg}</p>}

        <div className="flex gap-3 flex-wrap">
          <button type="submit" disabled={saving} className="btn-primary">{saving ? "Guardando..." : "Guardar configuración"}</button>
          <button type="button" disabled={sending || !config.webhook_url} onClick={handleSendNow}
            className="px-5 py-2.5 rounded-xl border border-gray-200 dark:border-navy-700 text-sm font-semibold text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-navy-700 transition disabled:opacity-50">
            {sending ? "Enviando..." : "📨 Enviar ahora"}
          </button>
        </div>
      </form>

      <ExecDigestCard />
    </div>
  );
}

const WEEKDAYS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"];

function ExecDigestCard() {
  const [cfg, setCfg] = useState<ExecDigestConfig | null>(null);
  const [busy, setBusy] = useState<"" | "save" | "test" | "preview">("");
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<string | null>(null);

  useEffect(() => {
    getExecDigestConfig().then(setCfg)
      .catch(() => setCfg({ enabled: false, webhook_url: "", weekday: 0, time: "12:00", base_url: "" }));
  }, []);

  async function run(kind: "save" | "test" | "preview") {
    if (!cfg) return;
    setBusy(kind); setError(""); setMsg("");
    try {
      if (kind === "save") {
        setCfg(await saveExecDigestConfig({ ...cfg, webhook_url: cfg.webhook_url || null, base_url: cfg.base_url || null }));
        setMsg("Configuración guardada ✅");
      } else if (kind === "test") {
        await testExecDigest();
        setMsg("Resumen enviado ✅");
      } else {
        setPreview(await previewExecDigest());
      }
    } catch (err: any) { setError(extractError(err)); }
    finally { setBusy(""); setTimeout(() => setMsg(""), 4000); }
  }

  if (!cfg) return null;
  const btn2 = "px-5 py-2.5 rounded-xl border border-gray-200 dark:border-navy-700 text-sm font-semibold text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-navy-700 transition disabled:opacity-50";

  return (
    <form onSubmit={e => { e.preventDefault(); run("save"); }} className="card p-6 space-y-5">
      <div>
        <h2 className="font-semibold text-gray-900 dark:text-white">Resumen semanal para dirección (CMO)</h2>
        <p className="text-xs text-gray-500 dark:text-gray-400 mt-1">
          Envía una vez por semana los KPIs de los últimos 7 días, el mes en curso, las alertas (caídas de 20% o más), campañas sospechosas y las próximas promos. Usa el mismo cálculo que /executive.
        </p>
      </div>

      <div>
        <label className="field-label">URL del Webhook de Google Chat</label>
        <input className="field" type="url" placeholder="https://chat.googleapis.com/v1/spaces/.../messages?key=..."
          value={cfg.webhook_url ?? ""} onChange={e => setCfg({ ...cfg, webhook_url: e.target.value })} />
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div>
          <label className="field-label">Día</label>
          <select className="field" value={cfg.weekday} onChange={e => setCfg({ ...cfg, weekday: Number(e.target.value) })}>
            {WEEKDAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
          </select>
        </div>
        <div>
          <label className="field-label">Hora (UTC)</label>
          <input className="field" type="time" value={cfg.time} onChange={e => setCfg({ ...cfg, time: e.target.value })} />
        </div>
        <div>
          <label className="field-label">URL del sitio (para el link)</label>
          <input className="field" type="url" placeholder="https://deploy.midominio.com"
            value={cfg.base_url ?? ""} onChange={e => setCfg({ ...cfg, base_url: e.target.value })} />
        </div>
      </div>

      <div className="flex items-center gap-3">
        <button type="button" onClick={() => setCfg({ ...cfg, enabled: !cfg.enabled })}
          className={`relative w-11 h-6 rounded-full transition-colors ${cfg.enabled ? "bg-green-500" : "bg-gray-300 dark:bg-gray-600"}`}>
          <span className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow transition-transform ${cfg.enabled ? "translate-x-5" : ""}`} />
        </button>
        <span className="text-sm text-gray-600 dark:text-gray-300">{cfg.enabled ? "Resumen semanal activo" : "Resumen semanal desactivado"}</span>
      </div>

      {error && <p className="text-red-500 text-sm">{error}</p>}
      {msg && <p className="text-green-500 text-sm">{msg}</p>}

      <div className="flex gap-3 flex-wrap">
        <button type="submit" disabled={!!busy} className="btn-primary">{busy === "save" ? "Guardando..." : "Guardar"}</button>
        <button type="button" disabled={!!busy || !cfg.webhook_url} onClick={() => run("test")} className={btn2}>
          {busy === "test" ? "Enviando..." : "📨 Enviar ahora"}
        </button>
        <button type="button" disabled={!!busy} onClick={() => run("preview")} className={btn2}>
          {busy === "preview" ? "Generando..." : "👁 Vista previa"}
        </button>
      </div>

      {preview != null && (
        <pre className="whitespace-pre-wrap text-xs bg-gray-50 dark:bg-navy-900 border border-gray-200 dark:border-navy-700 rounded-xl p-4 text-gray-700 dark:text-gray-300 max-h-96 overflow-y-auto">{preview}</pre>
      )}
    </form>
  );
}

// ─── GA4 ─────────────────────────────────────────────────────────────────────

type CredMode = "sa" | "oauth";

const ACCESS_SOURCE_LABEL: Record<GA4AccessUser["source"], string> = {
  property: "Property", account: "Cuenta (heredado)", "property+account": "Property + Cuenta",
};

// ";" + BOM: Excel en español abre el archivo con columnas y acentos bien.
function downloadAccessCsv(list: GA4Access[], filename: string) {
  const esc = (v: string | null | undefined) => `"${(v ?? "").replace(/"/g, '""')}"`;
  const header = ["Cliente", "Property ID", "Property", "Cuenta", "Email", "Rol efectivo",
    "Rol en property", "Rol en cuenta", "Origen", "Restricciones", "Error"];
  const rows: string[][] = [];
  for (const a of list) {
    const base = [a.client_name, a.property_id ?? "", a.property_name ?? "", a.account_name ?? a.account ?? ""];
    if (a.error || a.users.length === 0) {
      rows.push([...base, "", "", "", "", "", "", a.error ?? "Sin usuarios"]);
      continue;
    }
    for (const u of a.users) {
      rows.push([...base, u.email, u.role, u.property_roles.join(", "), u.account_roles.join(", "),
        ACCESS_SOURCE_LABEL[u.source], u.restrictions.join(", "), a.account_error ?? ""]);
    }
  }
  const csv = "﻿" + [header, ...rows].map(r => r.map(esc).join(";")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url; link.download = filename; link.click();
  URL.revokeObjectURL(url);
}

function accessFilename(name: string) {
  const day = new Date().toISOString().slice(0, 10);
  return `ga4-usuarios-${slug(name) || "clientes"}-${day}.csv`;
}

function GA4AccessModal({ client, onClose }: { client: Client; onClose: () => void }) {
  const [data, setData] = useState<GA4Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  async function load(refresh = false) {
    setLoading(true); setError("");
    try { setData(await getGA4Access(client.id, refresh)); }
    catch (err: any) { setError(extractError(err)); }
    finally { setLoading(false); }
  }

  useEffect(() => { load(); }, [client.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const err = error || data?.error;

  return (
    <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={onClose}>
      <div className="card w-full max-w-3xl max-h-[85vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="p-5 border-b border-gray-100 dark:border-navy-700 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 className="font-semibold text-gray-900 dark:text-white">👥 Usuarios con acceso — {client.name}</h3>
            <p className="text-xs text-gray-500 dark:text-gray-400 mt-1 truncate">
              {data?.property_name ? `${data.property_name} · ` : ""}<span className="font-mono">{data?.property_id ?? client.ga4_property_id}</span>
              {data?.account_name ? ` · Cuenta: ${data.account_name}` : ""}
            </p>
          </div>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-700 dark:hover:text-white text-xl leading-none" aria-label="Cerrar">×</button>
        </div>

        <div className="p-5 overflow-y-auto flex-1 space-y-3">
          {loading && <p className="text-sm text-gray-500 dark:text-gray-400">Cargando accesos...</p>}
          {!loading && err && (
            <div className="bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-xl px-4 py-3 text-sm text-red-600 dark:text-red-400">❌ {err}</div>
          )}
          {!loading && !err && data?.account_error && (
            <div className="bg-yellow-50 dark:bg-yellow-900/20 border border-yellow-200 dark:border-yellow-800 rounded-xl px-4 py-3 text-xs text-yellow-700 dark:text-yellow-400">
              ⚠️ No se pudieron leer los accesos heredados de la cuenta: {data.account_error}. Se muestran solo los de la property.
            </div>
          )}
          {!loading && !err && data && data.users.length === 0 && (
            <p className="text-sm text-gray-500 dark:text-gray-400">La property no tiene usuarios con acceso directo.</p>
          )}
          {!loading && !err && data && data.users.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-gray-500 dark:text-gray-400 border-b border-gray-100 dark:border-navy-700">
                    <th className="py-2 pr-3 font-medium">Email</th>
                    <th className="py-2 pr-3 font-medium">Rol</th>
                    <th className="py-2 pr-3 font-medium">Origen</th>
                    <th className="py-2 font-medium">Restricciones</th>
                  </tr>
                </thead>
                <tbody>
                  {data.users.map(u => (
                    <tr key={u.email} className="border-b border-gray-50 dark:border-navy-700/50">
                      <td className="py-2 pr-3 text-gray-900 dark:text-white break-all">{u.email}</td>
                      <td className="py-2 pr-3 whitespace-nowrap">
                        <span className={`text-xs font-semibold px-2 py-0.5 rounded-full ${u.role === "Administrador"
                          ? "bg-red-100 dark:bg-red-900/30 text-red-600 dark:text-red-400"
                          : u.role === "Editor" || u.role === "Marketer"
                            ? "bg-orange-100 dark:bg-orange-900/30 text-orange-600 dark:text-orange-400"
                            : "bg-gray-100 dark:bg-navy-700 text-gray-600 dark:text-gray-300"}`}>{u.role}</span>
                      </td>
                      <td className="py-2 pr-3 text-xs text-gray-500 dark:text-gray-400 whitespace-nowrap">{ACCESS_SOURCE_LABEL[u.source]}</td>
                      <td className="py-2 text-xs text-gray-500 dark:text-gray-400">{u.restrictions.join(", ") || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="text-xs text-gray-400 mt-3">{data.users.length} usuario{data.users.length === 1 ? "" : "s"}. El rol es el más alto entre la property y la cuenta.</p>
            </div>
          )}
        </div>

        <div className="p-4 border-t border-gray-100 dark:border-navy-700 flex gap-2 justify-end flex-wrap">
          <button onClick={() => load(true)} disabled={loading}
            className="px-4 py-2 rounded-xl border border-gray-200 dark:border-navy-700 text-sm text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-navy-700 transition">
            🔄 Actualizar
          </button>
          <button onClick={() => data && downloadAccessCsv([data], accessFilename(client.name))}
            disabled={loading || !data || !!data.error} className="btn-primary text-sm py-2 px-4">
            ⬇️ Exportar CSV
          </button>
        </div>
      </div>
    </div>
  );
}

function GA4Tab() {
  const [credStatus, setCredStatus] = useState<GA4CredentialsStatus | null>(null);
  const [credJson, setCredJson] = useState("");
  const [credMode, setCredMode] = useState<CredMode>("sa");
  const [oauthForm, setOauthForm] = useState({ client_id: "", client_secret: "", refresh_token: "" });
  const [clients, setClients] = useState<Client[]>([]);
  const [realtime, setRealtime] = useState<GA4RealtimeData[]>([]);
  const [savingCreds, setSavingCreds] = useState(false);
  const [loadingRealtime, setLoadingRealtime] = useState(false);
  const [editingGA4, setEditingGA4] = useState<Record<number, string>>({});
  const [savingGA4, setSavingGA4] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");
  const [accessClient, setAccessClient] = useState<Client | null>(null);
  const [exportingAll, setExportingAll] = useState(false);

  async function handleExportAllAccess() {
    setExportingAll(true); setError("");
    try { downloadAccessCsv(await getGA4AccessAll(), accessFilename("todos")); }
    catch (err: any) { setError(extractError(err)); }
    finally { setExportingAll(false); }
  }

  useEffect(() => {
    getGA4CredentialsStatus().then(setCredStatus).catch(() => setCredStatus({ configured: false }));
    getClients().then(cs => { setClients(cs); const map: Record<number,string> = {}; cs.forEach(c => { map[c.id] = c.ga4_property_id ?? ""; }); setEditingGA4(map); });
  }, []);

  async function handleSaveCreds(e: React.FormEvent, jsonOverride?: string) {
    e.preventDefault(); setError(""); setSavingCreds(true);
    const json = jsonOverride ?? credJson;
    try {
      await saveGA4Credentials(json);
      const status = await getGA4CredentialsStatus();
      setCredStatus(status); setCredJson(""); setMsg("Credenciales guardadas ✅");
    } catch (err: any) { setError(extractError(err)); }
    finally { setSavingCreds(false); setTimeout(() => setMsg(""), 3000); }
  }

  async function handleDeleteCreds() {
    if (!confirm("¿Eliminar las credenciales de GA4?")) return;
    await deleteGA4Credentials();
    setCredStatus({ configured: false });
  }

  async function handleSavePropertyId(clientId: number) {
    setSavingGA4(clientId);
    try {
      const val = editingGA4[clientId]?.trim() || null;
      const updated = await updateClientGA4(clientId, val);
      setClients(cs => cs.map(c => c.id === clientId ? { ...c, ga4_property_id: updated.ga4_property_id } : c));
      setMsg(`Property ID actualizado ✅`);
    } catch (err: any) { setError(extractError(err)); }
    finally { setSavingGA4(null); setTimeout(() => setMsg(""), 3000); }
  }

  async function handleLoadRealtime() {
    setLoadingRealtime(true); setError("");
    try {
      const data = await getGA4Realtime();
      setRealtime(data);
    } catch (err: any) { setError(extractError(err)); }
    finally { setLoadingRealtime(false); }
  }

  function buildOauthJson() {
    return JSON.stringify({ type: "oauth", ...oauthForm }, null, 2);
  }

  return (
    <div className="space-y-6">
      {/* Credenciales */}
      <div className="card p-6 space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-3">
          <h2 className="font-semibold text-gray-900 dark:text-white">Credenciales GA4</h2>
          {credStatus?.configured && (
            <span className="text-xs bg-green-50 dark:bg-green-900/30 text-green-600 dark:text-green-400 border border-green-200 dark:border-green-800 px-2.5 py-1 rounded-full">
              ✅ Configurado — {credStatus.client_email}
            </span>
          )}
        </div>

        {!credStatus?.configured ? (
          <div className="space-y-4">
            {/* Selector de método */}
            <div className="flex gap-2">
              <button type="button" onClick={() => setCredMode("sa")}
                className={`px-4 py-2 rounded-xl border text-sm font-medium transition ${credMode === "sa" ? "bg-accent text-white border-accent" : "border-gray-200 dark:border-navy-700 text-gray-500 dark:text-gray-400"}`}>
                🔑 Service Account JSON
              </button>
              <button type="button" onClick={() => setCredMode("oauth")}
                className={`px-4 py-2 rounded-xl border text-sm font-medium transition ${credMode === "oauth" ? "bg-accent text-white border-accent" : "border-gray-200 dark:border-navy-700 text-gray-500 dark:text-gray-400"}`}>
                🔐 OAuth Token
              </button>
            </div>

            {credMode === "sa" && (
              <form onSubmit={handleSaveCreds} className="space-y-3">
                <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl p-3 text-xs text-blue-700 dark:text-gray-400 space-y-1">
                  <p className="font-semibold">Pasos:</p>
                  <p>1. Google Cloud → IAM → Service Accounts → descargá el JSON key</p>
                  <p>2. En GA4: Admin → <strong>Property Access Management</strong> → + → ingresá el email del SA → Viewer</p>
                  <p>3. Para &quot;Ver usuarios&quot;: habilitá la <strong>Google Analytics Admin API</strong> en el proyecto y dale rol <strong>Administrador</strong> al SA</p>
                  <p className="text-yellow-600 dark:text-yellow-400">⚠️ Si GA4 rechaza el email, usá la opción OAuth Token.</p>
                </div>
                <textarea className="field h-36 font-mono text-xs"
                  placeholder={'{\n  "type": "service_account",\n  "project_id": "...",\n  ...\n}'}
                  value={credJson} onChange={e => setCredJson(e.target.value)} required />
                {error && <p className="text-red-500 text-sm">{error}</p>}
                {msg && <p className="text-green-500 text-sm">{msg}</p>}
                <button type="submit" disabled={savingCreds} className="btn-primary">{savingCreds ? "Guardando..." : "Guardar credenciales"}</button>
              </form>
            )}

            {credMode === "oauth" && (
              <form onSubmit={async (e) => { await handleSaveCreds(e, buildOauthJson()); }} className="space-y-3">
                <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl p-3 text-xs text-blue-700 dark:text-gray-400 space-y-1">
                  <p className="font-semibold">Cómo obtener el Refresh Token (una sola vez):</p>
                  <p>1. Cloud Console → APIs & Services → Credentials → Create OAuth 2.0 Client ID (Desktop app)</p>
                  <p>2. Entrá a <strong>OAuth 2.0 Playground</strong> → Settings → usá tus credenciales</p>
                  <p>3. Scope: <span className="font-mono">https://www.googleapis.com/auth/analytics.readonly</span> (y para &quot;Ver usuarios&quot;: <span className="font-mono">https://www.googleapis.com/auth/analytics.manage.users.readonly</span>)</p>
                  <p>4. Authorize → Exchange code → copiás el <strong>Refresh Token</strong></p>
                  <p className="text-green-600 dark:text-green-400">✅ Esta opción funciona con cualquier cuenta que tenga acceso a GA4.</p>
                </div>
                <div className="grid grid-cols-1 gap-3">
                  <div>
                    <label className="field-label">Client ID</label>
                    <input className="field font-mono text-xs" placeholder="xxxxx.apps.googleusercontent.com"
                      value={oauthForm.client_id} onChange={e => setOauthForm({ ...oauthForm, client_id: e.target.value })} required />
                  </div>
                  <div>
                    <label className="field-label">Client Secret</label>
                    <input className="field font-mono text-xs" type="password" placeholder="GOCSPX-..."
                      value={oauthForm.client_secret} onChange={e => setOauthForm({ ...oauthForm, client_secret: e.target.value })} required />
                  </div>
                  <div>
                    <label className="field-label">Refresh Token</label>
                    <input className="field font-mono text-xs" placeholder="1//0g..."
                      value={oauthForm.refresh_token} onChange={e => setOauthForm({ ...oauthForm, refresh_token: e.target.value })} required />
                  </div>
                </div>
                {error && <p className="text-red-500 text-sm">{error}</p>}
                {msg && <p className="text-green-500 text-sm">{msg}</p>}
                <button type="submit" disabled={savingCreds} className="btn-primary">{savingCreds ? "Guardando..." : "Guardar credenciales"}</button>
              </form>
            )}
          </div>
        ) : (
          <div className="flex gap-3">
            <button onClick={handleLoadRealtime} disabled={loadingRealtime} className="btn-primary">
              {loadingRealtime ? "Cargando..." : "🔄 Actualizar datos en tiempo real"}
            </button>
            <button onClick={handleDeleteCreds}
              className="px-5 py-2.5 rounded-xl border border-red-200 dark:border-red-800 text-sm font-semibold text-red-500 hover:bg-red-50 dark:hover:bg-red-900/20 transition">
              Eliminar credenciales
            </button>
          </div>
        )}
      </div>

      {/* Property IDs por cliente */}
      <div className="card p-6 space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-3">
          <h2 className="font-semibold text-gray-900 dark:text-white">GA4 Property ID por cliente</h2>
          {credStatus?.configured && (
            <button onClick={handleExportAllAccess} disabled={exportingAll}
              className="px-3 py-2 rounded-xl border border-gray-200 dark:border-navy-700 text-xs font-semibold text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-navy-700 transition">
              {exportingAll ? "Exportando..." : "⬇️ Exportar usuarios de todos (CSV)"}
            </button>
          )}
        </div>
        <p className="text-sm text-gray-500 dark:text-gray-400">Formato: <span className="font-mono bg-gray-100 dark:bg-navy-700 px-1 rounded">properties/123456789</span> — lo encontrás en GA4 → Admin → Property Settings.</p>
        {error && <p className="text-red-500 text-sm">{error}</p>}
        {msg && <p className="text-green-500 text-sm">{msg}</p>}
        <div className="space-y-3">
          {clients.map(c => {
            const rt = realtime.find(r => r.client_id === c.id);
            return (
              <div key={c.id} className="space-y-2">
                <div className="flex items-center gap-3 flex-wrap">
                  <div className="w-40 flex-shrink-0">
                    <p className="text-gray-900 dark:text-white font-medium text-sm truncate">{c.name}</p>
                    <p className="text-gray-400 text-xs">{c.country.name}</p>
                  </div>
                  <input className="field flex-1 min-w-0 font-mono text-sm" placeholder="properties/123456789 o solo 123456789"
                    value={editingGA4[c.id] ?? ""} onChange={e => setEditingGA4({ ...editingGA4, [c.id]: e.target.value })} />
                  <button onClick={() => handleSavePropertyId(c.id)} disabled={savingGA4 === c.id}
                    className="btn-primary flex-shrink-0 text-xs py-2 px-3">
                    {savingGA4 === c.id ? "..." : "Guardar"}
                  </button>
                  <button onClick={() => setAccessClient(c)}
                    disabled={!credStatus?.configured || !c.ga4_property_id}
                    title={!c.ga4_property_id ? "Guardá primero el Property ID" : "Quién tiene acceso a esta property y con qué rol"}
                    className="flex-shrink-0 text-xs py-2 px-3 rounded-xl border border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-navy-700 transition disabled:opacity-40 disabled:cursor-not-allowed">
                    👥 Ver usuarios
                  </button>
                </div>
                {/* Resultado de GA4 */}
                {rt && rt.active_users >= 0 && (
                  <div className="ml-44 bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800 rounded-xl px-4 py-3 space-y-2">
                    <div className="flex items-center gap-4 flex-wrap">
                      <span className="text-blue-600 dark:text-blue-400 font-bold">👥 {rt.active_users} usuarios activos ahora</span>
                      <span className="text-gray-400 text-xs">📄 {rt.page_views} page views</span>
                    </div>
                    {Object.values(rt.traffic_sources ?? {}).some(v => v > 0) && (
                      <div className="flex items-center gap-2 flex-wrap">
                        {rt.traffic_sources.paid > 0 && <span className="text-xs font-semibold px-2 py-0.5 rounded-full bg-orange-100 dark:bg-orange-900/30 text-orange-600 dark:text-orange-400">💰 pago: {rt.traffic_sources.paid}</span>}
                        {rt.traffic_sources.organic > 0 && <span className="text-xs px-2 py-0.5 rounded-full bg-green-100 dark:bg-green-900/30 text-green-600 dark:text-green-400">🔍 orgánico: {rt.traffic_sources.organic}</span>}
                        {rt.traffic_sources.direct > 0 && <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 dark:bg-navy-700 text-gray-500 dark:text-gray-400">🔗 directo: {rt.traffic_sources.direct}</span>}
                        {rt.traffic_sources.other > 0 && <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 dark:bg-navy-700 text-gray-500 dark:text-gray-400">↗ otros: {rt.traffic_sources.other}</span>}
                      </div>
                    )}
                  </div>
                )}
                {rt && rt.active_users < 0 && (
                  <div className="ml-44 bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-xl px-4 py-3">
                    <p className="text-red-600 dark:text-red-400 text-sm font-medium">❌ Error GA4</p>
                    <p className="text-red-500 text-xs mt-1">{rt.error ?? "Error desconocido"}</p>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
      {accessClient && <GA4AccessModal client={accessClient} onClose={() => setAccessClient(null)} />}
    </div>
  );
}

// ─── Cloudflare ──────────────────────────────────────────────────────────────

const CF_KIND_LABEL: Record<string, string> = {
  ai_crawler: "Crawler IA", search: "Buscador", preview: "Vista previa", script: "Script", datacenter: "Datacenter", bot: "Bot",
};

function slug(s: string) {
  return s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]/g, "");
}

// Suggest a zone from the client name: "Catálogo - Tienda Macro" or "Macro" → tiendamacro.com.ar.
// Only an unambiguous match is suggested; the admin still has to confirm it.
function suggestZone(clientName: string, zones: CloudflareZone[]): string | null {
  const name = slug(clientName);
  const hits = zones.filter(z => {
    const label = slug(z.name.split(".")[0]);
    return label === name || label === `tienda${name}` || (label.length >= 5 && name.includes(label));
  });
  const names = Array.from(new Set(hits.map(z => z.name.split(".")[0])));
  if (names.length !== 1) return null;
  // Same label on several TLDs (tiendabrubank.com / .com.ar): prefer the country one
  return (hits.find(z => z.name.endsWith(".ar")) ?? hits[0]).name;
}

function CloudflareTab() {
  const { user } = useAuth();
  const [status, setStatus] = useState<CloudflareCredentialsStatus | null>(null);
  const [form, setForm] = useState({ account_id: "", api_token: "" });
  const [zones, setZones] = useState<CloudflareZone[]>([]);
  const [clients, setClients] = useState<Client[]>([]);
  const [hosts, setHosts] = useState<Record<number, string>>({});
  const [apiHosts, setApiHosts] = useState<Record<number, string>>({});
  const [saving, setSaving] = useState<number | "creds" | null>(null);
  const [traffic, setTraffic] = useState<Record<number, CloudflareTraffic | string>>({});
  const [error, setError] = useState("");
  const [msg, setMsg] = useState("");

  function loadClients() {
    getClients().then(cs => {
      setClients(cs);
      const map: Record<number, string> = {};
      const api: Record<number, string> = {};
      cs.forEach(c => { map[c.id] = c.site_host ?? ""; api[c.id] = (c.api_hosts ?? []).join(", "); });
      setHosts(map); setApiHosts(api);
    });
  }

  useEffect(() => {
    getCloudflareStatus().then(s => {
      setStatus(s);
      if (s.configured) getCloudflareZones().then(setZones).catch(err => setError(extractError(err)));
    }).catch(() => setStatus({ configured: false }));
    loadClients();
  }, []);

  function flash(text: string) { setMsg(text); setTimeout(() => setMsg(""), 3000); }

  async function handleSaveCreds(e: React.FormEvent) {
    e.preventDefault(); setError(""); setSaving("creds");
    try {
      await saveCloudflareCredentials(form.account_id, form.api_token);
      const s = await getCloudflareStatus();
      setStatus(s); setForm({ account_id: "", api_token: "" });
      setZones(await getCloudflareZones());
      flash("Credenciales guardadas ✅");
    } catch (err: any) { setError(extractError(err)); }
    finally { setSaving(null); }
  }

  async function handleDeleteCreds() {
    if (!confirm("¿Eliminar las credenciales de Cloudflare?")) return;
    await deleteCloudflareCredentials();
    setStatus({ configured: false }); setZones([]); setTraffic({});
  }

  async function handleSaveHost(clientId: number, value?: string) {
    setSaving(clientId); setError("");
    try {
      const host = (value ?? hosts[clientId] ?? "").trim() || null;
      const extra = (apiHosts[clientId] ?? "").split(/[\s,;]+/).filter(Boolean);
      const updated = await updateClient(clientId, { site_host: host, api_hosts: extra });
      setHosts(h => ({ ...h, [clientId]: updated.site_host ?? "" }));
      setApiHosts(h => ({ ...h, [clientId]: (updated.api_hosts ?? []).join(", ") }));
      setClients(cs => cs.map(c => c.id === clientId ? updated : c));
      flash("Dominio actualizado ✅");
    } catch (err: any) { setError(extractError(err)); }
    finally { setSaving(null); }
  }

  async function handleTest(clientId: number) {
    setTraffic(t => ({ ...t, [clientId]: "loading" }));
    try {
      const data = await getCloudflareTraffic(clientId);
      setTraffic(t => ({ ...t, [clientId]: data }));
    } catch (err: any) { setTraffic(t => ({ ...t, [clientId]: extractError(err) })); }
  }

  return (
    <div className="space-y-6">
      <div className="card p-6 space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-3">
          <h2 className="font-semibold text-gray-900 dark:text-white">Credenciales Cloudflare</h2>
          {status?.configured && (
            <span className="text-xs bg-green-50 dark:bg-green-900/30 text-green-600 dark:text-green-400 border border-green-200 dark:border-green-800 px-2.5 py-1 rounded-full">
              ✅ Configurado — cuenta {status.account_id?.slice(0, 8)}… · {zones.length} zonas
            </span>
          )}
        </div>

        {!status?.configured ? (
          <form onSubmit={handleSaveCreds} className="space-y-3">
            <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl p-3 text-xs text-blue-700 dark:text-gray-400 space-y-1">
              <p>1. Cloudflare → Manage Account → Account API Tokens → Create Token</p>
              <p>2. Permisos de solo lectura: <strong>Account Analytics: Read</strong> y <strong>Zone: Read</strong> (+ Analytics: Read) sobre las zonas de las tiendas</p>
              <p>3. El Account ID está en la URL del dashboard o en la home de la cuenta</p>
            </div>
            <div>
              <label className="field-label">Account ID</label>
              <input className="field font-mono text-xs" placeholder="5e72741c…" required
                value={form.account_id} onChange={e => setForm({ ...form, account_id: e.target.value })} />
            </div>
            <div>
              <label className="field-label">API Token</label>
              <input className="field font-mono text-xs" type="password" placeholder="cfat_…" required autoComplete="off"
                value={form.api_token} onChange={e => setForm({ ...form, api_token: e.target.value })} />
            </div>
            {error && <p className="text-red-500 text-sm">{error}</p>}
            {msg && <p className="text-green-500 text-sm">{msg}</p>}
            <button type="submit" disabled={saving === "creds"} className="btn-primary">
              {saving === "creds" ? "Verificando..." : "Verificar y guardar"}
            </button>
          </form>
        ) : (
          <button onClick={handleDeleteCreds}
            className="px-5 py-2.5 rounded-xl border border-red-200 dark:border-red-800 text-sm font-semibold text-red-500 hover:bg-red-50 dark:hover:bg-red-900/20 transition">
            Eliminar credenciales
          </button>
        )}
      </div>

      <div className="card p-6 space-y-4">
        <h2 className="font-semibold text-gray-900 dark:text-white">Dominio por cliente</h2>
        <p className="text-sm text-gray-500 dark:text-gray-400">
          El dominio de la tienda (ej. <span className="font-mono bg-gray-100 dark:bg-navy-700 px-1 rounded">tiendamacro.com.ar</span>).
          Si es el dominio de la zona se mira toda la zona; si es un subdominio, solo ese host.
          En <strong>Hosts de API</strong> sumá los hosts donde los integradores llaman a la API de esa tienda (ej. <span className="font-mono bg-gray-100 dark:bg-navy-700 px-1 rounded">api-bna.avenida.com</span>), aunque estén en otra zona: el monitor de integradores los mira además del dominio. La landing muestra las IPs de los bots detectados; las IPs de usuarios reales no se muestran nunca.
        </p>
        {status?.configured && error && <p className="text-red-500 text-sm">{error}</p>}
        {status?.configured && msg && <p className="text-green-500 text-sm">{msg}</p>}
        <datalist id="cf-zones">{zones.map(z => <option key={z.id} value={z.name}>{z.plan}</option>)}</datalist>
        <div className="space-y-3">
          {clients.map(c => {
            const suggestion = !c.site_host ? suggestZone(c.name, zones) : null;
            const t = traffic[c.id];
            return (
              <div key={c.id} className="space-y-2">
                <div className="flex items-center gap-3 flex-wrap">
                  <div className="w-40 flex-shrink-0">
                    <p className="text-gray-900 dark:text-white font-medium text-sm truncate">{c.name}</p>
                    <p className="text-gray-400 text-xs">{c.country.name}</p>
                  </div>
                  <input className="field flex-1 min-w-0 font-mono text-sm" list="cf-zones" placeholder="dominio.com.ar"
                    value={hosts[c.id] ?? ""} onChange={e => setHosts({ ...hosts, [c.id]: e.target.value })} />
                  <button onClick={() => handleSaveHost(c.id)} disabled={saving === c.id}
                    className="btn-primary flex-shrink-0 text-xs py-2 px-3">
                    {saving === c.id ? "..." : "Guardar"}
                  </button>
                  {status?.configured && c.site_host && (
                    <button onClick={() => handleTest(c.id)} disabled={t === "loading"}
                      className="flex-shrink-0 text-xs py-2 px-3 rounded-xl border border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-navy-700 transition">
                      {t === "loading" ? "Consultando..." : "Ver bots"}
                    </button>
                  )}
                </div>
                <div className="ml-44 flex items-center gap-2">
                  <label htmlFor={`api-hosts-${c.id}`} className="text-xs text-gray-500 dark:text-gray-400 whitespace-nowrap">Hosts de API</label>
                  <input id={`api-hosts-${c.id}`} className="field flex-1 min-w-0 font-mono text-xs py-1.5" list="cf-zones"
                    placeholder="api-tienda.otrodominio.com (opcional, separá con coma)"
                    value={apiHosts[c.id] ?? ""} onChange={e => setApiHosts({ ...apiHosts, [c.id]: e.target.value })}
                    onKeyDown={e => { if (e.key === "Enter") handleSaveHost(c.id); }} />
                </div>
                {suggestion && (
                  <p className="ml-44 text-xs text-gray-500 dark:text-gray-400">
                    Sugerido: <span className="font-mono">{suggestion}</span>{" "}
                    <button onClick={() => handleSaveHost(c.id, suggestion)} className="text-accent font-semibold hover:underline">Usar</button>
                  </p>
                )}
                {typeof t === "string" && t !== "loading" && (
                  <p className="ml-44 text-xs text-red-500">{t}</p>
                )}
                {t && typeof t === "object" && (
                  <div className="ml-44 bg-gray-50 dark:bg-navy-700/50 border border-gray-200 dark:border-navy-700 rounded-xl px-4 py-3 space-y-2">
                    <p className="text-sm text-gray-700 dark:text-gray-300">
                      <strong>{t.requests.toLocaleString("es-AR")}</strong> requests en {t.window_minutes} min ·{" "}
                      <strong>{Math.round(t.bot_share * 100)}%</strong> bots identificados · zona {t.zone}
                      {!t.has_asn && <span className="text-gray-400"> · plan sin datos de ASN</span>}
                    </p>
                    {t.top_ips.length > 0 ? (
                      <table className="w-full text-xs">
                        <tbody>
                          {t.top_ips.map(ip => (
                            <tr key={ip.ip} className="border-t border-gray-200 dark:border-navy-700">
                              <td className="py-1 pr-3 font-mono text-gray-900 dark:text-white">{ip.ip}</td>
                              <td className="py-1 pr-3 text-gray-600 dark:text-gray-300">{ip.label}</td>
                              <td className="py-1 pr-3 text-gray-400">{CF_KIND_LABEL[ip.kind]} · {ip.country}{ip.asn ? ` · ${ip.asn}` : ""}</td>
                              <td className="py-1 text-right tabular-nums font-semibold text-gray-900 dark:text-white">{ip.requests.toLocaleString("es-AR")}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : (
                      <p className="text-xs text-gray-500">No se detectaron bots entre las IPs con más tráfico.</p>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {status?.configured && user?.role === "admin" && (
        <a href="/security" className="block rounded-xl border border-gray-200 dark:border-navy-700 px-5 py-3 text-sm text-gray-600 dark:text-gray-300 hover:border-accent transition">
          🛡️ Anomalías, incidentes y postura de estas URLs en <span className="text-accent font-medium">Seguridad →</span>
        </a>
      )}
      {status?.configured && user?.role === "admin" && <EndpointSecurity />}
    </div>
  );
}

// ─── Repositories ─────────────────────────────────────────────────────────────

function RepositoriesTab() {
  const [repos, setRepos] = useState<Repository[]>([]);
  const [clients, setClients] = useState<Client[]>([]);
  const [loading, setLoading] = useState(true);
  const [newName, setNewName] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [addingClient, setAddingClient] = useState<Record<number, string>>({});

  async function load() {
    setLoading(true);
    try {
      const [rs, cs] = await Promise.all([getRepositories(), getClients()]);
      setRepos(rs); setClients(cs);
    } finally { setLoading(false); }
  }
  useEffect(() => { load(); }, []);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault(); setError(""); setSaving(true);
    try { await createRepository(newName); setNewName(""); load(); }
    catch (err: any) { setError(extractError(err)); }
    finally { setSaving(false); }
  }

  async function handleDelete(id: number, name: string) {
    if (!confirm(`¿Eliminar repositorio "${name}"?`)) return;
    try { await deleteRepository(id); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  async function handleAddClient(repoId: number) {
    const clientId = Number(addingClient[repoId]);
    if (!clientId) return;
    try { await addClientToRepository(repoId, clientId); setAddingClient(a => ({ ...a, [repoId]: "" })); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  async function handleRemoveClient(repoId: number, clientId: number, clientName: string) {
    if (!confirm(`¿Desvincular "${clientName}" de este repositorio?`)) return;
    try { await removeClientFromRepository(repoId, clientId); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  return (
    <div className="space-y-6">
      <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl px-4 py-3 text-sm text-blue-700 dark:text-gray-400">
        Los clientes que comparten repositorio heredan el status más restrictivo entre todos. Si uno tiene una promo activa, los demás también quedan bloqueados/restringidos.
      </div>

      <form onSubmit={handleCreate} className="card p-6 space-y-4">
        <h2 className="font-semibold text-gray-900 dark:text-white">Nuevo repositorio</h2>
        <div className="flex gap-3">
          <input className="field flex-1" required placeholder="mi-repo / monorepo-banco" value={newName}
            onChange={e => setNewName(e.target.value)} />
          <button type="submit" disabled={saving} className="btn-primary flex-shrink-0">
            {saving ? "Guardando..." : "+ Crear"}
          </button>
        </div>
        {error && <p className="text-red-500 text-sm">{error}</p>}
      </form>

      <div className="space-y-4">
        {loading && <p className="text-gray-400 text-sm">Cargando...</p>}
        {repos.map(repo => {
          const linkedIds = new Set(repo.clients.map(c => c.id));
          const available = clients.filter(c => !linkedIds.has(c.id));
          return (
            <div key={repo.id} className="card p-5 space-y-4">
              <div className="flex items-center justify-between">
                <h3 className="font-semibold text-gray-900 dark:text-white font-mono">{repo.name}</h3>
                <button onClick={() => handleDelete(repo.id, repo.name)}
                  className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-xl px-2">×</button>
              </div>

              {repo.clients.length > 0 ? (
                <div className="flex flex-wrap gap-2">
                  {repo.clients.map(c => (
                    <span key={c.id} className="flex items-center gap-1.5 bg-gray-100 dark:bg-navy-700 text-gray-800 dark:text-gray-200 text-sm px-3 py-1 rounded-full">
                      {c.name}
                      <button onClick={() => handleRemoveClient(repo.id, c.id, c.name)}
                        className="text-gray-400 hover:text-red-500 transition leading-none">×</button>
                    </span>
                  ))}
                </div>
              ) : (
                <p className="text-gray-400 text-sm italic">Sin clientes vinculados</p>
              )}

              {available.length > 0 && (
                <div className="flex gap-2">
                  <select className="field flex-1" value={addingClient[repo.id] ?? ""}
                    onChange={e => setAddingClient(a => ({ ...a, [repo.id]: e.target.value }))}>
                    <option value="">Agregar cliente...</option>
                    {available.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                  <button onClick={() => handleAddClient(repo.id)} disabled={!addingClient[repo.id]}
                    className="btn-primary flex-shrink-0 disabled:opacity-50">Vincular</button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ─── Teams ────────────────────────────────────────────────────────────────────

const DAY_LABELS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"];

type SlotDraft = { time: string; message_ok: string; message_blocked: string };

function TeamsTab() {
  const [teams, setTeams] = useState<Team[]>([]);
  const [loading, setLoading] = useState(true);
  const [newName, setNewName] = useState("");
  const [newDays, setNewDays] = useState<number[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  // Per-team state
  const [channelForms, setChannelForms] = useState<Record<number, { webhook_url: string; label: string }>>({});
  const [slotDrafts, setSlotDrafts] = useState<Record<number, Record<number, SlotDraft>>>({});
  const [savingSlots, setSavingSlots] = useState<Record<number, boolean>>({});
  const [testingSlot, setTestingSlot] = useState<Record<number, boolean>>({});
  const [addingSlot, setAddingSlot] = useState<Record<number, boolean>>({});
  const [slotMsg, setSlotMsg] = useState<Record<number, string>>({});
  const [editDays, setEditDays] = useState<Record<number, number[]>>({});
  const [savingDays, setSavingDays] = useState<Record<number, boolean>>({});

  async function load() {
    setLoading(true);
    try {
      const ts = await getTeams();
      setTeams(ts);
      const drafts: Record<number, Record<number, SlotDraft>> = {};
      const days: Record<number, number[]> = {};
      ts.forEach(t => {
        drafts[t.id] = {};
        t.slots.forEach(s => {
          drafts[t.id][s.id] = { time: s.time ?? "", message_ok: s.message_ok ?? "", message_blocked: s.message_blocked ?? "" };
        });
        days[t.id] = [...t.deploy_days];
      });
      setSlotDrafts(drafts);
      setEditDays(days);
    } finally { setLoading(false); }
  }
  useEffect(() => { load(); }, []);

  function toggleNewDay(d: number) {
    setNewDays(prev => prev.includes(d) ? prev.filter(x => x !== d) : [...prev, d].sort((a, b) => a - b));
  }

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault(); setError(""); setSaving(true);
    try { await createTeam({ name: newName, deploy_days: newDays }); setNewName(""); setNewDays([]); load(); }
    catch (err: any) { setError(extractError(err)); }
    finally { setSaving(false); }
  }

  async function handleDeleteTeam(id: number, name: string) {
    if (!confirm(`¿Eliminar equipo "${name}"?`)) return;
    try { await deleteTeam(id); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  async function handleSaveDays(team: Team) {
    setSavingDays(d => ({ ...d, [team.id]: true }));
    try { await updateTeam(team.id, { deploy_days: editDays[team.id] ?? [] }); load(); }
    catch (err: any) { alert(extractError(err)); }
    finally { setSavingDays(d => ({ ...d, [team.id]: false })); }
  }

  async function handleAddChannel(teamId: number) {
    const form = channelForms[teamId];
    if (!form?.webhook_url) return;
    try {
      await addTeamChannel(teamId, { webhook_url: form.webhook_url, label: form.label || undefined });
      setChannelForms(f => ({ ...f, [teamId]: { webhook_url: "", label: "" } }));
      load();
    } catch (err: any) { alert(extractError(err)); }
  }

  async function handleRemoveChannel(teamId: number, channelId: number, label: string) {
    if (!confirm(`¿Eliminar canal "${label || "sin nombre"}"?`)) return;
    try { await removeTeamChannel(teamId, channelId); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  async function handleAddSlot(teamId: number) {
    setAddingSlot(a => ({ ...a, [teamId]: true }));
    try { await addTeamSlot(teamId, {}); load(); }
    catch (err: any) { alert(extractError(err)); }
    finally { setAddingSlot(a => ({ ...a, [teamId]: false })); }
  }

  async function handleDeleteSlot(teamId: number, slotId: number, slotsCount: number) {
    if (slotsCount <= 1) return;
    if (!confirm("¿Eliminar este horario?")) return;
    try { await deleteTeamSlot(teamId, slotId); load(); }
    catch (err: any) { alert(extractError(err)); }
  }

  async function handleSaveSlot(teamId: number, slotId: number) {
    const draft = slotDrafts[teamId]?.[slotId] ?? { time: "", message_ok: "", message_blocked: "" };
    setSavingSlots(s => ({ ...s, [slotId]: true }));
    try {
      await updateTeamSlot(teamId, slotId, {
        time: draft.time || null,
        message_ok: draft.message_ok || null,
        message_blocked: draft.message_blocked || null,
      });
      setSlotMsg(m => ({ ...m, [teamId]: "Guardado ✅" }));
      setTimeout(() => setSlotMsg(m => ({ ...m, [teamId]: "" })), 2500);
      load();
    } catch (err: any) { alert(extractError(err)); }
    finally { setSavingSlots(s => ({ ...s, [slotId]: false })); }
  }

  async function handleTestSlot(teamId: number, slotId: number) {
    setTestingSlot(t => ({ ...t, [slotId]: true }));
    try {
      await testTeamNotify(teamId, slotId);
      setSlotMsg(m => ({ ...m, [teamId]: "Enviado ✅" }));
      setTimeout(() => setSlotMsg(m => ({ ...m, [teamId]: "" })), 2500);
    } catch (err: any) { alert(extractError(err)); }
    finally { setTestingSlot(t => ({ ...t, [slotId]: false })); }
  }

  function setDraft(teamId: number, slotId: number, patch: Partial<SlotDraft>) {
    setSlotDrafts(d => ({
      ...d,
      [teamId]: { ...d[teamId], [slotId]: { ...(d[teamId]?.[slotId] ?? { time: "", message_ok: "", message_blocked: "" }), ...patch } },
    }));
  }

  return (
    <div className="space-y-6">
      <div className="bg-blue-50 dark:bg-navy-700/50 border border-blue-200 dark:border-navy-700 rounded-xl px-4 py-3 text-sm text-blue-700 dark:text-gray-400">
        Cada equipo define sus días de deploy y puede notificar a múltiples canales de Google Chat. Las notificaciones solo se envían en los días habilitados. Podés configurar mensajes distintos para cuando el deploy esté libre o bloqueado.
      </div>

      {/* Crear equipo */}
      <form onSubmit={handleCreate} className="card p-6 space-y-4">
        <h2 className="font-semibold text-gray-900 dark:text-white">Nuevo equipo</h2>
        <div className="flex gap-3">
          <input className="field flex-1" required placeholder="🐋 Orcas, 🐆 Coyotes…" value={newName}
            onChange={e => setNewName(e.target.value)} />
          <button type="submit" disabled={saving} className="btn-primary flex-shrink-0">
            {saving ? "Guardando..." : "+ Crear"}
          </button>
        </div>
        <div>
          <p className="field-label mb-2">Días de deploy</p>
          <div className="flex gap-2 flex-wrap">
            {DAY_LABELS.map((label, i) => (
              <button key={i} type="button" onClick={() => toggleNewDay(i)}
                className={`px-3 py-1.5 rounded-lg text-sm font-medium border transition ${
                  newDays.includes(i) ? "bg-accent text-white border-accent" : "border-gray-200 dark:border-navy-700 text-gray-500 dark:text-gray-400 hover:border-accent"
                }`}>{label}</button>
            ))}
          </div>
        </div>
        {error && <p className="text-red-500 text-sm">{error}</p>}
      </form>

      {/* Lista de equipos */}
      <div className="space-y-6">
        {loading && <p className="text-gray-400 text-sm">Cargando...</p>}
        {teams.map(team => (
          <div key={team.id} className="card p-6 space-y-6">

            {/* Header */}
            <div className="flex items-start justify-between gap-4">
              <div>
                <h3 className="text-lg font-bold text-gray-900 dark:text-white">{team.name}</h3>
                <div className="flex gap-1.5 mt-2 flex-wrap">
                  {team.deploy_days.length === 0
                    ? <span className="text-gray-400 text-xs italic">Sin días configurados</span>
                    : team.deploy_days.map(d => (
                        <span key={d} className="bg-accent/10 text-accent text-xs font-semibold px-2.5 py-1 rounded-full">{DAY_LABELS[d]}</span>
                      ))}
                </div>
              </div>
              <button onClick={() => handleDeleteTeam(team.id, team.name)}
                className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-xl flex-shrink-0 px-1">×</button>
            </div>

            {/* Días de deploy */}
            <div className="space-y-2">
              <p className="text-sm font-medium text-gray-700 dark:text-gray-300">Días de deploy</p>
              <div className="flex gap-2 flex-wrap items-center">
                {DAY_LABELS.map((label, i) => (
                  <button key={i} type="button"
                    onClick={() => setEditDays(d => {
                      const cur = d[team.id] ?? [];
                      return { ...d, [team.id]: cur.includes(i) ? cur.filter(x => x !== i) : [...cur, i].sort((a,b) => a-b) };
                    })}
                    className={`px-3 py-1.5 rounded-lg text-sm font-medium border transition ${
                      (editDays[team.id] ?? []).includes(i) ? "bg-accent text-white border-accent" : "border-gray-200 dark:border-navy-700 text-gray-500 dark:text-gray-400 hover:border-accent"
                    }`}>{label}</button>
                ))}
                <button onClick={() => handleSaveDays(team)} disabled={savingDays[team.id]}
                  className="btn-primary text-xs py-1.5 px-3">{savingDays[team.id] ? "..." : "Guardar"}</button>
              </div>
            </div>

            {/* Canales */}
            <div className="space-y-3">
              <p className="text-sm font-medium text-gray-700 dark:text-gray-300">Canales de Google Chat</p>
              {team.channels.length > 0 ? (
                <div className="space-y-2">
                  {team.channels.map(ch => (
                    <div key={ch.id} className="flex items-center gap-3 bg-gray-50 dark:bg-navy-800 rounded-xl px-4 py-2.5">
                      <div className="flex-1 min-w-0">
                        <p className="text-sm font-medium text-gray-900 dark:text-white truncate">{ch.label || "Canal sin nombre"}</p>
                        <p className="text-xs text-gray-400 truncate font-mono">{ch.webhook_url}</p>
                      </div>
                      <button onClick={() => handleRemoveChannel(team.id, ch.id, ch.label ?? "")}
                        className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-lg flex-shrink-0">×</button>
                    </div>
                  ))}
                </div>
              ) : <p className="text-gray-400 text-sm italic">Sin canales configurados</p>}
              <div className="flex gap-2">
                <input className="field flex-1" placeholder="Nombre del canal"
                  value={channelForms[team.id]?.label ?? ""}
                  onChange={e => setChannelForms(f => ({ ...f, [team.id]: { ...f[team.id], label: e.target.value, webhook_url: f[team.id]?.webhook_url ?? "" } }))} />
                <input className="field flex-1 font-mono text-xs" placeholder="https://chat.googleapis.com/v1/spaces/..."
                  value={channelForms[team.id]?.webhook_url ?? ""}
                  onChange={e => setChannelForms(f => ({ ...f, [team.id]: { ...f[team.id], webhook_url: e.target.value, label: f[team.id]?.label ?? "" } }))} />
                <button onClick={() => handleAddChannel(team.id)} disabled={!channelForms[team.id]?.webhook_url}
                  className="btn-primary flex-shrink-0 disabled:opacity-50">+ Canal</button>
              </div>
            </div>

            {/* Horarios de notificación */}
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <p className="text-sm font-medium text-gray-700 dark:text-gray-300">Horarios de notificación (UTC)</p>
                {slotMsg[team.id] && <span className="text-green-500 text-sm">{slotMsg[team.id]}</span>}
              </div>

              <div className="space-y-4">
                {team.slots.map(slot => {
                  const draft = slotDrafts[team.id]?.[slot.id] ?? { time: "", message_ok: "", message_blocked: "" };
                  return (
                    <div key={slot.id} className="bg-gray-50 dark:bg-navy-800 rounded-xl p-4 space-y-3">

                      {/* Hora + acciones */}
                      <div className="flex items-center gap-3 flex-wrap">
                        <input type="time" className="field w-36"
                          value={draft.time}
                          onChange={e => setDraft(team.id, slot.id, { time: e.target.value })} />
                        <div className="flex gap-2 ml-auto">
                          <button onClick={() => handleTestSlot(team.id, slot.id)}
                            disabled={testingSlot[slot.id] || (!draft.message_ok && !draft.message_blocked) || !team.channels.length}
                            className="px-3 py-1.5 rounded-lg border border-gray-200 dark:border-navy-700 text-xs font-medium text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-navy-700 transition disabled:opacity-40">
                            {testingSlot[slot.id] ? "Enviando..." : "📨 Probar"}
                          </button>
                          <button onClick={() => handleSaveSlot(team.id, slot.id)}
                            disabled={savingSlots[slot.id]}
                            className="btn-primary text-xs py-1.5 px-3">
                            {savingSlots[slot.id] ? "..." : "Guardar"}
                          </button>
                          {team.slots.length > 1 && (
                            <button onClick={() => handleDeleteSlot(team.id, slot.id, team.slots.length)}
                              className="text-gray-300 dark:text-gray-600 hover:text-red-500 transition text-lg px-1">×</button>
                          )}
                        </div>
                      </div>

                      {/* Mensajes */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <div>
                          <label className="field-label text-green-600 dark:text-green-400">✅ Mensaje si deploy LIBRE</label>
                          <textarea className="field w-full h-24 text-sm resize-none"
                            placeholder={"🐋 ¡Buen día! Somos las Orcas y estamos listos para deployar hoy 🚀"}
                            value={draft.message_ok}
                            onChange={e => setDraft(team.id, slot.id, { message_ok: e.target.value })} />
                        </div>
                        <div>
                          <label className="field-label text-red-500 dark:text-red-400">🔴 Mensaje si deploy BLOQUEADO</label>
                          <textarea className="field w-full h-24 text-sm resize-none"
                            placeholder={"🚫 Ojo Orcas, hoy hay promo activa. No deployamos nada sin avisar primero."}
                            value={draft.message_blocked}
                            onChange={e => setDraft(team.id, slot.id, { message_blocked: e.target.value })} />
                        </div>
                      </div>

                    </div>
                  );
                })}
              </div>

              <button onClick={() => handleAddSlot(team.id)} disabled={addingSlot[team.id]}
                className="px-4 py-2 rounded-xl border border-dashed border-gray-300 dark:border-navy-600 text-sm text-gray-500 dark:text-gray-400 hover:border-accent hover:text-accent transition disabled:opacity-50">
                {addingSlot[team.id] ? "Agregando..." : "+ Agregar horario"}
              </button>
            </div>

          </div>
        ))}
      </div>
    </div>
  );
}

// ─── Page ─────────────────────────────────────────────────────────────────────

const TABS: { id: Tab; label: string }[] = [
  { id: "countries",     label: "🌎 Países" },
  { id: "clients",       label: "🏦 Clientes" },
  { id: "rules",         label: "⚙️ Reglas" },
  { id: "notifications", label: "💬 Notificaciones" },
  { id: "ga4",           label: "📊 GA4" },
  { id: "cloudflare",    label: "☁️ Cloudflare" },
  { id: "repositories",  label: "🗂 Repositorios" },
  { id: "teams",         label: "👥 Equipos" },
  { id: "integrators",   label: "🔌 Integradores" },
  { id: "apikeys",       label: "🔑 API Keys" },
];

export default function AdminPage() {
  const { user } = useAuth();
  const [tab, setTab] = useState<Tab>("countries");

  return (
    <AuthGuard allowedRoles={["admin", "reader"]} wide>
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl font-bold text-gray-900 dark:text-white mb-1">Administración</h1>
          <p className="text-gray-500 dark:text-gray-400 text-sm">Gestión de países, clientes y reglas de deploy</p>
        </div>

        {user?.role !== "admin" && (
          <div className="bg-yellow-50 dark:bg-yellow-900/30 border border-yellow-200 dark:border-yellow-800 rounded-xl px-5 py-4 text-yellow-700 dark:text-yellow-400 text-sm">
            Solo los administradores pueden crear o eliminar registros.
          </div>
        )}

        <div className="flex gap-1 bg-gray-100 dark:bg-navy-800 border border-gray-200 dark:border-navy-700 rounded-xl p-1 overflow-x-auto">
          {TABS.filter(t => t.id !== "apikeys" || user?.role === "admin").map(t => (
            <button key={t.id} onClick={() => setTab(t.id)}
              className={`px-4 py-2 rounded-lg text-sm font-medium transition whitespace-nowrap ${
                tab === t.id ? "bg-accent text-white" : "text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>

        {tab === "countries"     && <CountriesTab />}
        {tab === "clients"       && <ClientsTab />}
        {tab === "rules"         && <RulesTab />}
        {tab === "notifications" && <NotificationsTab />}
        {tab === "ga4"           && <GA4Tab />}
        {tab === "cloudflare"    && <CloudflareTab />}
        {tab === "repositories"  && <RepositoriesTab />}
        {tab === "teams"         && <TeamsTab />}
        {tab === "integrators"   && <IntegratorsAdmin />}
        {tab === "apikeys"       && user?.role === "admin" && <ApiKeysTab />}
      </div>
    </AuthGuard>
  );
}
