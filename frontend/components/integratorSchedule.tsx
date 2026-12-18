"use client";

/**
 * Admin → Integradores → "Envío periódico": e-mails each selected integrator's month-to-date
 * report on fixed days of the month (e.g. 10, 20 and the last day). Backend:
 * /integrators/report-schedule (config + scheduler job) and /report-schedule/run (send now).
 */
import { useEffect, useRef, useState } from "react";
import {
  extractError, getIntegratorReportSchedule, getIntegrators, runIntegratorReportSchedule, saveIntegratorReportSchedule,
  type Integrator, type IntegratorReportSchedule,
} from "@/lib/api";

const muted = "text-gray-500 dark:text-gray-400";
const DAYS = Array.from({ length: 28 }, (_, i) => String(i + 1));
const POLL_MS = 3000;
const btn2 = "px-5 py-2.5 rounded-xl border border-gray-200 dark:border-navy-700 text-sm font-semibold text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-navy-700 transition disabled:opacity-50";

const dayLabel = (d: string) => (d === "last" ? "último día" : d);
const sortDays = (ds: string[]) =>
  [...ds.filter((d) => d !== "last").sort((a, b) => Number(a) - Number(b)), ...(ds.includes("last") ? ["last"] : [])];

function fmtDate(iso: string | null | undefined) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("es-AR", { dateStyle: "medium", timeStyle: "short" });
}

/** "21:00" UTC → "18:00" in the browser's time zone (Argentina for the team). */
function localTime(utc: string) {
  const [h, m] = utc.split(":").map(Number);
  if (Number.isNaN(h) || Number.isNaN(m)) return "";
  const d = new Date(Date.UTC(2026, 0, 1, h, m));
  return d.toLocaleTimeString("es-AR", { hour: "2-digit", minute: "2-digit" });
}

