"use client";

import { useCallback, useEffect, useState } from "react";
import {
  getWatchedEndpoints, addWatchedEndpoint, deleteWatchedEndpoint, getEndpointSecurity, extractError,
  type WatchedEndpoint, type EndpointSecurity as Data, type EndpointIp,
} from "@/lib/api";
import { Sparkline, StatusBreakdown } from "@/components/landing/parts";

const WINDOWS = [
  { m: 15, label: "15 min" }, { m: 60, label: "1 h" }, { m: 360, label: "6 h" }, { m: 1440, label: "24 h" },
];
const REFRESH_SECONDS = 60;

const KIND_LABEL: Record<string, string> = {
  ai_crawler: "Crawler IA", search: "Buscador", script: "Script", datacenter: "Datacenter", bot: "Bot", browser: "Navegador",
};

const SUSPICION_STYLE: Record<EndpointIp["suspicion"], string> = {
  likely: "bg-red-50 text-red-600 border-red-200 dark:bg-red-900/30 dark:text-red-400 dark:border-red-800",
  possible: "bg-yellow-50 text-yellow-700 border-yellow-200 dark:bg-yellow-900/30 dark:text-yellow-400 dark:border-yellow-800",
  none: "bg-gray-50 text-gray-500 border-gray-200 dark:bg-navy-700/50 dark:text-gray-400 dark:border-navy-700",
};
const SUSPICION_LABEL = { likely: "Probable ataque", possible: "Sospechosa", none: "Normal" };

const n = (v: number) => v.toLocaleString("es-AR");
const pct = (v: number) => `${(v * 100).toLocaleString("es-AR", { maximumFractionDigits: 1 })}%`;
const time = (iso: string) => new Date(iso).toLocaleTimeString("es-AR", { hour: "2-digit", minute: "2-digit" });

function Stat({ label, value, hint, alert }: { label: string; value: string; hint?: string; alert?: boolean }) {
  return (
    <div className="rounded-xl border border-gray-200 dark:border-navy-700 bg-gray-50 dark:bg-navy-700/50 px-3 py-2.5">
      <p className="text-xs text-gray-500 dark:text-gray-400">{label}</p>
      <p className={`text-lg font-semibold tabular-nums ${alert ? "text-red-500" : "text-gray-900 dark:text-white"}`}>{value}</p>
      {hint && <p className="text-[11px] text-gray-400">{hint}</p>}
    </div>
  );
}

