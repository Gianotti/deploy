"use client";
import PanicTab, { PanicBanner } from "@/components/security/Panic";
import RedirectsTab from "@/components/security/Redirects";

/**
 * /security (admin only): anomalies on the watched endpoints (checked every 10 min by the backend),
 * incidents, Cloudflare posture per zone, the live endpoint investigator and the config.
 * Payloads include end users' IPs: never reuse these components on /landing or /public.
 */
import { Fragment, createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import AuthGuard from "@/components/AuthGuard";
import EndpointSecurity from "@/components/admin/EndpointSecurity";
import { Sparkline } from "@/components/landing/parts";
import {
  addSecurityAllow, addWatchedEndpoint, getBlockedCountries, type BlockedCountries,
  getFirewallEvents, getFirewallStats, syncFirewall, getSecurityIps, syncSecurityIps, type IpHourRow, type IpRollup, type IpVerdict, type IpsResponse, type FirewallEvent, type FirewallFilters, type FirewallStats, applyPostureRule, deleteSecurityAllow, deleteWatchedEndpoint, extractError,
  getSecurityAllow, getSecurityConfig, getSecurityExposure, runExposureCheck, getSecurityDigestPreview, getSecurityIncidents, getSecurityOffenders, getSecurityOverview,
  getSecurityPosture, getSecurityReportPreview, runSecurityCheck, testSecurityReport, saveSecurityConfig, testSecurityDigest, testSecurityNotify, updateSecurityIncident,
  updateSecurityWatched,
  type AllowType, type SecurityAllowRule, type SecurityAnomaly, type SecurityConfig, type SecurityEndpoint, type SecurityIncident,
  type ExposureCheck, type SecurityExposure,
  type SecurityKind, type SecurityOffender, type SecurityReportPreview, type SecurityOverview, type SecurityScan, type Severity, type ZonePosture,
} from "@/lib/api";

type Tab = "panic" | "redirects" | "anomalies" | "incidents" | "offenders" | "ips" | "firewall" | "geo" | "posture" | "exposure" | "investigate" | "config";
const TABS: { id: Tab; label: string }[] = [
  { id: "anomalies", label: "Anomalías" }, { id: "incidents", label: "Incidentes" }, { id: "offenders", label: "IPs reincidentes" },
  { id: "ips", label: "IPs" },
  { id: "firewall", label: "Firewall / WAF" },
  { id: "geo", label: "Países bloqueados" },
  { id: "posture", label: "Postura" }, { id: "exposure", label: "Exposición" },
  { id: "investigate", label: "Investigar" }, { id: "redirects", label: "↪️ Redirects" }, { id: "config", label: "Configuración" },
  { id: "panic", label: "🚨 Antipánico" },
];
const KIND_LABEL: Record<SecurityKind, string> = { login: "Login", payments: "Pagos", api: "API", public: "Público" };
const KIND_HINT: Record<SecurityKind, string> = {
  login: "Umbral bajo de ráfagas; muchos 4xx = posible prueba de contraseñas.",
  payments: "Sensible: enumeración de IDs y ráfagas moderadas.",
  api: "Llamado por integradores: no alerta por clientes automatizados.",
  public: "Página para personas: alerta si la usan scripts.",
};
const SEV_STYLE: Record<Severity, string> = {
  high: "bg-red-50 text-red-600 border-red-200 dark:bg-red-900/30 dark:text-red-400 dark:border-red-800",
  medium: "bg-orange-50 text-orange-600 border-orange-200 dark:bg-orange-900/30 dark:text-orange-300 dark:border-orange-800",
  low: "bg-yellow-50 text-yellow-700 border-yellow-200 dark:bg-yellow-900/30 dark:text-yellow-400 dark:border-yellow-800",
};
const SEV_LABEL: Record<Severity, string> = { high: "Alta", medium: "Media", low: "Baja" };
const CHECK_STYLE = {
  ok: "text-green-600 dark:text-green-400", warn: "text-orange-500", fail: "text-red-500", unknown: "text-gray-400",
};
const CHECK_ICON = { ok: "✓", warn: "!", fail: "✕", unknown: "?" };
const ANOMALY_KINDS: Record<string, string> = {
  geo: "Países no esperados", tor: "Tor", volume: "Picos de tráfico", enumeration: "Enumeración de IDs", rate: "Ráfagas por IP",
  automation: "Scripts/bots", errors_4xx: "Errores 4xx", errors_5xx: "Errores 5xx", scanner: "Escaneos",
  new_ua: "Clientes nuevos", spoofing: "Suplantación de integrador",
  dns_change: "Cambios de DNS", cert_expiry: "Certificado por vencer", cert_new: "Certificados nuevos",
  exposed_file: "Archivos expuestos", posture: "Postura empeoró", integrator_spike: "Tráfico raro de integrador",
};
const ALLOW_LABEL: Record<AllowType, string> = { ip: "IP", ua: "User-Agent contiene", kind: "Silenciar tipo" };
const WEEKDAYS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"];

/** Shared by every IP list: who is a repeat offender, which IPs are already allowed, and how to allow one. */
const SecCtx = createContext<{ offenders: Map<string, number>; allowed: Set<string>; allow: (ip: string, days: number | null) => Promise<void> }>({
  offenders: new Map(), allowed: new Set(), allow: async () => {},
});

function AllowIpButton({ ip }: { ip: string }) {
  const { allowed, allow } = useContext(SecCtx);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  if (allowed.has(ip)) return <span className="text-[11px] text-green-600 dark:text-green-400">permitida</span>;
  const go = async (days: number | null) => { setBusy(true); try { await allow(ip, days); } finally { setBusy(false); setOpen(false); } };
  return open ? (
    <span className="inline-flex gap-1 text-[11px] whitespace-nowrap">
      <button type="button" disabled={busy} className="text-accent" onClick={() => go(7)}>7 días</button>·
      <button type="button" disabled={busy} className="text-accent" onClick={() => go(30)}>30 días</button>·
      <button type="button" disabled={busy} className="text-accent" onClick={() => go(null)}>siempre</button>·
      <button type="button" className="text-gray-400" onClick={() => setOpen(false)}>✕</button>
    </span>
  ) : (
    <button type="button" className="text-[11px] text-accent whitespace-nowrap" onClick={() => setOpen(true)}
            title="Es tráfico conocido: no tenerla en cuenta en las anomalías">Permitir</button>
  );
}

const n = (v: number) => v.toLocaleString("es-AR");
const pct = (v: number) => `${(v * 100).toLocaleString("es-AR", { maximumFractionDigits: 1 })}%`;
const when = (iso: string) => new Date(iso).toLocaleString("es-AR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

let regionNames: Intl.DisplayNames | null = null;
function countryName(code: string) {
  if (code === "T1") return "Tor";
  if (!code || code === "XX") return "Desconocido";
  try {
    regionNames ??= new Intl.DisplayNames(["es"], { type: "region" });
    return regionNames.of(code) ?? code;
  } catch { return code; }
}
function flag(code: string) {
  if (code === "T1") return "🧅";
  if (!/^[A-Z]{2}$/.test(code) || code === "XX") return "🏳️";
  return String.fromCodePoint(0x1f1e6 + code.charCodeAt(0) - 65, 0x1f1e6 + code.charCodeAt(1) - 65);
}

function SevBadge({ s }: { s: Severity }) {
  return <span className={`text-[11px] font-medium rounded-full border px-2 py-px ${SEV_STYLE[s]}`}>{SEV_LABEL[s]}</span>;
}

/** Cloudflare already blocked/challenged (almost) all of this traffic: not an alarm. */
function ShieldBadge({ share }: { share?: number }) {
  return <span title="Cloudflare ya bloquea o desafía este tráfico: no hace falta actuar"
               className="text-[11px] font-medium rounded-full border px-2 py-px border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-400 whitespace-nowrap">
    🛡️ Frenado por Cloudflare{share != null ? ` ${Math.round(share * 100)}%` : ""}
  </span>;
}

function Card({ title, right, children }: { title: React.ReactNode; right?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="card p-5 space-y-4">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">{title}</div>
        {right}
      </div>
      {children}
    </section>
  );
}

function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "error"; children: React.ReactNode }) {
  const style = {
    info: "bg-gray-50 dark:bg-navy-700/50 border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300",
    warn: "bg-yellow-50 dark:bg-yellow-900/30 border-yellow-200 dark:border-yellow-800 text-yellow-700 dark:text-yellow-400",
    error: "bg-red-50 dark:bg-red-900/30 border-red-200 dark:border-red-800 text-red-600 dark:text-red-400",
  }[tone];
  return <div className={`rounded-xl border px-4 py-3 text-sm ${style}`}>{children}</div>;
}

function Copy({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className="btn-secondary !py-1 !px-2.5 text-xs shrink-0"
            onClick={() => { navigator.clipboard?.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500); }); }}>
      {done ? "Copiado" : "Copiar"}
    </button>
  );
}