export function ReportSchedule() {
  const [cfg, setCfg] = useState<IntegratorReportSchedule | null>(null);
  const [integrators, setIntegrators] = useState<Integrator[]>([]);
  const [busy, setBusy] = useState<"" | "save" | "run">("");
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const poll = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    getIntegratorReportSchedule().then(setCfg).catch((e) => setError(extractError(e)));
    getIntegrators().then(setIntegrators).catch(() => {});
    return () => { if (poll.current) clearTimeout(poll.current); };
  }, []);

  function watchRun() {
    poll.current = setTimeout(async () => {
      try {
        const s = await getIntegratorReportSchedule();
        setCfg((c) => (c ? { ...c, last_run: s.last_run, running: s.running, next_run: s.next_run } : s));
        if (s.running) return watchRun();
        setBusy("");
        const r = s.last_run;
        if (r) setMsg(r.errors.length ? "" : `Enviado: ${r.sent.length} reporte(s) ✅`);
      } catch (e) { setBusy(""); setError(extractError(e)); }
    }, POLL_MS);
  }

  async function save() {
    if (!cfg) return;
    setBusy("save"); setError(""); setMsg("");
    try {
      setCfg(await saveIntegratorReportSchedule(cfg));
      setMsg("Configuración guardada ✅");
      setTimeout(() => setMsg(""), 4000);
    } catch (e) { setError(extractError(e)); }
    finally { setBusy(""); }
  }

  async function runNow() {
    setBusy("run"); setError(""); setMsg("");
    try {
      await runIntegratorReportSchedule();
      setCfg((c) => (c ? { ...c, running: true } : c));
      watchRun();
    } catch (e) { setBusy(""); setError(extractError(e)); }
  }

  if (!cfg) return error ? <p className="text-red-500 text-sm">{error}</p> : <p className="text-gray-400 text-sm">Cargando…</p>;

  const toggleDay = (d: string) =>
    setCfg({ ...cfg, days: sortDays(cfg.days.includes(d) ? cfg.days.filter((x) => x !== d) : [...cfg.days, d]) });
  const linked = integrators.filter((i) => i.active && i.clients.length > 0);
  const all = cfg.integrator_ids.length === 0;
  const toggleIntegrator = (id: number) => {
    const ids = cfg.integrator_ids.includes(id) ? cfg.integrator_ids.filter((x) => x !== id) : [...cfg.integrator_ids, id];
    setCfg({ ...cfg, integrator_ids: ids });
  };
  const chip = (on: boolean) =>
    `rounded-lg px-2.5 py-1 text-sm tabular-nums transition border ${on
      ? "bg-accent border-accent text-white"
      : "border-gray-200 dark:border-navy-700 text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-navy-700"}`;
  const last = cfg.last_run;
  const running = busy === "run" || !!cfg.running;

  return (
    <form onSubmit={(e) => { e.preventDefault(); save(); }} className="card p-6 space-y-6">
      <div>
        <h2 className="font-semibold text-gray-900 dark:text-white">Envío periódico de estadísticas</h2>
        <p className={`text-sm ${muted} mt-1`}>
          En los días elegidos se manda por mail el reporte del mes en curso de cada integrador (uno por integrador, sumando sus clientes),
          igual al botón &ldquo;Enviar estadísticas del monitoreo&rdquo;. Antes de enviar se completan los días que falten desde Cloudflare.
        </p>
      </div>

      {(!cfg.mail?.configured || !cfg.cloudflare) && (
        <p className="rounded-xl border border-amber-300 bg-amber-50 dark:bg-amber-900/20 dark:border-amber-700 px-4 py-3 text-sm text-amber-800 dark:text-amber-200">
          {!cfg.mail?.configured && "El envío de correo (Postmark) no está configurado en el servidor. "}
          {!cfg.cloudflare && "Cloudflare no está configurado."}
        </p>
      )}

      <div>
        <label className="field-label">Días del mes</label>
        <div className="flex flex-wrap gap-1.5">
          {DAYS.map((d) => (
            <button key={d} type="button" aria-pressed={cfg.days.includes(d)} onClick={() => toggleDay(d)} className={`${chip(cfg.days.includes(d))} w-10`}>{d}</button>
          ))}
          <button type="button" aria-pressed={cfg.days.includes("last")} onClick={() => toggleDay("last")} className={chip(cfg.days.includes("last"))}>Último día</button>
        </div>
        <p className={`text-xs ${muted} mt-2`}>
          {cfg.days.length ? `Se envía el ${cfg.days.map(dayLabel).join(", ")} de cada mes.` : "Ningún día elegido."}
          {" "}Del 29 al 31 no existen todos los meses: para fin de mes usá &ldquo;Último día&rdquo;.
        </p>
      </div>

      <div className="max-w-xs">
        <label className="field-label">Hora (UTC)</label>
        <input className="field" type="time" value={cfg.time} onChange={(e) => setCfg({ ...cfg, time: e.target.value })} />
        <p className={`text-xs ${muted} mt-1`}>{localTime(cfg.time)} en tu hora local.</p>
      </div>

      <div>
        <label className="field-label">Integradores</label>
        <div className="flex flex-wrap gap-1.5">
          <button type="button" aria-pressed={all} onClick={() => setCfg({ ...cfg, integrator_ids: [] })} className={chip(all)}>Todos</button>
          {linked.map((i) => (
            <button key={i.id} type="button" aria-pressed={cfg.integrator_ids.includes(i.id)} onClick={() => toggleIntegrator(i.id)}
                    className={chip(cfg.integrator_ids.includes(i.id))}>{i.name}</button>
          ))}
        </div>
        <p className={`text-xs ${muted} mt-2`}>
          {all ? `Todos los integradores activos vinculados a un cliente (${linked.length}).` : `${cfg.integrator_ids.length} seleccionado(s).`}
          {cfg.mail?.to?.length ? ` Destinatarios: ${cfg.mail.to.join(", ")}.` : ""}
        </p>
      </div>

      <div className="flex items-center gap-3">
        <button type="button" role="switch" aria-checked={cfg.enabled} aria-label="Envío periódico activo"
          onClick={() => setCfg({ ...cfg, enabled: !cfg.enabled })}
          className={`relative w-11 h-6 rounded-full transition-colors ${cfg.enabled ? "bg-green-500" : "bg-gray-300 dark:bg-gray-600"}`}>
          <span className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow transition-transform ${cfg.enabled ? "translate-x-5" : ""}`} />
        </button>
        <span className="text-sm text-gray-600 dark:text-gray-300">
          {cfg.enabled ? "Envío periódico activo" : "Envío periódico desactivado"}
          {cfg.enabled && cfg.next_run && <span className={muted}> · próximo: {fmtDate(cfg.next_run)}</span>}
        </span>
      </div>

      {error && <p className="text-red-500 text-sm">{error}</p>}
      {msg && <p className="text-green-500 text-sm">{msg}</p>}

      <div className="flex gap-3 flex-wrap">
        <button type="submit" disabled={!!busy} className="btn-primary">{busy === "save" ? "Guardando..." : "Guardar"}</button>
        <button type="button" disabled={!!busy || running || !cfg.mail?.configured} onClick={runNow} className={btn2}>
          {running ? "Enviando… (puede tardar unos minutos)" : "📨 Enviar ahora"}
        </button>
      </div>

      {last && (
        <div className="rounded-xl border border-gray-200 dark:border-navy-700 p-4 text-sm space-y-1">
          <p className="text-gray-700 dark:text-gray-200">
            <span className={muted}>Último envío{last.manual ? " (manual)" : ""}: </span>{fmtDate(last.at)}
          </p>
          <p className="text-gray-700 dark:text-gray-200">
            <span className={muted}>Enviados: </span>{last.sent.length ? last.sent.join(", ") : "ninguno"}
          </p>
          {last.errors.map((e) => <p key={e} className="text-red-500">{e}</p>)}
        </div>
      )}
    </form>
  );
}