function KeyValues({ title, rows }: { title: string; rows: [string, number][] }) {
  if (!rows.length) return null;
  return (
    <div>
      <p className="text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">{title}</p>
      <ul className="space-y-0.5 text-xs">
        {rows.map(([k, v]) => (
          <li key={k} className="flex justify-between gap-3">
            <span className="font-mono text-gray-700 dark:text-gray-300 truncate">{k}</span>
            <span className="tabular-nums text-gray-900 dark:text-white">{n(v)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function IpRow({ ip }: { ip: EndpointIp }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <tr onClick={() => setOpen(o => !o)} className="border-t border-gray-200 dark:border-navy-700 cursor-pointer hover:bg-gray-50 dark:hover:bg-navy-700/40">
        <td className="py-1.5 pr-3">
          <span className={`inline-block text-[11px] px-2 py-0.5 rounded-full border whitespace-nowrap ${SUSPICION_STYLE[ip.suspicion]}`}>
            {SUSPICION_LABEL[ip.suspicion]}
          </span>
        </td>
        <td className="py-1.5 pr-3 font-mono text-gray-900 dark:text-white">{ip.ip}</td>
        <td className="py-1.5 pr-3 text-gray-500 dark:text-gray-400 whitespace-nowrap">{ip.country}{ip.asn ? ` · ${ip.asn}` : ""}</td>
        <td className="py-1.5 pr-3 text-gray-600 dark:text-gray-300">{KIND_LABEL[ip.kind] ?? ip.kind}{ip.kind !== "browser" && ip.label !== KIND_LABEL[ip.kind] ? ` · ${ip.label}` : ""}</td>
        <td className="py-1.5 pr-3 text-right tabular-nums font-semibold text-gray-900 dark:text-white">{n(ip.requests)}</td>
        <td className="py-1.5 pr-3 text-right tabular-nums">{n(ip.peak_rpm)}</td>
        <td className="py-1.5 pr-3 text-right tabular-nums">{n(ip.distinct_ids)}</td>
        <td className={`py-1.5 text-right tabular-nums ${ip.error_share >= 0.5 ? "text-red-500" : ""}`}>{pct(ip.error_share)}</td>
      </tr>
      {open && (
        <tr className="bg-gray-50 dark:bg-navy-700/40">
          <td colSpan={8} className="px-3 py-2 space-y-1 text-gray-600 dark:text-gray-300">
            {ip.reasons.length > 0 && <p><strong>Señales:</strong> {ip.reasons.join(" · ")}</p>}
            <p><strong>Status:</strong> {Object.entries(ip.status).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${k}: ${n(v)}`).join(" · ") || "—"}</p>
            <p><strong>Métodos:</strong> {Object.entries(ip.methods).map(([k, v]) => `${k}: ${n(v)}`).join(" · ") || "—"}</p>
            <p className="break-all"><strong>User agent:</strong> <span className="font-mono">{ip.user_agent || "(vacío)"}</span></p>
          </td>
        </tr>
      )}
    </>
  );
}

function Report({ d }: { d: Data }) {
  const [copied, setCopied] = useState(false);
  const fw = d.firewall;

  async function copyWaf() {
    if (!d.waf_expression) return;
    try { await navigator.clipboard.writeText(d.waf_expression); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { /* sin permisos */ }
  }

  if (d.requests === 0) {
    return (
      <div className="text-sm text-gray-600 dark:text-gray-300 space-y-2">
        <p>Sin requests a <span className="font-mono">{d.host}{d.path_prefix}*</span> en esta ventana.</p>
        {d.suggested_paths.length > 0 && (
          <div>
            <p className="text-xs text-gray-500">¿Quizás el path es otro? Paths con tráfico en ese host:</p>
            <KeyValues title="" rows={d.suggested_paths.map(p => [p.path, p.requests])} />
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        <Stat label="Requests" value={n(d.requests)} hint={`${n(d.rpm_avg)}/min prom · pico ${n(d.rpm_peak)}/min`} />
        <Stat label="IPs únicas" value={`${n(d.unique_ips)}${d.unique_ips_capped ? "+" : ""}`}
          hint={`${n(d.suspicious_ips)} sospechosas en el top`} alert={d.suspicious_ips > 0} />
        <Stat label="publicIds distintos" value={`${n(d.distinct_ids)}${d.distinct_ids_capped ? "+" : ""}`}
          hint="consultados en la ventana" />
        <Stat label="Errores 4xx" value={pct(d.error_4xx_share)} hint={`5xx: ${pct(d.error_5xx_share)}`} alert={d.error_4xx_share >= 0.3} />
      </div>

      {d.series.length > 1 && (
        <div>
          <p className="text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">
            Requests cada {d.bucket_minutes === 1 ? "minuto" : `${d.bucket_minutes} minutos`}
          </p>
          <Sparkline points={d.series} className="h-24 w-full text-accent" />
          <div className="mt-1 flex justify-between text-xs text-gray-400 tabular-nums">
            <span>{time(d.series[0].t)}</span><span>{time(d.series[d.series.length - 1].t)}</span>
          </div>
        </div>
      )}

      <div className="grid sm:grid-cols-3 gap-5">
        <div>
          <p className="text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">Respuestas</p>
          <StatusBreakdown status={d.status} total={d.requests} />
        </div>
        <KeyValues title="Status más frecuentes" rows={Object.entries(d.status_codes).map(([k, v]) => [k, v])} />
        <div className="space-y-3">
          <KeyValues title="Métodos" rows={Object.entries(d.methods)} />
          <KeyValues title="Países" rows={d.countries.slice(0, 6).map(c => [c.country, c.requests])} />
        </div>
      </div>

      <div>
        <p className="text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">IPs con más tráfico al endpoint (click para detalle)</p>
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-gray-600 dark:text-gray-300">
            <thead>
              <tr className="text-left text-gray-400">
                <th className="font-medium pb-1 pr-3">Riesgo</th>
                <th className="font-medium pb-1 pr-3">IP</th>
                <th className="font-medium pb-1 pr-3">Origen</th>
                <th className="font-medium pb-1 pr-3">Cliente</th>
                <th className="font-medium pb-1 pr-3 text-right">Requests</th>
                <th className="font-medium pb-1 pr-3 text-right">Pico/min</th>
                <th className="font-medium pb-1 pr-3 text-right">publicIds</th>
                <th className="font-medium pb-1 text-right">4xx</th>
              </tr>
            </thead>
            <tbody>{d.top_ips.map(ip => <IpRow key={ip.ip} ip={ip} />)}</tbody>
          </table>
        </div>
      </div>

      {d.waf_expression && (
        <div className="rounded-xl border border-red-200 dark:border-red-800 bg-red-50 dark:bg-red-900/20 p-3 space-y-2">
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs font-semibold text-red-600 dark:text-red-400">Regla WAF sugerida para las IPs de probable ataque</p>
            <button onClick={copyWaf} className="text-xs px-2.5 py-1 rounded-lg border border-red-200 dark:border-red-800 text-red-600 dark:text-red-400 hover:bg-red-100 dark:hover:bg-red-900/40">
              {copied ? "Copiada ✅" : "Copiar"}
            </button>
          </div>
          <pre className="text-[11px] font-mono whitespace-pre-wrap break-all text-gray-800 dark:text-gray-200">{d.waf_expression}</pre>
          <p className="text-[11px] text-gray-500 dark:text-gray-400">
            Cloudflare → Security → WAF → Custom rules → Edit expression, acción Block. El token de esta app es de solo lectura: la regla no se aplica desde acá.
          </p>
        </div>
      )}

      <div>
        <p className="text-xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">Firewall de Cloudflare sobre este endpoint</p>
        {fw === null ? (
          <p className="text-xs text-gray-400">El plan de la zona ({d.plan ?? "?"}) no expone eventos de firewall por API.</p>
        ) : fw.events === 0 ? (
          <p className="text-xs text-gray-500">Ninguna regla de Cloudflare actuó sobre este endpoint en la ventana: el tráfico llega al origen sin filtrar.</p>
        ) : (
          <div className="grid sm:grid-cols-3 gap-5">
            <KeyValues title={`Acciones (${n(fw.mitigated)} mitigados de ${n(fw.events)})`} rows={Object.entries(fw.by_action)} />
            <KeyValues title="Reglas" rows={fw.top_rules.map(r => [r.rule, r.requests])} />
            <KeyValues title="IPs frenadas" rows={fw.top_ips.map(i => [i.ip, i.requests])} />
          </div>
        )}
      </div>

      <p className="text-[11px] text-gray-400">
        Zona {d.zone} · {time(d.from)}–{time(d.to)} hora local · conteos muestreados por Cloudflare (aproximados)
        {!d.has_asn && " · plan sin datos de ASN"}.
      </p>
    </div>
  );
}

export default function EndpointSecurity() {
  const [watched, setWatched] = useState<WatchedEndpoint[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [minutes, setMinutes] = useState(60);
  const [data, setData] = useState<Data | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [auto, setAuto] = useState(true);
  const [form, setForm] = useState({ url: "", label: "" });

  useEffect(() => {
    getWatchedEndpoints().then(ws => { setWatched(ws); setSelected(s => s ?? ws[0]?.key ?? null); })
      .catch(err => setError(extractError(err)));
  }, []);

  const current = watched.find(w => w.key === selected) ?? null;

  const load = useCallback(async () => {
    if (!current) return;
    setLoading(true); setError("");
    try { setData(await getEndpointSecurity(current.url, minutes)); }
    catch (err: any) { setError(extractError(err)); setData(null); }
    finally { setLoading(false); }
  }, [current, minutes]);

  useEffect(() => { setData(null); load(); }, [load]);

  useEffect(() => {
    if (!auto || !current) return;
    const id = setInterval(load, REFRESH_SECONDS * 1000);
    return () => clearInterval(id);
  }, [auto, current, load]);

  async function handleAdd(e: React.FormEvent) {
    e.preventDefault(); setError("");
    try {
      const ws = await addWatchedEndpoint(form.url, form.label || undefined);
      setWatched(ws); setSelected(ws[ws.length - 1]?.key ?? null); setForm({ url: "", label: "" });
    } catch (err: any) { setError(extractError(err)); }
  }

  async function handleDelete(key: string) {
    if (!confirm("¿Dejar de monitorear este endpoint?")) return;
    const ws = await deleteWatchedEndpoint(key);
    setWatched(ws);
    if (selected === key) setSelected(ws[0]?.key ?? null);
  }

  return (
    <div className="card p-6 space-y-4">
      <div>
        <h2 className="font-semibold text-gray-900 dark:text-white">🛡️ Seguridad de endpoints</h2>
        <p className="text-sm text-gray-500 dark:text-gray-400">
          Tráfico a un endpoint puntual según Cloudflare: quién lo llama, a qué ritmo, cuántos ids distintos prueba y qué frena el firewall.
          Muestra IPs de usuarios reales, por eso es solo para admins y no sale nunca en la landing.
        </p>
      </div>

      <div className="flex flex-wrap gap-2">
        {watched.map(w => (
          <span key={w.key} className={`inline-flex items-center gap-1 rounded-xl border text-xs ${
            w.key === selected ? "border-accent bg-accent/10 text-gray-900 dark:text-white" : "border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300"}`}>
            <button onClick={() => setSelected(w.key)} className="pl-3 py-1.5 text-left">
              {w.label && <span className="font-semibold mr-1.5">{w.label}</span>}
              <span className="font-mono">{w.host}{w.path_prefix}*</span>
            </button>
            <button onClick={() => handleDelete(w.key)} title="Quitar" className="px-2 py-1.5 text-gray-400 hover:text-red-500">✕</button>
          </span>
        ))}
      </div>

      <form onSubmit={handleAdd} className="flex flex-wrap gap-2">
        <input className="field flex-1 min-w-[16rem] font-mono text-xs" required placeholder="https://api.dominio.io/payments/intentions/:publicId"
          value={form.url} onChange={e => setForm({ ...form, url: e.target.value })} />
        <input className="field w-48 text-xs" placeholder="Nombre (opcional)"
          value={form.label} onChange={e => setForm({ ...form, label: e.target.value })} />
        <button type="submit" className="btn-primary text-xs py-2 px-3">Agregar</button>
      </form>

      {current && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex gap-1 bg-gray-100 dark:bg-navy-800 border border-gray-200 dark:border-navy-700 rounded-xl p-1">
            {WINDOWS.map(w => (
              <button key={w.m} onClick={() => setMinutes(w.m)}
                className={`px-3 py-1 rounded-lg text-xs font-medium ${minutes === w.m ? "bg-accent text-white" : "text-gray-500 dark:text-gray-400"}`}>
                {w.label}
              </button>
            ))}
          </div>
          <button onClick={load} disabled={loading}
            className="text-xs py-1.5 px-3 rounded-xl border border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-navy-700">
            {loading ? "Consultando..." : "Actualizar"}
          </button>
          <label className="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400">
            <input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} /> Auto cada {REFRESH_SECONDS}s
          </label>
        </div>
      )}

      {error && <p className="text-red-500 text-sm">{error}</p>}
      {!data && loading && <p className="text-sm text-gray-400">Consultando Cloudflare…</p>}
      {data && <Report d={data} />}
    </div>
  );
}