function IpList({ ips }: { ips: NonNullable<SecurityAnomaly["evidence"]["ips"]> }) {
  if (!ips.length) return null;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-gray-400 text-left">
          <tr><th className="py-1 pr-3 font-medium">IP</th><th className="pr-3 font-medium">País</th>
            <th className="pr-3 font-medium text-right">Req.</th><th className="pr-3 font-medium">Detalle</th><th /></tr>
        </thead>
        <tbody>
          {ips.slice(0, 10).map((ip) => (
            <tr key={ip.ip} className="border-t border-gray-100 dark:border-navy-700 align-top">
              <td className="py-1 pr-3 font-mono whitespace-nowrap">{ip.ip}<OffenderBadge ip={ip.ip} /></td>
              <td className="pr-3 whitespace-nowrap">{ip.country ? `${flag(ip.country)} ${ip.country}` : "—"}</td>
              <td className="pr-3 text-right tabular-nums">{ip.requests != null ? n(ip.requests) : "—"}</td>
              <td className="pr-3 text-gray-500 dark:text-gray-400">
                {[ip.distinct_ids ? `${ip.distinct_ids} IDs` : "", ip.peak_rpm ? `pico ${ip.peak_rpm}/min` : "",
                  ip.paths?.length ? ip.paths.slice(0, 4).join(" · ") : "",
                  ip.mitigated && ip.requests ? `🛡️ frenado ${Math.round(Math.min(ip.mitigated / ip.requests, 1) * 100)}%` : "", (ip as { integrator?: string }).integrator
                    ? `UA de ${(ip as { integrator?: string }).integrator}` : "", ip.label || ip.user_agent?.slice(0, 60) || ""]
                  .filter(Boolean).join(" — ")}
              </td>
              <td className="text-right"><AllowIpButton ip={ip.ip} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function OffenderBadge({ ip }: { ip: string }) {
  const count = useContext(SecCtx).offenders.get(ip);
  if (!count) return null;
  return <span title={`Aparece en ${count} incidentes de los últimos 30 días`}
               className="ml-1.5 text-[10px] rounded-full bg-red-500 text-white px-1.5 py-px font-sans">×{count}</span>;
}

function UaList({ uas }: { uas: { user_agent: string; label?: string | null; requests: number }[] }) {
  return (
    <ul className="text-xs space-y-1">
      {uas.map((u) => (
        <li key={u.user_agent} className="flex gap-3 justify-between border-t border-gray-100 dark:border-navy-700 pt-1">
          <span className="font-mono break-all text-gray-600 dark:text-gray-300">{u.user_agent || "(sin User-Agent)"}</span>
          <span className="tabular-nums shrink-0">{n(u.requests)}</span>
        </li>
      ))}
    </ul>
  );
}

function AnomalyItem({ a }: { a: SecurityAnomaly }) {
  const [open, setOpen] = useState(false);
  const ips = a.evidence.ips ?? [];
  const uas = (a.evidence.user_agents as { user_agent: string; label?: string | null; requests: number }[] | undefined) ?? [];
  return (
    <li className="rounded-xl border border-gray-200 dark:border-navy-700 px-3 py-2.5">
      <div className="flex items-start gap-2">
        {a.mitigated ? <ShieldBadge share={a.evidence.cf_mitigated_share} /> : <SevBadge s={a.severity} />}
        <div className="min-w-0 flex-1">
          <p className={`text-sm font-medium ${a.mitigated ? "text-gray-500 dark:text-gray-400" : "text-gray-900 dark:text-white"}`}>{a.title}</p>
          <p className="text-xs text-gray-500 dark:text-gray-400">{a.detail}</p>
        </div>
        {(ips.length > 0 || uas.length > 0) && (
          <button type="button" onClick={() => setOpen((o) => !o)} className="text-xs text-accent shrink-0">
            {open ? "Ocultar" : ips.length ? `${ips.length} IP${ips.length > 1 ? "s" : ""}` : `${uas.length} cliente${uas.length > 1 ? "s" : ""}`}
          </button>
        )}
      </div>
      {open && <div className="mt-2 space-y-2"><IpList ips={ips} />{uas.length > 0 && <UaList uas={uas} />}</div>}
    </li>
  );
}

function EndpointCard({ e, windowMin }: { e: SecurityEndpoint; windowMin: number }) {
  const l = e.live;
  const expected = new Set(e.countries);
  return (
    <Card
      title={
        <>
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="font-semibold text-gray-900 dark:text-white">{e.label || e.path_prefix}</h3>
            <span className="text-[11px] rounded-full bg-gray-100 dark:bg-navy-700 px-2 py-px text-gray-600 dark:text-gray-300">{KIND_LABEL[e.kind ?? "public"]}</span>
            {e.worst && <SevBadge s={e.worst} />}
          </div>
          <p className="text-xs font-mono text-gray-500 dark:text-gray-400 truncate">{e.host}{e.path_prefix}*</p>
        </>
      }
      right={e.checked_at && <span className="text-xs text-gray-400">Revisado {when(e.checked_at)}</span>}
    >
      {e.error && <Notice tone="error">{e.error}</Notice>}
      {!e.checked_at && !e.error && <p className="text-sm text-gray-400">Todavía no se revisó.</p>}
      {l && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <Mini label={`Req. últimos ${windowMin} min`} value={n(l.requests)}
                  hint={e.baseline?.rpm != null ? `${l.rpm}/min · habitual ${e.baseline.rpm}/min` : `${l.rpm}/min · sin historia aún`} />
            <Mini label="Fuera de países esperados" value={pct(l.outside_share)} alert={l.outside_share >= 0.05} />
            <Mini label="Scripts / bots" value={pct(l.scripted_share)} alert={l.scripted_share >= 0.3 && e.kind !== "api"} />
            <Mini label="Errores 4xx" value={pct(l.error_4xx_share ?? 0)} alert={(l.error_4xx_share ?? 0) >= 0.5}
                  hint={l.suspicious_ips ? `${l.suspicious_ips} IP sospechosas` : undefined} />
          </div>
          {l.mitigation_mode && (
            <p className="text-xs text-gray-500 dark:text-gray-400">
              {l.mitigated
                ? <>🛡️ Cloudflare frenó {n(l.mitigated)} requests ({pct(l.mitigated_share ?? 0)})
                    {l.mitigated_actions && Object.keys(l.mitigated_actions).length > 0 &&
                      `: ${Object.entries(l.mitigated_actions).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${k} ${n(v)}`).join(", ")}`}.</>
                : "Cloudflare no frenó nada en esta ventana."}
              {l.mitigation_mode === "origin" && " (Estimado: 403/429 que no llegaron al servidor; el plan no informa la acción exacta.)"}
            </p>
          )}
          {l.countries.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {l.countries.slice(0, 12).map((c) => {
                const odd = !expected.has(c.country) && c.country !== "XX";
                return (
                  <span key={c.country} title={countryName(c.country)}
                        className={`text-xs rounded-full border px-2 py-0.5 tabular-nums ${odd
                          ? "border-red-200 bg-red-50 text-red-600 dark:border-red-800 dark:bg-red-900/30 dark:text-red-400"
                          : "border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300"}`}>
                    {flag(c.country)} {c.country} {n(c.requests)}{odd && " · inesperado"}
                  </span>
                );
              })}
            </div>
          )}
        </>
      )}
      {e.history.length > 1 && (
        <div>
          <p className="text-xs text-gray-400 mb-1">Últimas 48 h (por hora)</p>
          <Sparkline points={e.history} className="w-full h-10" />
        </div>
      )}
      {e.anomalies && (e.anomalies.length
        ? <ul className="space-y-2">{e.anomalies.map((a) => <AnomalyItem key={a.kind} a={a} />)}</ul>
        : l && <p className="text-sm text-green-600 dark:text-green-400">Sin anomalías en esta revisión.</p>)}
      {l && (l.allowed_requests ?? 0) > 0 && (
        <p className="text-xs text-gray-400">{n(l.allowed_requests ?? 0)} requests de IPs/User-Agents permitidos no se tuvieron en cuenta.</p>)}
      {e.baseline && <p className="text-xs text-gray-400">Historia para comparar: {e.baseline.samples} h a esta misma hora
        {(e.baseline as { ua_hours?: number }).ua_hours != null && ` · ${(e.baseline as { ua_hours?: number }).ua_hours} h con clientes (User-Agents)`}</p>}
      {e.hours_error && <p className="text-xs text-gray-400">No se pudo guardar la historia horaria: {e.hours_error}</p>}
    </Card>
  );
}

function Mini({ label, value, hint, alert }: { label: string; value: string; hint?: string; alert?: boolean }) {
  return (
    <div className="rounded-xl border border-gray-200 dark:border-navy-700 bg-gray-50 dark:bg-navy-700/50 px-3 py-2">
      <p className="text-[11px] text-gray-500 dark:text-gray-400">{label}</p>
      <p className={`text-lg font-semibold tabular-nums ${alert ? "text-red-500" : "text-gray-900 dark:text-white"}`}>{value}</p>
      {hint && <p className="text-[11px] text-gray-400">{hint}</p>}
    </div>
  );
}

function ScanCard({ s }: { s: SecurityScan }) {
  return (
    <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Escaneos en {s.host}</h3>
      <p className="text-xs text-gray-500 dark:text-gray-400">Pedidos a .env, .git, wp-admin, archivos .php y similares en todo el sitio</p></>}
      right={s.anomaly && (s.anomaly.mitigated ? <ShieldBadge share={s.anomaly.evidence.cf_mitigated_share} /> : <SevBadge s={s.anomaly.severity} />)}>
      {s.error ? <Notice tone="error">{s.error}</Notice>
        : !s.requests ? <p className="text-sm text-green-600 dark:text-green-400">Nadie anduvo buscando archivos sensibles.</p>
        : <>
            <p className="text-sm text-gray-600 dark:text-gray-300">
              {n(s.requests)} pedidos de sondeo desde {s.ips.length} IP{s.ips.length > 1 ? "s" : ""}.
              {s.anomaly ? " " + s.anomaly.title + "." : " Ninguna probó suficientes rutas como para ser un escáner."}
              {s.mitigated_share != null && ` Cloudflare frenó el ${pct(s.mitigated_share)}.`}
            </p>
            {s.families && s.families.length > 0 && (
              <div className="grid gap-2 md:grid-cols-2">
                {s.families.map((f) => (
                  <div key={f.id} className="rounded-xl border border-gray-200 dark:border-navy-700 p-3 space-y-1">
                    <div className="flex items-baseline justify-between gap-2">
                      <p className="text-sm font-semibold text-gray-900 dark:text-white">{f.label}</p>
                      <p className="text-xs text-gray-500 tabular-nums whitespace-nowrap">{n(f.requests)} pedidos · {f.ips} IP{f.ips > 1 ? "s" : ""}</p>
                    </div>
                    <p className="text-xs text-gray-500 dark:text-gray-400">{f.about}</p>
                    {f.hints.map((h) => <p key={h} className="text-xs text-orange-600 dark:text-orange-400">⚠ {h}</p>)}
                    <p className="text-[11px] font-mono text-gray-400 break-all">{f.paths.join("  ")}</p>
                  </div>
                ))}
              </div>
            )}
            {s.block_rule && (
              <div className="rounded-xl bg-gray-50 dark:bg-navy-700/50 p-3 space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <p className="text-xs text-gray-600 dark:text-gray-300">
                    <b>Regla sugerida para bloquearlos.</b> En Cloudflare → la zona → Security → WAF → Custom rules → Create rule → &quot;Edit expression&quot;,
                    pegá esto y elegí la acción <b>Block</b>. Entra en el plan Free. Si algún sitio usa PHP, marcalo en Configuración antes de copiarla.
                  </p>
                  <Copy text={s.block_rule} />
                </div>
                <pre className="text-[11px] font-mono whitespace-pre-wrap break-all text-gray-700 dark:text-gray-200">{s.block_rule}</pre>
              </div>
            )}
            <IpList ips={s.ips} />
          </>}
    </Card>
  );
}

function AnomaliesTab({ data, onCheck }: { data: SecurityOverview; onCheck: () => void }) {
  if (!data.configured) return <Notice tone="warn">Configurá Cloudflare en Admin → Cloudflare para usar esta sección.</Notice>;
  if (!data.endpoints.length) return <Notice>No hay URLs vigiladas. Agregalas en <b>Configuración</b>.</Notice>;
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap text-sm text-gray-500 dark:text-gray-400">
        <span>
          {data.running ? "Revisando…" : data.checked_at ? `Última revisión ${when(data.checked_at)}` : "Sin revisar"} ·
          cada {data.every_minutes} min, mirando los últimos {data.window_minutes} min ·
          países esperados {data.countries.map((c) => `${flag(c)} ${c}`).join(" ")}
          {!data.enabled && " · revisión automática desactivada"}
        </span>
        <button type="button" className="btn-secondary" onClick={onCheck} disabled={data.running}>
          {data.running ? "Revisando…" : "Revisar ahora"}
        </button>
      </div>
      {data.error && <Notice tone="error">{data.error}</Notice>}
      <div className="grid gap-4 xl:grid-cols-2">
        {data.endpoints.map((e) => <EndpointCard key={e.key} e={e} windowMin={data.window_minutes} />)}
        {data.scanners.map((s) => <ScanCard key={s.host} s={s} />)}
      </div>
    </div>
  );
}

function IncidentsTab({ onChange }: { onChange: () => void }) {
  const [filter, setFilter] = useState<"active" | "resolved">("active");
  const [rows, setRows] = useState<SecurityIncident[] | null>(null);
  const [err, setErr] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const load = useCallback(() => {
    getSecurityIncidents(filter).then(setRows).catch((e) => setErr(extractError(e)));
  }, [filter]);
  useEffect(() => { setRows(null); load(); }, [load]);
  const act = async (id: number, status: SecurityIncident["status"]) => {
    try { await updateSecurityIncident(id, status); load(); onChange(); } catch (e) { setErr(extractError(e)); }
  };
  const mute = async (i: SecurityIncident) => {
    if (!window.confirm(`¿Silenciar "${ANOMALY_KINDS[i.kind] ?? i.kind}" en ${i.endpoint_label} durante 7 días? El incidente se resuelve.`)) return;
    try {
      await addSecurityAllow({ type: "kind", value: i.kind, endpoint_key: i.endpoint_key, days: 7, note: i.title });
      await updateSecurityIncident(i.id, "resolved"); load(); onChange();
    } catch (e) { setErr(extractError(e)); }
  };
  return (
    <div className="space-y-4">
      <div className="flex gap-2">
        {(["active", "resolved"] as const).map((f) => (
          <button key={f} type="button" onClick={() => setFilter(f)}
                  className={`px-3 py-1.5 rounded-lg text-sm ${filter === f ? "bg-accent text-white" : "btn-secondary"}`}>
            {f === "active" ? "Activos" : "Resueltos"}
          </button>
        ))}
      </div>
      {err && <Notice tone="error">{err}</Notice>}
      {!rows ? <p className="text-sm text-gray-400">Cargando…</p>
        : !rows.length ? <Notice>{filter === "active" ? "No hay incidentes activos." : "No hay incidentes resueltos."}</Notice>
        : (
          <ul className="space-y-2">
            {rows.map((i) => (
              <li key={i.id} className="card px-4 py-3">
                <div className="flex items-start gap-3 flex-wrap">
                  {i.evidence.mitigated && i.status !== "resolved"
                    ? <ShieldBadge share={i.evidence.cf_mitigated_share} /> : <SevBadge s={i.severity} />}
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium text-gray-900 dark:text-white">
                      {i.title} {i.status === "ack" && <span className="text-xs text-gray-400 font-normal">· visto</span>}
                    </p>
                    <p className="text-xs text-gray-500 dark:text-gray-400">
                      {i.endpoint_label} · desde {when(i.first_seen)} · última vez {when(i.last_seen)} · {i.hits} revisión{i.hits > 1 ? "es" : ""}
                      {i.resolved_at && ` · resuelto ${when(i.resolved_at)} por ${i.resolved_by === "auto" ? "inactividad" : i.resolved_by}`}
                    </p>
                  </div>
                  <div className="flex gap-2 shrink-0">
                    <button type="button" className="btn-secondary !py-1 !px-2.5 text-xs" onClick={() => setOpen(open === i.id ? null : i.id)}>
                      {open === i.id ? "Ocultar" : "Detalle"}
                    </button>
                    {i.status === "open" && <button type="button" className="btn-secondary !py-1 !px-2.5 text-xs" onClick={() => act(i.id, "ack")}>Visto</button>}
                    {i.status !== "resolved"
                      ? <>
                          <button type="button" className="btn-secondary !py-1 !px-2.5 text-xs" onClick={() => act(i.id, "resolved")}>Resolver</button>
                          <button type="button" className="btn-secondary !py-1 !px-2.5 text-xs" onClick={() => mute(i)}
                                  title="Falso positivo: no volver a alertar este tipo en este endpoint por 7 días">Silenciar</button>
                        </>
                      : <button type="button" className="btn-secondary !py-1 !px-2.5 text-xs" onClick={() => act(i.id, "open")}>Reabrir</button>}
                  </div>
                </div>
                {open === i.id && (
                  <div className="mt-3 space-y-2">
                    <p className="text-sm text-gray-600 dark:text-gray-300">{i.detail}</p>
                    <IpList ips={i.evidence.ips ?? []} />
                    {Array.isArray(i.evidence.user_agents) && <UaList uas={i.evidence.user_agents as { user_agent: string; requests: number }[]} />}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
    </div>
  );
}

function OffendersTab({ rows, onReload }: { rows: SecurityOffender[] | null; onReload: () => void }) {
  useEffect(() => { onReload(); }, [onReload]);
  if (!rows) return <p className="text-sm text-gray-400">Cargando…</p>;
  return (
    <div className="space-y-3">
      <p className="text-sm text-gray-500 dark:text-gray-400">
        IPs que aparecen en 2 o más incidentes, o en más de un endpoint, en los últimos 30 días. Son las candidatas a bloquear en Cloudflare
        (Security → WAF → Tools → IP Access Rules), salvo que sean de un integrador.
      </p>
      {!rows.length ? <Notice>No hay IPs reincidentes.</Notice> : (
        <div className="card overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-xs text-gray-400 text-left">
              <tr><th className="py-2 px-3 font-medium">IP</th><th className="px-3 font-medium">País</th>
                <th className="px-3 font-medium text-right">Incidentes</th><th className="px-3 font-medium">Endpoints</th>
                <th className="px-3 font-medium">Tipos</th><th className="px-3 font-medium">Última vez</th><th /></tr>
            </thead>
            <tbody>
              {rows.map((o) => (
                <tr key={o.ip} className="border-t border-gray-100 dark:border-navy-700 align-top">
                  <td className="py-2 px-3 font-mono whitespace-nowrap">
                    {o.ip}
                    {o.integrator && <p className="font-sans text-xs text-accent">IP de {o.integrator}</p>}
                    {o.user_agent && <p className="font-sans text-xs text-gray-400 max-w-[18rem] truncate" title={o.user_agent}>{o.user_agent}</p>}
                  </td>
                  <td className="px-3 whitespace-nowrap">{o.country ? `${flag(o.country)} ${o.country}` : "—"}</td>
                  <td className="px-3 text-right tabular-nums"><span className="inline-flex items-center gap-1.5">{o.incidents}<SevBadge s={o.worst} /></span></td>
                  <td className="px-3 text-xs">{o.endpoints.join(", ")}</td>
                  <td className="px-3 text-xs">{o.kinds.map((k) => ANOMALY_KINDS[k] ?? k).join(", ")}</td>
                  <td className="px-3 text-xs whitespace-nowrap">{when(o.last_seen)}</td>
                  <td className="px-3 text-right"><AllowIpButton ip={o.ip} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const nfmt = (n: number) => n.toLocaleString("es-AR");

function Change({ r }: { r: BlockedCountries["ranking"]["rows"][number] }) {
  if (r.new) return <span className="text-xs font-medium text-orange-500">nuevo</span>;
  if (r.change == null) return <span className="text-xs text-gray-400">—</span>;
  const pct = Math.round(r.change * 100);
  const tone = pct >= 50 ? "text-red-500" : pct <= -30 ? "text-green-600 dark:text-green-400" : "text-gray-500 dark:text-gray-400";
  return <span className={`text-xs tabular-nums ${tone}`}>{pct > 0 ? "▲" : pct < 0 ? "▼" : ""} {Math.abs(pct)}%</span>;
}

function downloadCsv(name: string, header: string[], rows: (string | number | null)[][]) {
  const esc = (v: string | number | null) => { const s = String(v ?? ""); return /[;"\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob(["\ufeff" + [header, ...rows].map((r) => r.map(esc).join(";")).join("\n")], { type: "text/csv;charset=utf-8" }));
  a.download = name; a.click(); URL.revokeObjectURL(a.href);
}

const FW_MODE: Record<string, string> = {
  firewall: "eventos del firewall de Cloudflare (con regla y Ray ID)",
  action: "inferido de lo que Cloudflare frenó (acción y servicio, sin nombre de regla)",
  origin: "inferido de los 403/429 en el borde (sin nombre de regla)",
};

function BarList({ title, rows, onPick, render }: {
  title: string; rows: { key: string; events: number; ips?: number; label?: string }[];
  onPick?: (key: string) => void; render?: (key: string) => React.ReactNode;
}) {
  const max = rows[0]?.events || 1;
  return (
    <div className="card p-3 space-y-1.5 min-w-0">
      <p className="text-xs font-medium text-gray-400">{title}</p>
      {!rows.length && <p className="text-sm text-gray-500">—</p>}
      {rows.slice(0, 8).map((r) => (
        <button key={r.key} type="button" disabled={!onPick} onClick={() => onPick?.(r.key)}
                className="block w-full text-left group disabled:cursor-default" title={onPick ? "Filtrar el log" : undefined}>
          <div className="flex items-baseline justify-between gap-2 text-sm">
            <span className="truncate group-enabled:group-hover:text-accent">{render ? render(r.key) : (r.label ?? r.key)}</span>
            <span className="tabular-nums text-xs text-gray-500 shrink-0">{nfmt(r.events)}{r.ips != null && <span className="text-gray-400"> · {nfmt(r.ips)} IPs</span>}</span>
          </div>
          <div className="h-1 rounded bg-gray-100 dark:bg-navy-800"><div className="h-1 rounded bg-red-400" style={{ width: `${(r.events / max) * 100}%` }} /></div>
        </button>
      ))}
    </div>
  );
}

function FirewallTab() {
  const [days, setDays] = useState(7);
  const [host, setHost] = useState("");
  const [data, setData] = useState<FirewallStats | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [ipView, setIpView] = useState<"all" | "recurrent" | "top">("all");
  const [filters, setFilters] = useState<FirewallFilters>({});
  const [log, setLog] = useState<{ total: number; rows: FirewallEvent[] } | null>(null);
  const [logBusy, setLogBusy] = useState(false);
  const [syncing, setSyncing] = useState(false);

  const load = useCallback(() => {
    setErr(null);
    getFirewallStats(days, host).then(setData).catch((e) => setErr(extractError(e)));
  }, [days, host]);
  useEffect(() => { load(); }, [load]);

  const f = useMemo(() => ({ ...filters, host: filters.host ?? host }), [filters, host]);
  useEffect(() => {
    let live = true;
    setLogBusy(true);
    getFirewallEvents(days, f).then((r) => { if (live) setLog(r); }).catch((e) => { if (live) setErr(extractError(e)); })
      .finally(() => { if (live) setLogBusy(false); });
    return () => { live = false; };
  }, [days, f]);

  const more = async () => {
    if (!log) return;
    setLogBusy(true);
    try {
      const r = await getFirewallEvents(days, f, log.rows.length);
      setLog({ total: r.total, rows: [...log.rows, ...r.rows] });
    } catch (e) { setErr(extractError(e)); } finally { setLogBusy(false); }
  };
  const sync = async () => {
    setSyncing(true);
    try { await syncFirewall(); setTimeout(() => { load(); setSyncing(false); setFilters((x) => ({ ...x })); }, 8000); }
    catch (e) { setErr(extractError(e)); setSyncing(false); }
  };
  const pick = (k: keyof FirewallFilters) => (v: string) => {
    setFilters((x) => ({ ...x, [k]: v }));
    document.getElementById("fw-log")?.scrollIntoView({ behavior: "smooth" });
  };

  const t = data?.totals;
  const ips = !data ? [] : ipView === "recurrent" ? data.ips.filter((r) => r.recurrent)
    : ipView === "top" ? data.ips.filter((r) => r.top_recurrent).sort((a, b) => b.hours_active - a.hours_active || b.days_active - a.days_active || b.events - a.events)
    : data.ips;
  const actionKeys = data?.by_action.map((a) => a.action) ?? [];
  const sourceKeys = data?.by_source.map((a) => a.source) ?? [];
  const label = (k: string) => data?.by_action.find((a) => a.action === k)?.label ?? k;
  const chips = Object.entries(filters).filter(([, v]) => v !== undefined && v !== "" && v !== false);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <p className="text-sm text-gray-500 dark:text-gray-400 max-w-2xl">
          Log del firewall y del WAF de Cloudflare guardado en la base cada 10 min, para tener historia más allá de lo que guarda Cloudflare
          ({35} días). Sirve para ver qué reglas trabajan, qué IPs vuelven una y otra vez y si alguna regla frena a un integrador.
        </p>
        <div className="flex items-center gap-2 flex-wrap">
          {[1, 7, 30].map((d) => (
            <button key={d} type="button" onClick={() => setDays(d)}
                    className={`px-3 py-1.5 rounded-lg text-sm ${days === d ? "bg-accent text-white" : "bg-gray-100 dark:bg-navy-800 text-gray-600 dark:text-gray-300"}`}>
              {d === 1 ? "24 h" : `${d} días`}
            </button>
          ))}
          {data && data.host_options.length > 1 && (
            <select className="field !py-1.5 !w-auto text-sm" value={host} onChange={(e) => { setHost(e.target.value); setFilters((x) => ({ ...x, host: undefined })); }}>
              <option value="">Todos los hosts</option>
              {data.host_options.map((h) => <option key={h} value={h}>{h}</option>)}
            </select>
          )}
          <button type="button" className="btn-secondary !py-1.5 text-sm" onClick={sync} disabled={syncing || data?.running}>
            {syncing || data?.running ? "Sincronizando…" : "Sincronizar ahora"}
          </button>
        </div>
      </div>
      {err && <Notice tone="error">{err}</Notice>}
      {!data ? (!err && <p className="text-sm text-gray-400">Cargando…</p>) : !data.configured ? <Notice tone="warn">Cloudflare no está configurado.</Notice> : (
        <>
          <div className="text-xs text-gray-400 space-y-0.5">
            {data.zones.map((z) => (
              <p key={z.id}>{z.name}: {z.mode ? FW_MODE[z.mode] : "sin datos todavía"}{z.synced_at && ` · sincronizado ${when(z.synced_at)}`}
                {z.truncated && " · hubo más de 10.000 grupos en un tramo, algunos quedaron afuera"}
                {z.error && <span className="text-red-500"> · {z.error}</span>}</p>
            ))}
            {!data.zones.length && <p>Todavía no se sincronizó ninguna zona (se usan las zonas de las URLs vigiladas).</p>}
            {data.since && <p>Log guardado desde {when(data.since)}.</p>}
          </div>

          {t!.integrators_hit > 0 && (
            <Notice tone="warn">
              El firewall frenó a {t!.integrators_hit} IP(s) de integradores: {data.integrator_ips.map((r) => `${r.ip} (${r.integrator}, ${nfmt(r.stopped)})`).join(" · ")}.
              Revisá si la regla debería excluirlos.
            </Notice>
          )}

          <div className="grid gap-3 grid-cols-2 sm:grid-cols-3 lg:grid-cols-6">
            {[["Eventos", t!.events], ["Frenados", t!.stopped], ["IPs distintas", t!.ips],
              ["IPs recurrentes", t!.recurrent], ["Más recurrentes (top 10%)", t!.top_recurrent], ["Siguen intentando (24 h)", t!.persistent]].map(([k, v]) => (
              <div key={k as string} className="card p-3">
                <p className="text-xs text-gray-400">{k}</p>
                <p className="text-xl font-semibold tabular-nums text-gray-900 dark:text-white">{nfmt(v as number)}</p>
                {k === "IPs recurrentes" && t!.events > 0 && <p className="text-xs text-gray-500">{Math.round((t!.recurrent_events / t!.events) * 100)}% de los eventos</p>}
                {k === "Más recurrentes (top 10%)" && t!.top_recurrent > 0 && (
                  <button type="button" className="text-xs text-accent text-left" onClick={() => setIpView("top")}>
                    {t!.top_recurrent_min_hours}+ horas activas · {t!.events ? Math.round((t!.top_recurrent_events / t!.events) * 100) : 0}% de los eventos
                  </button>
                )}
              </div>
            ))}
          </div>
          {data.series.length > 1 && (
            <div className="card p-3">
              <p className="text-xs text-gray-400 mb-1">Eventos por {days === 1 ? "hora" : "día"}</p>
              <Sparkline points={data.series.map((s) => ({ requests: s.events }))} className="h-12 w-full" />
              <div className="flex justify-between text-[11px] text-gray-400"><span>{data.series[0].t.slice(0, 13).replace("T", " ")}</span><span>{data.series[data.series.length - 1].t.slice(0, 13).replace("T", " ")}</span></div>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <BarList title="Acción" rows={data.by_action.map((a) => ({ key: a.action, label: a.label, events: a.events }))} onPick={pick("action")} />
            <BarList title="Servicio de Cloudflare" rows={data.by_source.map((a) => ({ key: a.source, label: a.label, events: a.events, ips: a.ips }))} onPick={pick("source")} />
            <BarList title="Reglas" rows={data.rules.map((r) => ({ key: r.rule, label: r.rule, events: r.events, ips: r.ips }))}
                     onPick={data.rules.some((r) => r.rule !== r.source) ? pick("rule") : undefined} />
            <BarList title="Países" rows={data.countries} onPick={pick("country")}
                     render={(c) => c ? `${flag(c)} ${countryName(c)}` : "Desconocido"} />
            {data.asns.length > 0 && <BarList title="Redes (ASN)" rows={data.asns} onPick={pick("q")} />}
            <BarList title="Hosts" rows={data.hosts} onPick={pick("host")} />
            <BarList title="Paths más frenados" rows={data.paths} onPick={pick("q")} render={(k) => <span className="font-mono text-xs">{k}</span>} />
            <BarList title="User-Agents más frenados" rows={data.uas} onPick={pick("q")} render={(k) => <span className="font-mono text-xs">{k}</span>} />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <h3 className="text-sm font-semibold text-gray-900 dark:text-white">IPs frenadas</h3>
              <div className="flex items-center gap-3">
                <select className="field !py-1 !w-auto text-sm" value={ipView} onChange={(e) => setIpView(e.target.value as typeof ipView)}>
                  <option value="all">Todas</option>
                  <option value="recurrent">Recurrentes ({t!.recurrent})</option>
                  <option value="top">Más recurrentes, top 10% ({t!.top_recurrent})</option>
                </select>
                <button type="button" className="text-sm text-accent" onClick={() => downloadCsv(`firewall-ips-${days}d.csv`,
                  ["IP", "País", "ASN", "Eventos", "Frenados", "Días activa", "Horas activa", "Primera vez", "Última vez", "Recurrente", "Top 10% recurrentes", "Sigue intentando", "Acciones", "Reglas", "Hosts", "Integrador"],
                  ips.map((r) => [r.ip, r.country, r.asn_name, r.events, r.stopped, r.days_active, r.hours_active, r.first_seen, r.last_seen,
                    r.recurrent ? "sí" : "no", r.top_recurrent ? "sí" : "no", r.persistent ? "sí" : "no", Object.keys(r.actions).map(label).join(", "), r.rules.join(", "), r.hosts.join(", "), r.integrator ?? ""]))}>CSV</button>
              </div>
            </div>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Recurrente: aparece en 2 o más días, o en 3 o más horas distintas separadas por al menos 6 h. &quot;Más recurrentes&quot;: el 10% de las recurrentes con más horas activas (después días y eventos). &quot;Sigue intentando&quot;: es recurrente y apareció en las últimas 24 h.
            </p>
            {data.block.expression && (
              <div className="rounded-xl border border-gray-200 dark:border-navy-700 p-3 space-y-1.5">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium text-gray-900 dark:text-white">Regla para bloquear las {data.block.included} IPs recurrentes</p>
                    <p className="text-xs text-gray-500 dark:text-gray-400">
                      Sin integradores ni IPs permitidas. Security → WAF → Custom rules → Block.
                      {data.block.left_out > 0 && ` No entran ${data.block.left_out} más por el límite de 4096 caracteres: para todas, cargalas en una lista (Manage Account → Configurations → Lists) y usá "ip.src in $nombre".`}
                    </p>
                  </div>
                  <div className="flex gap-1.5"><Copy text={data.block.expression} />{data.block.left_out > 0 && <Copy text={data.block.list} />}</div>
                </div>
                <pre className="text-xs font-mono bg-gray-50 dark:bg-navy-900 rounded-lg p-2 whitespace-pre-wrap break-all max-h-32 overflow-y-auto">{data.block.expression}</pre>
                {data.block_top.expression && data.block_top.included < data.block.included && (
                  <div className="flex items-center justify-between gap-3 pt-1 border-t border-gray-100 dark:border-navy-700">
                    <p className="text-xs text-gray-500 dark:text-gray-400">Solo las {data.block_top.included} más recurrentes (top 10%), para empezar por las peores:</p>
                    <Copy text={data.block_top.expression} />
                  </div>
                )}
              </div>
            )}
            <div className="card overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-xs text-gray-400 text-left">
                  <tr><th className="py-2 px-3 font-medium">IP</th><th className="px-3 font-medium">País</th>
                    <th className="px-3 font-medium text-right">Eventos</th><th className="px-3 font-medium text-right" title="Días / horas con eventos">Días · horas</th>
                    <th className="px-3 font-medium">Primera / última</th><th className="px-3 font-medium">Acciones · reglas</th><th /></tr>
                </thead>
                <tbody>
                  {ips.slice(0, 150).map((r) => (
                    <tr key={r.ip} className="border-t border-gray-100 dark:border-navy-700 align-top">
                      <td className="py-2 px-3 font-mono whitespace-nowrap">
                        {r.ip}
                        <span className="font-sans ml-1.5 space-x-1">
                          {r.top_recurrent && <span className="text-[11px] rounded bg-purple-100 text-purple-700 dark:bg-purple-900/40 dark:text-purple-300 px-1">top 10%</span>}
                          {r.persistent ? <span className="text-[11px] rounded bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300 px-1">sigue intentando</span>
                            : r.recurrent && <span className="text-[11px] rounded bg-orange-100 text-orange-700 dark:bg-orange-900/40 dark:text-orange-300 px-1">recurrente</span>}
                        </span>
                        {r.integrator && <p className="font-sans text-xs text-accent">IP de {r.integrator}</p>}
                        {r.asn_name && <p className="font-sans text-xs text-gray-400 max-w-[16rem] truncate">{r.asn_name}</p>}
                      </td>
                      <td className="px-3 whitespace-nowrap">{r.country ? `${flag(r.country)} ${r.country}` : "—"}</td>
                      <td className="px-3 text-right tabular-nums">{nfmt(r.events)}{r.stopped < r.events && <p className="text-xs text-gray-400">{nfmt(r.stopped)} frenados</p>}</td>
                      <td className="px-3 text-right tabular-nums">{r.days_active} · {r.hours_active}</td>
                      <td className="px-3 text-xs whitespace-nowrap">{when(r.first_seen)}<br />{when(r.last_seen)}</td>
                      <td className="px-3 text-xs">{Object.keys(r.actions).map(label).join(", ")}{r.rules.length > 0 && <p className="text-gray-400">{r.rules.join(" · ")}</p>}</td>
                      <td className="px-3 text-right whitespace-nowrap space-x-2">
                        <button type="button" className="text-xs text-accent" onClick={() => pick("ip")(r.ip)}>Log</button>
                        <AllowIpButton ip={r.ip} />
                      </td>
                    </tr>
                  ))}
                  {!ips.length && <tr><td colSpan={7} className="py-4 px-3 text-gray-500">Sin eventos en este período.</td></tr>}
                </tbody>
              </table>
            </div>
          </div>

          <div id="fw-log" className="space-y-2 scroll-mt-4">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Log {log && <span className="font-normal text-gray-400">· {nfmt(log.total)} eventos</span>}</h3>
              {log && log.rows.length > 0 && (
                <button type="button" className="text-sm text-accent" onClick={() => downloadCsv(`firewall-log-${days}d.csv`,
                  ["Fecha (UTC)", "Acción", "Servicio", "Regla", "IP", "País", "ASN", "Host", "Método", "Path", "User-Agent", "Cantidad", "Ray ID", "Integrador"],
                  log.rows.map((e) => [e.at, e.action_label, e.source_label, e.rule, e.ip, e.country, e.asn_name, e.host, e.method, e.path, e.ua, e.count, e.ray, e.integrator]))}>
                  CSV ({nfmt(log.rows.length)} cargados)
                </button>
              )}
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <input className="field !py-1.5 !w-36 text-sm font-mono" placeholder="IP" value={filters.ip ?? ""} onChange={(e) => setFilters((x) => ({ ...x, ip: e.target.value || undefined }))} />
              <select className="field !py-1.5 !w-auto text-sm" value={filters.action ?? ""} onChange={(e) => setFilters((x) => ({ ...x, action: e.target.value || undefined }))}>
                <option value="">Toda acción</option>{actionKeys.map((a) => <option key={a} value={a}>{label(a)}</option>)}
              </select>
              <select className="field !py-1.5 !w-auto text-sm" value={filters.source ?? ""} onChange={(e) => setFilters((x) => ({ ...x, source: e.target.value || undefined }))}>
                <option value="">Todo servicio</option>{sourceKeys.map((s) => <option key={s} value={s}>{data.by_source.find((x) => x.source === s)?.label ?? s}</option>)}
              </select>
              <input className="field !py-1.5 !w-48 text-sm" placeholder="Path, User-Agent, regla, ASN…" value={filters.q ?? ""} onChange={(e) => setFilters((x) => ({ ...x, q: e.target.value || undefined }))} />
              <label className="text-sm text-gray-500 flex items-center gap-1.5">
                <input type="checkbox" checked={!!filters.only_stopped} onChange={(e) => setFilters((x) => ({ ...x, only_stopped: e.target.checked || undefined }))} /> Solo frenados
              </label>
              {chips.length > 0 && <button type="button" className="text-xs text-accent" onClick={() => setFilters({})}>Limpiar filtros</button>}
            </div>
            {chips.some(([k]) => k === "host" || k === "rule" || k === "country") && (
              <p className="text-xs text-gray-500">Filtrando por {chips.filter(([k]) => ["host", "rule", "country"].includes(k)).map(([k, v]) => `${k === "host" ? "host" : k === "rule" ? "regla" : "país"} ${String(v)}`).join(", ")}</p>
            )}
            <div className="card overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-xs text-gray-400 text-left">
                  <tr><th className="py-2 px-3 font-medium">Cuándo</th><th className="px-3 font-medium">Acción</th><th className="px-3 font-medium">Servicio · regla</th>
                    <th className="px-3 font-medium">IP</th><th className="px-3 font-medium">Request</th></tr>
                </thead>
                <tbody>
                  {log?.rows.map((e, i) => (
                    <tr key={`${e.at}-${e.ip}-${i}`} className="border-t border-gray-100 dark:border-navy-700 align-top">
                      <td className="py-2 px-3 text-xs whitespace-nowrap">{when(e.at)}{e.count > 1 && <p className="text-gray-400">×{nfmt(e.count)} en 5 min</p>}</td>
                      <td className={`px-3 text-xs whitespace-nowrap ${e.stopped ? "text-red-600 dark:text-red-400" : "text-gray-500"}`}>{e.action_label}</td>
                      <td className="px-3 text-xs">{e.source_label}{e.rule && <p className="text-gray-400 max-w-[14rem] truncate" title={e.rule}>{e.rule}</p>}</td>
                      <td className="px-3 font-mono text-xs whitespace-nowrap">
                        <button type="button" className="hover:text-accent" onClick={() => setFilters((x) => ({ ...x, ip: e.ip }))}>{e.ip}</button>
                        <span className="font-sans text-gray-400"> {e.country && flag(e.country)} {e.country}</span>
                        {e.integrator && <p className="font-sans text-accent">IP de {e.integrator}</p>}
                        {e.asn_name && <p className="font-sans text-gray-400 max-w-[12rem] truncate">{e.asn_name}</p>}
                      </td>
                      <td className="px-3 text-xs min-w-[16rem]">
                        <p className="font-mono break-all"><span className="text-gray-400">{e.method}</span> {e.host}{e.path}</p>
                        {e.ua && <p className="text-gray-400 truncate max-w-[28rem]" title={e.ua}>{e.ua}</p>}
                        {e.ray && <p className="text-gray-400 font-mono">Ray {e.ray}</p>}
                      </td>
                    </tr>
                  ))}
                  {log && !log.rows.length && <tr><td colSpan={5} className="py-4 px-3 text-gray-500">Sin eventos con estos filtros.</td></tr>}
                </tbody>
              </table>
            </div>
            {log && log.rows.length < log.total && log.rows.length < 5000 && (
              <button type="button" className="btn-secondary !py-1.5 text-sm" onClick={more} disabled={logBusy}>{logBusy ? "Cargando…" : "Cargar más"}</button>
            )}
          </div>
        </>
      )}
    </div>
  );
}

const VERDICT_LABEL: Record<IpVerdict, string> = { ataque: "Ataque", sospechoso: "Sospechoso", normal: "Normal", conocido: "Conocido" };
const VERDICT_STYLE: Record<IpVerdict, string> = {
  ataque: "bg-red-600 text-white border-red-600",
  sospechoso: "bg-orange-50 text-orange-700 border-orange-200 dark:bg-orange-900/30 dark:text-orange-300 dark:border-orange-800",
  normal: "bg-gray-50 text-gray-500 border-gray-200 dark:bg-navy-700/50 dark:text-gray-400 dark:border-navy-700",
  conocido: "bg-green-50 text-green-700 border-green-200 dark:bg-green-900/30 dark:text-green-400 dark:border-green-800",
};
const ATTACK_LABEL: Record<string, string> = {
  scan: "Escaneo de vulnerabilidades", exploit: "Exploit conocido", credentials: "Fuerza bruta / credential stuffing",
  carding: "Prueba de tarjetas", errors: "Sondeo (muchos errores)", enumeration: "Enumeración de IDs", burst: "Ráfaga / DoS",
  scraping: "Scraping / bot", bot: "Bot / script", anonymizer: "Tor / anonimizador", dead_url: "Uso de URL dada de baja",
};
const IP_HOURS: [number, string][] = [[1, "1 h"], [6, "6 h"], [24, "24 h"], [72, "3 días"], [168, "7 días"]];

function VerdictBadge({ v, score }: { v: IpVerdict; score?: number }) {
  return <span title={score != null ? `Puntaje ${score}` : undefined}
               className={`text-[11px] font-medium rounded-full border px-2 py-px whitespace-nowrap ${VERDICT_STYLE[v]}`}>
    {VERDICT_LABEL[v]}{score ? ` · ${score}` : ""}
  </span>;
}

function IpDetail({ r }: { r: IpRollup | IpHourRow }) {
  const hr = "hour" in r ? r : null;
  return (
    <div className="grid gap-3 md:grid-cols-2 text-xs">
      <div>
        <p className="font-medium text-gray-500 dark:text-gray-400 mb-1">Por qué (puntaje {r.score})</p>
        <ul className="space-y-0.5">
          {r.signals.map((s, i) => (
            <li key={i} className="flex gap-2">
              <span className={`tabular-nums w-7 shrink-0 text-right ${s.points > 0 ? "text-red-500" : s.points < 0 ? "text-green-600" : "text-gray-400"}`}>
                {s.points > 0 ? `+${s.points}` : s.points || "·"}
              </span>
              <span className="text-gray-600 dark:text-gray-300 break-words">{s.label}</span>
            </li>
          ))}
          {!r.signals.length && <li className="text-gray-400">Sin señales: tráfico normal.</li>}
        </ul>
      </div>
      <div className="space-y-1 text-gray-600 dark:text-gray-300 min-w-0">
        <p><span className="text-gray-400">User-Agent:</span> <span className="font-mono break-all">{r.ua || "(vacío)"}</span></p>
        {hr ? (
          <>
            <p><span className="text-gray-400">Errores:</span> {n(hr.e4xx)} 4xx · {n(hr.e5xx)} 5xx · pico {hr.peak_rpm} req/min</p>
            {hr.paths.length > 0 && <p><span className="text-gray-400">Rutas:</span> <span className="font-mono break-all">{hr.paths.join(" · ")}</span></p>}
          </>
        ) : (
          <p><span className="text-gray-400">Visto:</span> {when((r as IpRollup).first_seen)} → {when((r as IpRollup).last_seen)}, {(r as IpRollup).hours} hora(s)</p>
        )}
        {r.mitigated > 0 && <p><span className="text-gray-400">Cloudflare frenó:</span> {n(r.mitigated)} de {n(r.requests)}</p>}
      </div>
    </div>
  );
}

function IpsTab() {
  const [hours, setHours] = useState(24);
  const [host, setHost] = useState("");
  const [verdicts, setVerdicts] = useState<IpVerdict[]>(["ataque", "sospechoso"]);
  const [view, setView] = useState<"ip" | "hour">("ip");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [data, setData] = useState<IpsResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);

  const load = useCallback(() => {
    setErr(null);
    setBusy(true);
    getSecurityIps({ hours, host, verdict: verdicts.join(","), q: query, view })
      .then(setData).catch((e) => setErr(extractError(e))).finally(() => setBusy(false));
  }, [hours, host, verdicts, query, view]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { const t = setTimeout(() => setQuery(q.trim()), 400); return () => clearTimeout(t); }, [q]);

  const toggle = (v: IpVerdict) => setVerdicts((xs) => xs.includes(v) ? xs.filter((x) => x !== v) : [...xs, v]);
  const sync = async () => {
    setSyncing(true);
    try { await syncSecurityIps(); setTimeout(() => { load(); setSyncing(false); }, 10000); }
    catch (e) { setErr(extractError(e)); setSyncing(false); }
  };
  const showIp = (ip: string) => { setQ(ip); setView("hour"); setVerdicts([]); };

  const rows: (IpRollup | IpHourRow)[] = (view === "ip" ? data?.ips : data?.rows) ?? [];
  const key = (r: IpRollup | IpHourRow) => "hour" in r ? `${r.ip}|${r.host}|${r.hour}` : r.ip;
  const csv = () => downloadCsv(`ips-${hours}h.csv`,
    ["IP", "País", view === "ip" ? "Última hora" : "Hora", "Requests", "Host", "Veredicto", "Puntaje", "Severidad", "Tipo de ataque", "Frenado por Cloudflare", "User-Agent", "Señales"],
    rows.map((r) => [r.ip, r.country, "hour" in r ? r.hour : r.last_seen, r.requests, "host" in r ? r.host : r.hosts.join(" "),
      VERDICT_LABEL[r.verdict], r.score, r.severity ? SEV_LABEL[r.severity] : "", r.types.map((t) => ATTACK_LABEL[t] ?? t).join(", "),
      r.mitigated, r.ua, r.signals.map((s) => `${s.points > 0 ? "+" : ""}${s.points} ${s.label}`).join(" | ")]));
  const hostStates = Object.entries(data?.state.hosts ?? {});

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <p className="text-sm text-gray-500 dark:text-gray-400 max-w-2xl">
          Todas las IPs que pasan por los hosts vigilados, hora por hora, con un veredicto propio: cada señal (rutas de escáner, errores en el
          login, ráfagas, enumeración de IDs, scripts, Tor) suma puntos y se explica. Los integradores, la lista de permitidas y nuestros
          chequeos nunca cuentan como ataque. Las IPs atacantes nuevas de severidad alta que Cloudflare no frena se avisan por Google Chat.
        </p>
        <div className="flex items-center gap-2 flex-wrap">
          {IP_HOURS.map(([h, l]) => (
            <button key={h} type="button" onClick={() => setHours(h)}
                    className={`px-3 py-1.5 rounded-lg text-sm ${hours === h ? "bg-accent text-white" : "bg-gray-100 dark:bg-navy-800 text-gray-600 dark:text-gray-300"}`}>{l}</button>
          ))}
          {data && data.hosts.length > 1 && (
            <select className="field !py-1.5 !w-auto text-sm" value={host} onChange={(e) => setHost(e.target.value)}>
              <option value="">Todos los hosts</option>
              {data.hosts.map((h) => <option key={h} value={h}>{h}</option>)}
            </select>
          )}
          <button type="button" className="btn-secondary !py-1.5 text-sm" onClick={sync} disabled={syncing || data?.state.running}>
            {syncing || data?.state.running ? "Actualizando…" : "Actualizar ahora"}
          </button>
        </div>
      </div>
      {err && <Notice tone="error">{err}</Notice>}
      {data && (
        <div className="text-xs text-gray-400 space-y-0.5">
          {hostStates.map(([h, s]) => (
            <p key={h}>{h}{s.synced_at && `: actualizado ${when(s.synced_at)}`}{s.ips != null && ` · ${s.ips} IPs guardadas en las últimas 2 h`}
              {s.mode == null && s.synced_at && !s.error && " · el plan no permite saber qué frenó Cloudflare"}
              {s.truncated && " · mucho tráfico: entran las IPs con más requests y todas las que tienen alguna señal"}
              {s.error && <span className="text-red-500"> · {s.error}</span>}</p>
          ))}
          {!hostStates.length && <p>Se actualiza cada 10 minutos (los hosts son los de las URLs vigiladas).</p>}
        </div>
      )}

      <div className="flex items-center gap-2 flex-wrap">
        {(["ataque", "sospechoso", "normal", "conocido"] as IpVerdict[]).map((v) => (
          <button key={v} type="button" onClick={() => toggle(v)}
                  className={`px-3 py-1.5 rounded-lg text-sm border transition ${verdicts.includes(v) ? VERDICT_STYLE[v] : "border-gray-200 dark:border-navy-700 text-gray-400"}`}>
            {VERDICT_LABEL[v]} <span className="tabular-nums">{data ? n(data.counts[v] ?? 0) : "…"}</span>
          </button>
        ))}
        <div className="flex rounded-lg overflow-hidden border border-gray-200 dark:border-navy-700 text-sm ml-auto">
          {([["ip", "Por IP"], ["hour", "Por hora"]] as const).map(([v, l]) => (
            <button key={v} type="button" onClick={() => setView(v)}
                    className={`px-3 py-1.5 ${view === v ? "bg-accent text-white" : "text-gray-600 dark:text-gray-300"}`}>{l}</button>
          ))}
        </div>
        <input className="field !py-1.5 !w-56 text-sm" placeholder="Buscar IP o User-Agent" value={q} onChange={(e) => setQ(e.target.value)} />
        <button type="button" className="btn-secondary !py-1.5 text-sm" onClick={csv} disabled={!rows.length}>CSV</button>
      </div>

      {view === "ip" && data?.block?.expression && (
        <Card title={<><h3 className="font-semibold">Atacantes que Cloudflare no está frenando</h3>
          <p className="text-xs text-gray-400">{data.block.included} IP(s){data.block.left_out > 0 && `, ${data.block.left_out} no entran en una regla`}. Para pasarlas o bloquearlas con una regla personalizada.</p></>}
              right={<div className="flex gap-2"><Copy text={data.block.list} /></div>}>
          <div className="flex gap-2 items-start">
            <code className="text-xs font-mono break-all flex-1 bg-gray-50 dark:bg-navy-900 rounded-lg p-2">{data.block.expression}</code>
            <Copy text={data.block.expression} />
          </div>
        </Card>
      )}

      <section className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-xs text-gray-400 text-left">
            <tr><th className="py-2 px-3 font-medium">IP</th><th className="px-3 font-medium">{view === "ip" ? "Última hora" : "Hora"}</th>
              <th className="px-3 font-medium text-right">Requests</th><th className="px-3 font-medium">Host</th>
              <th className="px-3 font-medium">Veredicto</th><th className="px-3 font-medium">Severidad</th>
              <th className="px-3 font-medium">Tipo de ataque</th><th /></tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const k = key(r);
              return (
                <Fragment key={k}>
                  <tr className="border-t border-gray-100 dark:border-navy-700 align-top cursor-pointer hover:bg-gray-50 dark:hover:bg-navy-700/30"
                      onClick={() => setOpen(open === k ? null : k)}>
                    <td className="py-2 px-3 font-mono whitespace-nowrap">
                      {r.ip}<OffenderBadge ip={r.ip} />
                      <p className="font-sans text-xs text-gray-400">{r.country ? `${flag(r.country)} ${countryName(r.country)}` : "—"}</p>
                    </td>
                    <td className="px-3 text-xs whitespace-nowrap">{when("hour" in r ? r.hour : r.last_seen)}
                      {!("hour" in r) && r.hours > 1 && <p className="text-gray-400">{r.hours} horas</p>}</td>
                    <td className="px-3 text-right tabular-nums">{n(r.requests)}</td>
                    <td className="px-3 text-xs">{"host" in r ? r.host : r.hosts.join(", ")}</td>
                    <td className="px-3"><VerdictBadge v={r.verdict} score={r.score} /></td>
                    <td className="px-3">{r.severity ? <SevBadge s={r.severity} /> : <span className="text-gray-300">—</span>}</td>
                    <td className="px-3 text-xs">
                      {r.types.length ? r.types.map((t) => ATTACK_LABEL[t] ?? t).join(", ") : <span className="text-gray-300">—</span>}
                      {r.stopped && <p className="mt-1"><ShieldBadge share={r.requests ? r.mitigated / r.requests : undefined} /></p>}
                    </td>
                    <td className="px-3 text-right whitespace-nowrap space-x-2" onClick={(e) => e.stopPropagation()}>
                      {view === "ip" && <button type="button" className="text-[11px] text-accent" onClick={() => showIp(r.ip)}>Horas</button>}
                      {r.verdict !== "conocido" && <AllowIpButton ip={r.ip} />}
                    </td>
                  </tr>
                  {open === k && (
                    <tr className="bg-gray-50/60 dark:bg-navy-900/40"><td colSpan={8} className="px-3 py-3"><IpDetail r={r} /></td></tr>
                  )}
                </Fragment>
              );
            })}
            {!rows.length && <tr><td colSpan={8} className="py-4 px-3 text-gray-500">
              {busy || !data ? "Cargando…" : "No hay IPs con estos filtros en este período."}</td></tr>}
          </tbody>
        </table>
        {data?.truncated && <p className="text-xs text-gray-400 px-3 py-2">Se muestran las primeras 1000. Filtrá por host, veredicto o IP para ver el resto.</p>}
      </section>
    </div>
  );
}

function GeoTab() {
  const [days, setDays] = useState(7);
  const [data, setData] = useState<BlockedCountries | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setErr(null);
    getBlockedCountries(days).then((d) => { if (live) setData(d); }).catch((e) => { if (live) setErr(extractError(e)); });
    return () => { live = false; };
  }, [days]);
  const csv = () => {
    if (!data) return;
    const lines = [["País", "Código", "Bloqueados", "% del total", "Período anterior", "Cambio %", "Pico IPs/hora", "Primera vez"].join(";"),
      ...data.ranking.rows.map((r) => [countryName(r.country), r.country, r.blocked, Math.round(r.share * 100), r.previous,
        r.change == null ? "" : Math.round(r.change * 100), r.peak_ips_hour, r.first_seen ?? ""].join(";"))];
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv;charset=utf-8" }));
    a.download = `paises-bloqueados-${days}d.csv`; a.click(); URL.revokeObjectURL(a.href);
  };
  const r = data?.ranking;
  const max = r?.rows[0]?.blocked || 1;
  const noMode = data && data.hosts.length > 0 && data.hosts.every((h) => !h.mode && !h.blocked);
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <p className="text-sm text-gray-500 dark:text-gray-400 max-w-2xl">
          Lo que Cloudflare bloqueó, desafió o limitó en los hosts vigilados, por país. Se guarda por hora en cada revisión,
          así se ven patrones aunque Cloudflare guarde pocos días.
        </p>
        <div className="flex items-center gap-2">
          {[1, 7, 30].map((d) => (
            <button key={d} type="button" onClick={() => setDays(d)}
                    className={`px-3 py-1.5 rounded-lg text-sm ${days === d ? "bg-accent text-white" : "bg-gray-100 dark:bg-navy-800 text-gray-600 dark:text-gray-300"}`}>
              {d === 1 ? "24 h" : `${d} días`}
            </button>
          ))}
          {data && r && r.rows.length > 0 && <button type="button" className="text-sm text-accent" onClick={csv}>CSV</button>}
        </div>
      </div>
      {err && <Notice tone="error">{err}</Notice>}
      {!data ? (!err && <p className="text-sm text-gray-400">Cargando…</p>) : (
        <>
          {data.hosts.filter((h) => h.error).map((h) => <Notice key={h.host} tone="warn">{h.host}: {h.error}</Notice>)}
          {noMode && <Notice tone="warn">Todavía no hay datos: se llenan en cada revisión (cada 10 min). Si sigue vacío, el plan de Cloudflare no informa lo que frena.</Notice>}
          {data.since && <p className="text-xs text-gray-400">Datos guardados desde {when(data.since)}{days > 1 && new Date(data.since) > new Date(Date.now() - days * 864e5) ? " (el período todavía no está completo)" : ""}.</p>}

          <div className="grid gap-3 sm:grid-cols-3">
            <div className="card p-4">
              <p className="text-xs text-gray-400">Requests frenados</p>
              <p className="text-2xl font-semibold tabular-nums text-gray-900 dark:text-white">{nfmt(r!.total)}</p>
              <p className="text-xs text-gray-500">anterior: {nfmt(r!.previous_total)}</p>
              {r!.series.length > 1 && <Sparkline points={r!.series.map((s) => ({ requests: s.blocked }))} className="h-8 w-full mt-2" />}
            </div>
            <div className="card p-4">
              <p className="text-xs text-gray-400">Países distintos</p>
              <p className="text-2xl font-semibold tabular-nums text-gray-900 dark:text-white">{r!.countries}</p>
              {data.new_countries.length > 0 && (
                <p className="text-xs text-orange-500 mt-1">Nuevos en 24 h: {data.new_countries.map((c) => `${flag(c.country)} ${c.country}`).join(" · ")}</p>
              )}
            </div>
            <div className="card p-4">
              <p className="text-xs text-gray-400">Subidas fuertes (24 h vs. su día habitual)</p>
              {data.risers.length ? data.risers.slice(0, 4).map((x) => (
                <p key={x.country} className="text-sm"><span title={countryName(x.country)}>{flag(x.country)} {x.country}</span>
                  <span className="text-red-500 tabular-nums"> ×{x.ratio}</span>
                  <span className="text-xs text-gray-400"> ({nfmt(x.blocked)} vs. ~{nfmt(x.usual_day)}/día)</span></p>
              )) : <p className="text-sm text-gray-500 mt-1">Ninguna.</p>}
            </div>
          </div>

          <div className="card overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-gray-400 text-left">
                <tr><th className="py-2 px-3 font-medium">#</th><th className="px-3 font-medium">País</th>
                  <th className="px-3 font-medium text-right">Frenados</th><th className="px-3 font-medium w-1/4" />
                  <th className="px-3 font-medium text-right">vs. anterior</th><th className="px-3 font-medium text-right" title="Máximo de IPs distintas en una hora">IPs/hora</th>
                  <th className="px-3 font-medium">Tendencia</th></tr>
              </thead>
              <tbody>
                {r!.rows.map((x, i) => (
                  <tr key={x.country} className="border-t border-gray-100 dark:border-navy-700">
                    <td className="py-2 px-3 text-gray-400 tabular-nums">{i + 1}</td>
                    <td className="px-3 whitespace-nowrap">{x.country ? `${flag(x.country)} ${countryName(x.country)}` : "Desconocido"}</td>
                    <td className="px-3 text-right tabular-nums">{nfmt(x.blocked)}<span className="text-xs text-gray-400"> · {Math.round(x.share * 100)}%</span></td>
                    <td className="px-3"><div className="h-1.5 rounded bg-gray-100 dark:bg-navy-800"><div className="h-1.5 rounded bg-red-400" style={{ width: `${(x.blocked / max) * 100}%` }} /></div></td>
                    <td className="px-3 text-right"><Change r={x} /></td>
                    <td className="px-3 text-right tabular-nums">{x.peak_ips_hour || "—"}</td>
                    <td className="px-3 w-28">{x.series.length > 1 ? <Sparkline points={x.series.map((s) => ({ requests: s.blocked }))} className="h-5 w-24" /> : null}</td>
                  </tr>
                ))}
                {!r!.rows.length && <tr><td colSpan={7} className="py-4 px-3 text-gray-500">Cloudflare no frenó nada en este período.</td></tr>}
              </tbody>
            </table>
          </div>

          <div className="space-y-2">
            <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Saltos de país (últimas 48 h)</h3>
            <p className="text-xs text-gray-500 dark:text-gray-400">
              El mismo cliente (familia de User-Agent) frenado desde un país y, cuando deja ese, aparece desde otro: típico de proxies o VPN
              rotando para esquivar reglas geográficas. Si un país que operás aparece en la cadena, conviene frenar por User-Agent o por tasa, no por país.
            </p>
            {!data.hops.length ? <Notice>No se detectaron saltos de país.</Notice> : data.hops.map((h) => (
              <div key={h.family} className="card p-3 space-y-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <p className="text-sm font-mono text-gray-900 dark:text-white break-all">{h.family}</p>
                  <p className="text-xs text-gray-500">{h.countries} países · {nfmt(h.blocked)} frenados</p>
                </div>
                <div className="flex items-center gap-1.5 flex-wrap text-sm">
                  {h.sequence.map((s, i) => (
                    <span key={`${s.country}-${s.from}`} className="inline-flex items-center gap-1.5">
                      {i > 0 && <span className="text-gray-400">→</span>}
                      <span className="rounded-lg bg-gray-100 dark:bg-navy-800 px-2 py-1" title={`${countryName(s.country)}: ${when(s.from)} – ${when(s.to)}`}>
                        {flag(s.country)} {s.country} <span className="text-xs text-gray-500 tabular-nums">{nfmt(s.blocked)}</span>
                        <span className="block text-[11px] text-gray-400">{when(s.from)}</span>
                      </span>
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>

          {data.hosts.length > 1 && (
            <p className="text-xs text-gray-400">Por host: {data.hosts.map((h) => `${h.host} ${nfmt(h.blocked)}`).join(" · ")}</p>
          )}
        </>
      )}
    </div>
  );
}

function SuggestedRule({ zoneId, r, onApplied }: { zoneId: string; r: ZonePosture["suggested_rules"][number]; onApplied: () => void }) {
  const [threshold, setThreshold] = useState(r.current_threshold ?? 30);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [preview, setPreview] = useState(false);
  const apply = async () => {
    const what = r.kind === "geo" ? "un Managed Challenge a quien venga de fuera de los países operados"
      : `un bloqueo de 10 s a la IP que pase ${threshold} requests en 10 s`;
    if (!window.confirm(`Se va a crear/actualizar en Cloudflare la regla "${String(r.rule.description)}": ${what}. Las demás reglas no se tocan. ¿Seguir?`)) return;
    setBusy(true); setMsg(null);
    try {
      await applyPostureRule({ zone_id: zoneId, kind: r.kind, threshold });
      setMsg({ tone: "info", text: "Regla aplicada en Cloudflare." }); onApplied();
    } catch (e) { setMsg({ tone: "error", text: extractError(e) }); } finally { setBusy(false); }
  };
  const rule = r.kind === "ratelimit"
    ? { ...r.rule, ratelimit: { ...(r.rule.ratelimit as Record<string, unknown>), requests_per_period: threshold } } : r.rule;
  return (
    <div className="rounded-xl border border-gray-200 dark:border-navy-700 p-3 space-y-1.5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-sm font-medium text-gray-900 dark:text-white">
            {r.kind === "ratelimit" ? `Límite de ${threshold} requests cada 10 s por IP` : r.title}
            {r.state === "applied" && <span className="ml-2 text-xs text-green-600 dark:text-green-400">✓ aplicada</span>}
            {r.state === "outdated" && <span className="ml-2 text-xs text-orange-500">aplicada, pero distinta a la sugerida</span>}
          </p>
          <p className="text-xs text-gray-500 dark:text-gray-400">{r.where}</p>
        </div>
        <Copy text={r.expression} />
      </div>
      <pre className="text-xs font-mono bg-gray-50 dark:bg-navy-900 rounded-lg p-2 whitespace-pre-wrap break-all">{r.expression}</pre>
      {r.note && <p className="text-xs text-gray-500 dark:text-gray-400">{r.note}</p>}
      <div className="flex items-center gap-2 flex-wrap pt-1">
        {r.kind === "ratelimit" && (
          <label className="text-xs text-gray-500 flex items-center gap-1.5">Umbral
            <input type="number" min={2} max={10000} value={threshold} onChange={(e) => setThreshold(Number(e.target.value) || 30)}
                   className="field !py-1 !w-20" />
          </label>
        )}
        <button type="button" className="btn-primary !py-1.5 text-sm" onClick={apply} disabled={busy || r.state === "applied" && r.kind === "geo"}>
          {busy ? "Aplicando…" : r.state ? "Actualizar en Cloudflare" : "Aplicar en Cloudflare"}
        </button>
        <button type="button" className="text-xs text-accent" onClick={() => setPreview((p) => !p)}>{preview ? "Ocultar" : "Ver"} lo que se envía</button>
      </div>
      {preview && <pre className="text-xs font-mono bg-gray-50 dark:bg-navy-900 rounded-lg p-2 whitespace-pre-wrap break-all">{JSON.stringify(rule, null, 2)}</pre>}
      {msg && <Notice tone={msg.tone}>{msg.text}</Notice>}
    </div>
  );
}

function PostureTab() {
  const [data, setData] = useState<ZonePosture[] | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const load = useCallback((refresh = false) => {
    setLoading(true);
    getSecurityPosture(refresh).then((d) => { setData(d); setErr(""); }).catch((e) => setErr(extractError(e))).finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); }, [load]);
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <p className="text-sm text-gray-500 dark:text-gray-400">Configuración de seguridad de cada zona de Cloudflare que contiene una URL vigilada.</p>
        <button type="button" className="btn-secondary" onClick={() => load(true)} disabled={loading}>{loading ? "Leyendo…" : "Volver a leer"}</button>
      </div>
      {err && <Notice tone="error">{err}</Notice>}
      {data && !data.length && <Notice>No hay URLs vigiladas dentro de una zona de la cuenta.</Notice>}
      {data?.map((z) => (
        <Card key={z.zone}
              title={<><h3 className="font-semibold text-gray-900 dark:text-white">{z.zone}</h3>
                <p className="text-xs text-gray-500 dark:text-gray-400">Plan {z.plan ?? "?"} · {Object.keys(z.hosts).join(", ")}</p></>}
              right={z.score != null && (
                <span className={`text-2xl font-bold tabular-nums ${z.score >= 80 ? "text-green-600 dark:text-green-400" : z.score >= 50 ? "text-orange-500" : "text-red-500"}`}>
                  {z.score}<span className="text-sm text-gray-400">/100</span>
                </span>)}>
          <ul className="divide-y divide-gray-100 dark:divide-navy-700">
            {z.checks.map((c) => (
              <li key={c.id} className="py-2 flex gap-3">
                <span className={`w-5 text-center font-bold ${CHECK_STYLE[c.status]}`}>{CHECK_ICON[c.status]}</span>
                <div className="min-w-0">
                  <p className="text-sm text-gray-900 dark:text-white">{c.label}</p>
                  <p className="text-xs text-gray-500 dark:text-gray-400">{c.detail}{c.status !== "ok" && c.fix && <> — <span className="text-gray-600 dark:text-gray-300">{c.fix}</span></>}</p>
                </div>
              </li>
            ))}
          </ul>
          {z.suggested_rules.length > 0 && (
            <div className="space-y-3">
              <p className="text-xs font-semibold uppercase text-gray-500 dark:text-gray-400">Reglas sugeridas</p>
              <p className="text-xs text-gray-400">
                &quot;Aplicar&quot; crea o actualiza solo las reglas &quot;[Deploy WM] …&quot; de la zona. El token de Cloudflare necesita el permiso
                Zone → Zone WAF → Edit; sin él, copiá la expresión y creala a mano.
              </p>
              {z.suggested_rules.map((r) => <SuggestedRule key={r.kind} zoneId={z.zone_id} r={r} onApplied={() => load(true)} />)}
            </div>
          )}
        </Card>
      ))}
    </div>
  );
}

function CheckList({ checks }: { checks: ExposureCheck[] }) {
  return (
    <ul className="divide-y divide-gray-100 dark:divide-navy-700">
      {checks.map((c) => (
        <li key={c.id} className="py-1.5 flex gap-3">
          <span className={`w-5 text-center font-bold ${CHECK_STYLE[c.status]}`}>{CHECK_ICON[c.status]}</span>
          <div className="min-w-0">
            <p className="text-sm text-gray-900 dark:text-white">{c.label}</p>
            <p className="text-xs text-gray-500 dark:text-gray-400 break-words">{c.detail}{c.status !== "ok" && c.fix && <> — <span className="text-gray-600 dark:text-gray-300">{c.fix}</span></>}</p>
          </div>
        </li>
      ))}
    </ul>
  );
}

const DNS_CHANGE: Record<string, string> = { added: "Nuevo", removed: "Borrado", unproxied: "Sin proxy", proxied: "Con proxy" };
const fmtWhen = (iso?: string | null) => (iso ? new Date(iso).toLocaleString("es-AR", { dateStyle: "short", timeStyle: "short" }) : "—");

/** DNS, certificates, our own sites, e-mail auth, posture regressions and integrator spikes. */
function ExposureTab() {
  const [data, setData] = useState<SecurityExposure | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    getSecurityExposure().then((d) => { setData(d); setErr(""); }).catch((e) => setErr(extractError(e)));
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const t = setInterval(load, data?.running ? 4000 : 60000);
    return () => clearInterval(t);
  }, [load, data?.running]);
  const run = async () => {
    try { await runExposureCheck(); setData((d) => d && { ...d, running: true }); } catch (e) { setErr(extractError(e)); }
  };
  if (!data) return err ? <Notice tone="error">{err}</Notice> : <p className="text-sm text-gray-400">Cargando…</p>;
  const zones = data.zones ?? [];
  const sites = data.sites ?? [];
  const exposed = sites.filter((s) => s.exposed.length);
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <p className="text-sm text-gray-500 dark:text-gray-400">
          DNS y postura se comparan cada hora; certificados, sitios, correo e integradores una vez por día.
          Última revisión {fmtWhen(data.checked_at)} · completa {fmtWhen(data.full_at)}.
        </p>
        <button type="button" className="btn-primary" onClick={run} disabled={data.running}>{data.running ? "Revisando…" : "Revisar ahora"}</button>
      </div>
      {err && <Notice tone="error">{err}</Notice>}
      {data.error && <Notice tone="warn">{data.error}</Notice>}
      {!data.checked_at && !data.running && <Notice>Todavía no se hizo ninguna revisión. Tocá &quot;Revisar ahora&quot;.</Notice>}

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">DNS</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">Alerta si cambian registros: un NS o MX nuevo puede ser un secuestro del dominio o del correo.</p></>}>
        <div className="flex flex-wrap gap-2">
          {zones.map((z) => (
            <span key={z.zone} className={`text-xs rounded-full border px-2.5 py-1 ${z.dns_error ? "border-red-200 text-red-500 dark:border-red-800" : "border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300"}`}
                  title={z.dns_error}>
              {z.zone} · {z.dns_error ? "sin acceso" : `${z.records ?? 0} registros`}
            </span>
          ))}
        </div>
        {zones.some((z) => z.dns_error) && (
          <Notice tone="warn">No se pudo leer el DNS de algunas zonas. El token de Cloudflare necesita Zone → DNS → Read (solo lectura).</Notice>
        )}
        {data.dns_log.length ? (
          <div className="space-y-3">
            {data.dns_log.map((l, i) => (
              <div key={i}>
                <p className="text-xs font-semibold text-gray-500 dark:text-gray-400">{fmtWhen(l.at)} · {l.zone}</p>
                <ul className="text-xs font-mono space-y-0.5 mt-1">
                  {l.changes.map((c, j) => (
                    <li key={j} className="break-all">
                      <span className={c.change === "added" ? "text-green-600" : c.change === "removed" ? "text-red-500" : "text-orange-500"}>{DNS_CHANGE[c.change]}</span>{" "}
                      {c.type} {c.name} → {c.content}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        ) : <p className="text-sm text-gray-400">Sin cambios registrados.</p>}
      </Card>

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Certificados</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">Vencimiento de cada sitio y certificados nuevos publicados en Certificate Transparency (crt.sh).</p></>}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-gray-500 dark:text-gray-400"><th className="py-1 pr-3">Host</th><th className="pr-3">Estado</th><th className="pr-3">Vence</th><th>Emisor</th></tr></thead>
            <tbody className="divide-y divide-gray-100 dark:divide-navy-700">
              {sites.map((s) => (
                <tr key={s.host}>
                  <td className="py-1.5 pr-3 font-mono text-xs">{s.host}</td>
                  <td className={`pr-3 text-xs ${CHECK_STYLE[s.cert.status]}`}>{CHECK_ICON[s.cert.status]} {s.cert.detail}</td>
                  <td className="pr-3 text-xs tabular-nums">{s.cert.not_after ? new Date(s.cert.not_after).toLocaleDateString("es-AR") : "—"}</td>
                  <td className="text-xs text-gray-500">{s.cert.issuer || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {zones.filter((z) => z.ct_error).map((z) => <Notice key={z.zone} tone="warn">{z.zone}: {z.ct_error}</Notice>)}
        {zones.some((z) => z.ct_new.length) ? (
          <div className="space-y-2">
            <p className="text-xs font-semibold uppercase text-gray-500 dark:text-gray-400">Certificados nuevos</p>
            {zones.flatMap((z) => z.ct_new.map((c) => (
              <div key={c.id} className="text-xs">
                <span className="text-gray-500">{c.logged?.slice(0, 10)} · {c.issuer.replace(/^.*O=([^,]+).*$/, "$1")}</span>{" "}
                <span className="font-mono break-all">{c.names.join(", ")}</span>
                {c.unknown.length > 0 && <span className="ml-1 text-orange-500">(no está en el DNS: {c.unknown.join(", ")})</span>}
              </div>
            )))}
          </div>
        ) : <p className="text-sm text-gray-400">No se emitieron certificados nuevos desde la primera revisión.</p>}
      </Card>

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Sitios</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">Archivos sensibles publicados por error (.env, .git, backups…) y headers de seguridad de la home.</p></>}>
        {exposed.length ? exposed.map((s) => (
          <Notice key={s.host} tone="error"><b>{s.host}</b> expone: {s.exposed.map((e) => `${e.path} (${e.label})`).join(", ")}. Bloquealo ya y rotá lo que haya en esos archivos.</Notice>
        )) : sites.length > 0 && <Notice>Ningún sitio expone los {sites[0]?.probes || 0} archivos que se prueban.</Notice>}
        <div className="grid gap-4 md:grid-cols-2">
          {sites.map((s) => (
            <div key={s.host} className="rounded-xl border border-gray-200 dark:border-navy-700 p-3">
              <p className="font-mono text-xs font-semibold mb-1">{s.host}{s.api && <span className="ml-2 font-sans text-gray-400">API</span>}</p>
              {s.headers_error ? <p className="text-xs text-red-500">{s.headers_error}</p>
                : s.headers && <CheckList checks={s.headers} />}
              {s.challenged && <p className="text-xs text-gray-400 mt-1">Cloudflare desafió la revisión: algunos resultados pueden quedar incompletos.</p>}
            </div>
          ))}
        </div>
      </Card>

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Correo</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">SPF, DKIM y DMARC de cada dominio: sin ellos cualquiera puede mandar mails haciéndose pasar por ustedes.</p></>}>
        <div className="grid gap-4 md:grid-cols-2">
          {zones.filter((z) => z.email?.length).map((z) => (
            <div key={z.zone} className="rounded-xl border border-gray-200 dark:border-navy-700 p-3">
              <p className="font-mono text-xs font-semibold mb-1">{z.zone}</p>
              <CheckList checks={z.email!} />
            </div>
          ))}
        </div>
        {!zones.some((z) => z.email?.length) && <p className="text-sm text-gray-400">Sin datos: hace falta leer el DNS de las zonas.</p>}
      </Card>

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Postura e integradores</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">Ajustes de Cloudflare que empeoraron y días en que un integrador se salió de su patrón habitual.</p></>}>
        {(data.posture_regressions ?? []).map((r, i) => (
          <Notice key={i} tone="warn"><b>{r.zone}</b> · {fmtWhen(r.at)}: {r.checks.map((c) => `${c.label} (${c.before} → ${c.now})`).join(", ")}</Notice>
        ))}
        {(data.integrators ?? []).map((s, i) => (
          <Notice key={`i${i}`} tone="warn">
            <b>{s.integrator} → {s.client}</b> · {s.day}: {s.reasons.join("; ")}
            {s.new_paths?.length ? <span className="block font-mono text-xs mt-1 break-all">{s.new_paths.map((p) => `${p.method} ${p.path} (${p.requests})`).join(", ")}</span> : null}
          </Notice>
        ))}
        {!(data.posture_regressions ?? []).length && !(data.integrators ?? []).length && <p className="text-sm text-gray-400">Nada fuera de lo normal.</p>}
      </Card>
    </div>
  );
}

function parseCountries(text: string): string[] {
  return Array.from(new Set(text.split(/[\s,;]+/).map((c) => c.trim().toUpperCase()).filter(Boolean)));
}

function WatchedRow({ e, onSaved }: { e: SecurityEndpoint; onSaved: () => void }) {
  const [label, setLabel] = useState(e.label ?? "");
  const [kind, setKind] = useState<SecurityKind>(e.kind ?? "public");
  const [countries, setCountries] = useState(e.custom_countries ? e.countries.join(", ") : "");
  const [msg, setMsg] = useState("");
  const dirty = label !== (e.label ?? "") || kind !== (e.kind ?? "public") || countries !== (e.custom_countries ? e.countries.join(", ") : "");
  const save = async () => {
    try {
      const list = parseCountries(countries);
      await updateSecurityWatched({ key: e.key, label: label || null, kind, countries: list.length ? list : null });
      setMsg("Guardado"); onSaved();
    } catch (err) { setMsg(extractError(err)); }
  };
  const remove = async () => {
    if (!window.confirm(`¿Dejar de vigilar ${e.url}? La historia guardada se conserva.`)) return;
    try { await deleteWatchedEndpoint(e.key); onSaved(); } catch (err) { setMsg(extractError(err)); }
  };
  return (
    <li className="py-3 grid gap-2 md:grid-cols-[1fr_10rem_12rem_auto] md:items-end">
      <div className="min-w-0">
        <p className="text-xs font-mono text-gray-500 dark:text-gray-400 truncate mb-1">{e.url}</p>
        <input className="field" value={label} onChange={(ev) => setLabel(ev.target.value)} placeholder="Nombre" />
      </div>
      <select className="field" value={kind} onChange={(ev) => setKind(ev.target.value as SecurityKind)} title={KIND_HINT[kind]}>
        {(Object.keys(KIND_LABEL) as SecurityKind[]).map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
      </select>
      <input className="field" value={countries} onChange={(ev) => setCountries(ev.target.value)} placeholder="Países: los generales" />
      <div className="flex gap-2 items-center">
        <button type="button" className="btn-primary !py-2" onClick={save} disabled={!dirty}>Guardar</button>
        <button type="button" className="btn-secondary" onClick={remove} title="Dejar de vigilar">✕</button>
        {msg && <span className="text-xs text-gray-500">{msg}</span>}
      </div>
    </li>
  );
}

function AllowCard({ endpoints, rules, onChange }: { endpoints: SecurityEndpoint[]; rules: SecurityAllowRule[]; onChange: () => void }) {
  const [type, setType] = useState<AllowType>("ip");
  const [value, setValue] = useState("");
  const [key, setKey] = useState("");
  const [days, setDays] = useState("");
  const [note, setNote] = useState("");
  const [err, setErr] = useState("");
  const label = (k: string | null) => !k ? "Todos" : endpoints.find((e) => e.key === k)?.label || k;
  const add = async () => {
    try {
      await addSecurityAllow({ type, value, endpoint_key: key || null, note, days: days ? Number(days) : null });
      setValue(""); setNote(""); setErr(""); onChange();
    } catch (e) { setErr(extractError(e)); }
  };
  const remove = async (id: number) => {
    try { await deleteSecurityAllow(id); onChange(); } catch (e) { setErr(extractError(e)); }
  };
  return (
    <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Tráfico conocido y silenciados</h3>
      <p className="text-xs text-gray-500 dark:text-gray-400">
        IPs y User-Agents que no cuentan en las anomalías (monitoreo, pruebas de carga, oficinas) y tipos de alerta silenciados.
        Las IPs de integradores ya se tienen en cuenta solas.
      </p></>}>
      {err && <Notice tone="error">{err}</Notice>}
      {rules.length > 0 && (
        <ul className="divide-y divide-gray-100 dark:divide-navy-700 text-sm">
          {rules.map((r) => {
            const expired = r.expires_at && new Date(r.expires_at) < new Date();
            return (
              <li key={r.id} className={`py-2 flex items-start gap-3 ${expired ? "opacity-50" : ""}`}>
                <span className="text-xs rounded-full bg-gray-100 dark:bg-navy-700 px-2 py-px shrink-0">{ALLOW_LABEL[r.type]}</span>
                <div className="min-w-0 flex-1">
                  <p className="font-mono text-xs break-all">{r.type === "kind" ? ANOMALY_KINDS[r.value] ?? r.value : r.value}</p>
                  <p className="text-xs text-gray-400">
                    {label(r.endpoint_key)} · {r.expires_at ? `${expired ? "venció" : "hasta"} ${when(r.expires_at)}` : "sin vencimiento"}
                    {r.note && ` · ${r.note}`} · {r.created_by}
                  </p>
                </div>
                <button type="button" className="btn-secondary !py-1 !px-2 text-xs" onClick={() => remove(r.id)}>Quitar</button>
              </li>
            );
          })}
        </ul>
      )}
      <div className="grid gap-2 md:grid-cols-[10rem_1fr_12rem_8rem] md:items-end">
        <div>
          <label className="field-label">Tipo</label>
          <select className="field" value={type} onChange={(e) => { setType(e.target.value as AllowType); setValue(""); }}>
            {(Object.keys(ALLOW_LABEL) as AllowType[]).map((t) => <option key={t} value={t}>{ALLOW_LABEL[t]}</option>)}
          </select>
        </div>
        <div>
          <label className="field-label">Valor</label>
          {type === "kind" ? (
            <select className="field" value={value} onChange={(e) => setValue(e.target.value)}>
              <option value="">Elegí…</option>
              {Object.entries(ANOMALY_KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          ) : (
            <input className="field" value={value} onChange={(e) => setValue(e.target.value)}
                   placeholder={type === "ip" ? "203.0.113.7" : "UptimeRobot (distingue mayúsculas)"} />
          )}
        </div>
        <div>
          <label className="field-label">Endpoint</label>
          <select className="field" value={key} onChange={(e) => setKey(e.target.value)}>
            <option value="">Todos</option>
            {endpoints.map((e) => <option key={e.key} value={e.key}>{e.label || e.url}</option>)}
          </select>
        </div>
        <div>
          <label className="field-label">Días</label>
          <input type="number" min={1} max={365} className="field" value={days} onChange={(e) => setDays(e.target.value)} placeholder="Siempre" />
        </div>
      </div>
      <div className="flex gap-2">
        <input className="field" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Nota (opcional): por qué" />
        <button type="button" className="btn-primary !py-2 shrink-0" onClick={add} disabled={!value.trim()}>Agregar</button>
      </div>
    </Card>
  );
}

function ConfigTab({ endpoints, onChange, allowRules, onAllowChange }: {
  endpoints: SecurityEndpoint[]; onChange: () => void; allowRules: SecurityAllowRule[]; onAllowChange: () => void;
}) {
  const [digest, setDigest] = useState("");
  const [report, setReport] = useState<SecurityReportPreview | null>(null);
  const [cfg, setCfg] = useState<SecurityConfig | null>(null);
  const [countries, setCountries] = useState("");
  const [msg, setMsg] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [url, setUrl] = useState("");
  const [label, setLabel] = useState("");
  const [kind, setKind] = useState<SecurityKind>("public");

  useEffect(() => {
    getSecurityConfig().then((c) => { setCfg(c); setCountries(c.countries.join(", ")); })
      .catch((e) => setMsg({ tone: "error", text: extractError(e) }));
  }, []);
  if (!cfg) return msg ? <Notice tone="error">{msg.text}</Notice> : <p className="text-sm text-gray-400">Cargando…</p>;

  const save = async () => {
    try {
      const saved = await saveSecurityConfig({ ...cfg, countries: parseCountries(countries) });
      setCfg(saved); setCountries(saved.countries.join(", "));
      setMsg({ tone: "info", text: "Configuración guardada." }); onChange();
    } catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };
  const test = async () => {
    try { await testSecurityNotify(); setMsg({ tone: "info", text: "Mensaje de prueba enviado." }); }
    catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };
  const preview = async () => {
    try { setDigest(await getSecurityDigestPreview()); } catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };
  const testDigest = async () => {
    try { await testSecurityDigest(); setMsg({ tone: "info", text: "Resumen enviado a Google Chat." }); }
    catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };
  const previewReport = async () => {
    try { setReport(await getSecurityReportPreview()); } catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };
  const testReport = async () => {
    try { await testSecurityReport(); setMsg({ tone: "info", text: "Resumen diario enviado a Google Chat." }); }
    catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };
  const toggleDay = (d: number) => setCfg({
    ...cfg, report_days: cfg.report_days.includes(d) ? cfg.report_days.filter((x) => x !== d) : [...cfg.report_days, d].sort(),
  });
  const slotsPerDay = (() => {
    const [h1, m1] = cfg.report_start.split(":").map(Number);
    const [h2, m2] = cfg.report_end.split(":").map(Number);
    const span = h2 * 60 + m2 - (h1 * 60 + m1);
    return span >= 0 && cfg.report_every > 0 ? Math.floor(span / cfg.report_every) + 1 : 0;
  })();
  const add = async () => {
    try {
      await addWatchedEndpoint(url, label || undefined, kind);
      setUrl(""); setLabel(""); setKind("public"); onChange();
    } catch (e) { setMsg({ tone: "error", text: extractError(e) }); }
  };

  return (
    <div className="space-y-4">
      {msg && <Notice tone={msg.tone === "error" ? "error" : "info"}>{msg.text}</Notice>}
      <Card title={<h3 className="font-semibold text-gray-900 dark:text-white">General</h3>}>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={cfg.enabled} onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })} />
          Revisar automáticamente cada 10 minutos y registrar incidentes
        </label>
        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <label className="field-label">Países donde operamos</label>
            <input className="field" value={countries} onChange={(e) => setCountries(e.target.value)} placeholder="AR, CO, PA, US" />
            <p className="text-xs text-gray-400 mt-1">
              {parseCountries(countries).map((c) => `${flag(c)} ${countryName(c)}`).join(" · ")} — el resto se marca como inesperado; Tor siempre alerta.
            </p>
          </div>
          <div>
            <label className="field-label">Severidad mínima para avisar</label>
            <select className="field" value={cfg.min_severity} onChange={(e) => setCfg({ ...cfg, min_severity: e.target.value as Severity })}>
              <option value="low">Baja (todo)</option><option value="medium">Media</option><option value="high">Solo alta</option>
            </select>
          </div>
          <label className="flex items-start gap-2 text-sm md:col-span-2">
            <input type="checkbox" className="mt-1" checked={cfg.uses_php} onChange={(e) => setCfg({ ...cfg, uses_php: e.target.checked })} />
            <span>Algún sitio vigilado usa PHP<span className="block text-xs text-gray-500 dark:text-gray-400">
              Dejalo sin marcar si no: así cualquier pedido a un archivo .php cuenta como sondeo, y la regla sugerida los bloquea.</span></span>
          </label>
          <div>
            <label className="field-label">Webhook de Google Chat</label>
            <input className="field" value={cfg.webhook_url} onChange={(e) => setCfg({ ...cfg, webhook_url: e.target.value })}
                   placeholder="https://chat.googleapis.com/v1/spaces/…" />
          </div>
          <div>
            <label className="field-label">URL del sitio (para el link del aviso)</label>
            <input className="field" value={cfg.base_url} onChange={(e) => setCfg({ ...cfg, base_url: e.target.value })} placeholder="https://deploy.ejemplo.com" />
          </div>
        </div>
        <div className="flex gap-2">
          <button type="button" className="btn-primary" onClick={save}>Guardar</button>
          <button type="button" className="btn-secondary" onClick={test} disabled={!cfg.webhook_url}>Probar aviso</button>
        </div>
      </Card>

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Resumen diario</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">
          Reporte detallado cada N minutos dentro de una franja: incidentes nuevos, abiertos y resueltos del período; por cada URL vigilada
          los últimos 15 min (pedidos, IPs, 4xx/5xx, scripts, países raros) y el acumulado de hoy contra lo habitual; escaneos por tipo
          con CVE; exposición (certificados, archivos, DNS, correo, integradores) e IPs reincidentes. El primero del día cubre la noche
          (y el lunes, el fin de semana).
        </p></>}>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={cfg.report_enabled} onChange={(e) => setCfg({ ...cfg, report_enabled: e.target.checked })} />
          Enviar el resumen diario a Google Chat
        </label>
        <div className="grid gap-4 grid-cols-3 md:max-w-lg">
          <div>
            <label className="field-label">Desde</label>
            <input type="time" className="field" value={cfg.report_start} onChange={(e) => setCfg({ ...cfg, report_start: e.target.value })} />
          </div>
          <div>
            <label className="field-label">Hasta</label>
            <input type="time" className="field" value={cfg.report_end} onChange={(e) => setCfg({ ...cfg, report_end: e.target.value })} />
          </div>
          <div>
            <label className="field-label">Cada (min)</label>
            <input type="number" min={15} max={720} step={5} className="field" value={cfg.report_every}
                   onChange={(e) => setCfg({ ...cfg, report_every: Number(e.target.value) })} />
          </div>
        </div>
        <div>
          <label className="field-label">Días</label>
          <div className="flex gap-1 flex-wrap">
            {WEEKDAYS.map((d, i) => (
              <button key={d} type="button" onClick={() => toggleDay(i)}
                      className={`px-2.5 py-1 rounded-lg text-xs border ${cfg.report_days.includes(i)
                        ? "bg-accent text-white border-accent" : "border-gray-200 dark:border-navy-700 text-gray-500"}`}>
                {d.slice(0, 3)}
              </button>
            ))}
          </div>
        </div>
        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <label className="field-label">Zona horaria</label>
            <select className="field" value={cfg.report_tz} onChange={(e) => setCfg({ ...cfg, report_tz: e.target.value })}>
              {["America/Argentina/Buenos_Aires", "America/Bogota", "America/Panama", "America/New_York", "UTC"].map((z) =>
                <option key={z} value={z}>{z.replace("America/", "").replace("Argentina/", "").replace("_", " ")}</option>)}
            </select>
          </div>
          <div>
            <label className="field-label">Webhook propio (opcional)</label>
            <input className="field" value={cfg.report_webhook} onChange={(e) => setCfg({ ...cfg, report_webhook: e.target.value })}
                   placeholder="Vacío = el mismo de las alertas" />
          </div>
        </div>
        <p className="text-xs text-gray-500 dark:text-gray-400">
          {slotsPerDay > 0 ? `${slotsPerDay} reportes por día, de ${cfg.report_start} a ${cfg.report_end}.` : "La franja no es válida."}
          {slotsPerDay > 12 && " Son muchos: conviene un webhook a un espacio aparte para no tapar las alertas."}
        </p>
        <div className="flex gap-2 flex-wrap">
          <button type="button" className="btn-primary" onClick={save}>Guardar</button>
          <button type="button" className="btn-secondary" onClick={previewReport}>Vista previa</button>
          <button type="button" className="btn-secondary" onClick={testReport} disabled={!cfg.webhook_url && !cfg.report_webhook}>Enviar ahora</button>
        </div>
        {report && (
          <div className="space-y-2">
            <p className="text-xs text-gray-500 dark:text-gray-400">
              Horarios: {report.slots.join(" · ")}
              {report.last?.last_slot && <> · último enviado {report.last.last_slot.slice(11)} ({report.last.last_slot.slice(0, 10)}){report.last.ok === false && " — Google Chat lo rechazó"}</>}
            </p>
            <pre className="text-xs bg-gray-50 dark:bg-navy-900 rounded-lg p-3 whitespace-pre-wrap">{report.text}</pre>
          </div>
        )}
      </Card>
      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">Resumen semanal</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">Al mismo webhook: incidentes de la semana, IPs reincidentes y puntaje de postura.</p></>}>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={cfg.digest_enabled} onChange={(e) => setCfg({ ...cfg, digest_enabled: e.target.checked })} />
          Enviar el resumen semanal a Google Chat
        </label>
        <div className="grid gap-4 grid-cols-2 md:max-w-md">
          <div>
            <label className="field-label">Día</label>
            <select className="field" value={cfg.digest_weekday} onChange={(e) => setCfg({ ...cfg, digest_weekday: Number(e.target.value) })}>
              {WEEKDAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
            </select>
          </div>
          <div>
            <label className="field-label">Hora (UTC)</label>
            <input type="time" className="field" value={cfg.digest_time} onChange={(e) => setCfg({ ...cfg, digest_time: e.target.value })} />
          </div>
        </div>
        <div className="flex gap-2 flex-wrap">
          <button type="button" className="btn-primary" onClick={save}>Guardar</button>
          <button type="button" className="btn-secondary" onClick={preview}>Vista previa</button>
          <button type="button" className="btn-secondary" onClick={testDigest} disabled={!cfg.webhook_url}>Enviar ahora</button>
        </div>
        {digest && <pre className="text-xs bg-gray-50 dark:bg-navy-900 rounded-lg p-3 whitespace-pre-wrap">{digest}</pre>}
      </Card>

      <AllowCard endpoints={endpoints} rules={allowRules} onChange={onAllowChange} />

      <Card title={<><h3 className="font-semibold text-gray-900 dark:text-white">URLs vigiladas</h3>
        <p className="text-xs text-gray-500 dark:text-gray-400">Las mismas que en Admin → Cloudflare. El tipo ajusta los umbrales; los países por URL reemplazan a los generales.</p></>}>
        <ul className="divide-y divide-gray-100 dark:divide-navy-700">
          {endpoints.map((e) => <WatchedRow key={e.key + (e.label ?? "") + (e.kind ?? "") + e.countries.join()} e={e} onSaved={onChange} />)}
        </ul>
        <div className="grid gap-2 md:grid-cols-[1fr_12rem_10rem_auto] md:items-end">
          <div>
            <label className="field-label">Nueva URL</label>
            <input className="field" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://tienda.com/api/login" />
          </div>
          <input className="field" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Nombre (opcional)" />
          <select className="field" value={kind} onChange={(e) => setKind(e.target.value as SecurityKind)}>
            {(Object.keys(KIND_LABEL) as SecurityKind[]).map((k) => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
          <button type="button" className="btn-primary !py-2" onClick={add} disabled={!url.trim()}>Agregar</button>
        </div>
        <p className="text-xs text-gray-400">{KIND_HINT[kind]}</p>
      </Card>
    </div>
  );
}

export default function SecurityPage() {
  const [tab, setTab] = useState<Tab>("anomalies");
  const [data, setData] = useState<SecurityOverview | null>(null);
  const [err, setErr] = useState("");

  const load = useCallback(() => {
    getSecurityOverview().then((d) => { setData(d); setErr(""); }).catch((e) => setErr(extractError(e)));
  }, []);
  useEffect(() => { load(); }, [load]);
  // Poll faster while a check runs, otherwise once a minute
  useEffect(() => {
    const t = setInterval(load, data?.running ? 4000 : 60000);
    return () => clearInterval(t);
  }, [load, data?.running]);

  const check = async () => {
    try { await runSecurityCheck(); setData((d) => d && { ...d, running: true }); } catch (e) { setErr(extractError(e)); }
  };
  const badge = useMemo(() => data?.open_incidents ?? 0, [data]);

  const [offenders, setOffenders] = useState<SecurityOffender[] | null>(null);
  const [allowRules, setAllowRules] = useState<SecurityAllowRule[]>([]);
  const loadOffenders = useCallback(() => { getSecurityOffenders(30).then(setOffenders).catch(() => {}); }, []);
  const loadAllow = useCallback(() => { getSecurityAllow().then(setAllowRules).catch(() => {}); }, []);
  useEffect(() => { loadOffenders(); loadAllow(); }, [loadOffenders, loadAllow]);
  const ctx = useMemo(() => {
    const now = new Date();
    return {
      offenders: new Map((offenders ?? []).map((o) => [o.ip, o.incidents])),
      allowed: new Set(allowRules.filter((r) => r.type === "ip" && (!r.expires_at || new Date(r.expires_at) > now)).map((r) => r.value)),
      allow: async (ip: string, days: number | null) => {
        try { await addSecurityAllow({ type: "ip", value: ip, days, note: "Permitida desde una lista" }); loadAllow(); loadOffenders(); }
        catch (e) { setErr(extractError(e)); }
      },
    };
  }, [offenders, allowRules, loadAllow, loadOffenders]);

  return (
    <AuthGuard allowedRoles={["admin"]} wide>
      <SecCtx.Provider value={ctx}>
      <div className="space-y-6">
        <div>
          <h1 className="text-2xl font-bold text-gray-900 dark:text-white mb-1">Seguridad</h1>
          <p className="text-gray-500 dark:text-gray-400 text-sm">Anomalías en las URLs vigiladas, incidentes y configuración de Cloudflare</p>
        </div>
        <div className="flex gap-1 bg-gray-100 dark:bg-navy-800 border border-gray-200 dark:border-navy-700 rounded-xl p-1 overflow-x-auto">
          {TABS.map((t) => (
            <button key={t.id} type="button" onClick={() => setTab(t.id)}
                    className={`px-4 py-2 rounded-lg text-sm font-medium transition whitespace-nowrap ${tab === t.id
                      ? "bg-accent text-white" : "text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white"}`}>
              {t.label}
              {t.id === "incidents" && badge > 0 && (
                <span className={`ml-1.5 text-[11px] rounded-full px-1.5 ${tab === t.id ? "bg-white/25" : "bg-red-500 text-white"}`}>{badge}</span>
              )}
            </button>
          ))}
        </div>
        {tab !== "panic" && <PanicBanner onOpen={() => setTab("panic")} />}
        {err && <Notice tone="error">{err}</Notice>}
        {tab === "panic" && <PanicTab />}
        {tab === "redirects" && <RedirectsTab />}
        {tab === "anomalies" && (data ? <AnomaliesTab data={data} onCheck={check} /> : !err && <p className="text-sm text-gray-400">Cargando…</p>)}
        {tab === "incidents" && <IncidentsTab onChange={() => { load(); loadOffenders(); }} />}
        {tab === "offenders" && <OffendersTab rows={offenders} onReload={loadOffenders} />}
        {tab === "ips" && <IpsTab />}
        {tab === "firewall" && <FirewallTab />}
        {tab === "geo" && <GeoTab />}
        {tab === "posture" && <PostureTab />}
        {tab === "exposure" && <ExposureTab />}
        {tab === "investigate" && <EndpointSecurity />}
        {tab === "config" && (data ? <ConfigTab endpoints={data.endpoints} onChange={load} allowRules={allowRules} onAllowChange={loadAllow} /> : null)}
      </div>
      </SecCtx.Provider>
    </AuthGuard>
  );
}
