"use client";

// "Enviar estadísticas del monitoreo": month-to-date integrator traffic, shown in a modal and
// e-mailed (server-side recipients, INTEGRATOR_REPORT_TO).
// Always one integrator (lighter Cloudflare queries):
// - On /landing/[slug]: that integrator on that client (GET /public/integrators/monthly).
// - In /admin → Integradores: summed over all its clients (GET /integrators/{id}/monthly).
// The server answers with what is stored and fetches missing days in the background
// (`syncing`): the modal polls until it is done.

import { useCallback, useEffect, useState } from "react";

const POLL_MS = 3000;
const MAX_POLLS = 60;   // ~3 min, then show whatever is stored
import { num, pctFmt } from "@/components/executive/parts";
import { fmtBytes } from "@/components/executive/cloudflare";
import {
  extractError, getIntegratorMonthly, sendIntegratorMonthly,
  type IntegratorMonthly, type MonthlyTarget,
} from "@/lib/api";

const muted = "text-gray-500 dark:text-gray-400";
const th = `py-2 pr-4 font-medium ${muted}`;
const td = "py-2 pr-4 tabular-nums text-right text-gray-700 dark:text-gray-300";
const dec = (v: number, d = 1) => v.toLocaleString("es-AR", { maximumFractionDigits: d });
const dm = (iso: string) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;

export function MonthlyStatsButton({ target, className = "btn-secondary" }: { target: MonthlyTarget; className?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} className={`${className} whitespace-nowrap`}>
        Enviar estadísticas del monitoreo
      </button>
      {open && <MonthlyStatsModal target={target} onClose={() => setOpen(false)} />}
    </>
  );
}

function Kpi({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: "down" }) {
  return (
    <div className="rounded-xl border border-gray-200 dark:border-navy-700 px-3 py-2.5">
      <dt className={`text-xs ${muted}`}>{label}</dt>
      <dd className={`text-lg font-semibold tabular-nums ${tone === "down" ? "text-down" : "text-gray-900 dark:text-white"}`}>{value}</dd>
      {hint && <dd className={`text-[11px] ${muted}`}>{hint}</dd>}
    </div>
  );
}

function Daily({ days }: { days: IntegratorMonthly["totals"]["daily"] }) {
  const max = Math.max(1, ...days.map((d) => d.requests));
  return (
    <div>
      <div className="flex items-end gap-[3px] h-20" role="img" aria-label="Requests por día">
        {days.map((d) => (
          <div key={d.day} className="flex-1 h-full flex items-end"
               title={`${dm(d.day)}: ${d.measured ? `${num(d.requests)} requests · ${fmtBytes(d.bytes)}` : "sin datos"}`}>
            <div className={`w-full rounded-t-sm ${d.measured ? "bg-blue-500/80 dark:bg-blue-400/80" : "bg-gray-200 dark:bg-navy-700 bg-[repeating-linear-gradient(45deg,transparent,transparent_2px,rgba(0,0,0,.06)_2px,rgba(0,0,0,.06)_4px)]"}`}
                 style={{ height: d.measured ? `${Math.max(2, (d.requests / max) * 100)}%` : "100%", opacity: d.measured ? 1 : 0.5 }} />
          </div>
        ))}
      </div>
      <div className={`flex justify-between text-[11px] ${muted} mt-1 tabular-nums`}>
        <span>{dm(days[0].day)}</span><span>{dm(days[days.length - 1].day)}</span>
      </div>
    </div>
  );
}

function csvCell(v: string | number) {
  const t = String(v);
  return /[;"\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
}

function downloadCsv(r: IntegratorMonthly) {
  const rows: (string | number)[][] = [
    ["Estadísticas de integradores", r.title], ["Período", `${r.from} a ${r.to} (${r.timezone})`], [],
    ["Integrador", "Cliente", "Requests", "Promedio por día", "Por minuto", "MB", "2xx", "3xx", "4xx", "5xx", "Tasa de error", "Días medidos"],
  ];
  for (const it of r.integrators) {
    const sc = it.status_classes;
    rows.push([it.name, r.scope === "client" ? r.title : "Todos", it.requests, it.avg_per_day, it.avg_per_min, it.mb,
               sc["2xx"], sc["3xx"], sc["4xx"], sc["5xx"], it.error_rate, it.days_measured]);
    if (r.scope === "integrator") {
      for (const c of it.clients) {
        const s = c.status_classes;
        rows.push([it.name, c.client_name, c.requests, c.avg_per_day, c.avg_per_min, c.mb,
                   s["2xx"], s["3xx"], s["4xx"], s["5xx"], c.error_rate, c.days_measured]);
      }
    }
  }
  rows.push([], ["Día", "Requests", "Bytes", "Con datos"]);
  for (const d of r.totals.daily) rows.push([d.day, d.requests, d.bytes, d.measured ? "sí" : "no"]);
  rows.push([], ["Código", "Requests"]);
  for (const s of r.totals.status_codes) rows.push([s.code, s.requests]);
  rows.push([], ["Integrador", "Método", "Path", "Requests", "Bytes", "4xx", "5xx"]);
  for (const it of r.integrators) for (const p of it.paths) rows.push([it.name, p.method, p.path, p.requests, p.bytes, p.errors_4xx, p.errors_5xx]);
  const text = "﻿" + rows.map((x) => x.map(csvCell).join(";")).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  a.download = `integradores-${r.title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}-${r.month}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function MonthlyStatsModal({ target, onClose }: { target: MonthlyTarget; onClose: () => void }) {
  const [data, setData] = useState<IntegratorMonthly | null>(null);
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const [sendError, setSendError] = useState("");

  // `target` is rebuilt on every parent render: key effects on its content.
  const key = JSON.stringify(target);
  const [polls, setPolls] = useState(0);
  useEffect(() => {
    let alive = true;
    const load = (n: number) => getIntegratorMonthly(JSON.parse(key))
      .then((r) => {
        if (!alive) return;
        setData(r); setError(""); setPolls(n);
        if (r.syncing && n < MAX_POLLS) timer = setTimeout(() => load(n + 1), POLL_MS);
      })
      .catch((e) => { if (alive) setError(extractError(e)); });
    let timer: ReturnType<typeof setTimeout> | undefined;
    load(0);
    return () => { alive = false; clearTimeout(timer); };
  }, [key]);
  const syncing = !!data?.syncing && polls < MAX_POLLS;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const send = useCallback(() => {
    setSending(true); setSendError(""); setSent(null);
    sendIntegratorMonthly(JSON.parse(key))
      .then((res) => { setData(res.report); setSent(res.to.join(", ")); })
      .catch((e) => setSendError(extractError(e)))
      .finally(() => setSending(false));
  }, [key]);

  const t = data?.totals;
  const unmeasured = data?.unmeasured_days.length ?? 0;
  return (
    <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={onClose}>
      <div role="dialog" aria-modal aria-labelledby="monthly-title"
           className="card w-full max-w-4xl max-h-[90vh] flex flex-col" onClick={(e) => e.stopPropagation()}>
        <div className="p-5 border-b border-gray-100 dark:border-navy-700 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 id="monthly-title" className="font-semibold text-gray-900 dark:text-white">
              Estadísticas del monitoreo · {data?.title ?? "…"}
            </h3>
            <p className={`text-xs ${muted} mt-1`}>
              {data
                ? <>{data.month_label}: del {dm(data.from)} al {dm(data.to)}{data.partial ? " (mes en curso, hasta ahora)" : ""} · horario UTC
                    {target.clientId != null ? " · en este cliente" : " · suma de todos sus clientes"}</>
                : "Cargando…"}
            </p>
          </div>
          <button type="button" onClick={onClose} className="text-gray-400 hover:text-gray-700 dark:hover:text-white text-xl leading-none" aria-label="Cerrar">×</button>
        </div>

        <div className="p-5 overflow-y-auto flex-1 space-y-5">
          {error && <p className="text-sm text-down">No se pudieron calcular las estadísticas: {error}</p>}
          {!data && !error && <div className="h-48 rounded-xl bg-gray-100 dark:bg-navy-700/40 motion-safe:animate-pulse" aria-busy />}
          {syncing && (
            <p className="text-sm rounded-xl border border-blue-200 dark:border-blue-900 bg-blue-50 dark:bg-blue-950/40 px-3 py-2 text-blue-800 dark:text-blue-200" aria-live="polite">
              <span className="inline-block h-2 w-2 rounded-full bg-blue-500 motion-safe:animate-pulse mr-2" />
              Trayendo {data!.pending_days} {data!.pending_days === 1 ? "día" : "días"} desde Cloudflare… los números se actualizan solos.
            </p>
          )}
          {data?.syncing && !syncing && (
            <p className={`text-sm ${muted}`}>Algunos días no terminaron de cargarse; se reintentan en la próxima hora. Abajo está lo que ya hay.</p>
          )}
          {data && !data.configured && <p className={`text-sm ${muted}`}>Cloudflare no está configurado, no hay tráfico para mostrar.</p>}
          {data && t && (
            <>
              <dl className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <Kpi label="Requests" value={num(t.requests)} hint={t.peak_day ? `pico ${dm(t.peak_day.day)}: ${num(t.peak_day.requests)}` : undefined} />
                <Kpi label="Promedio por día" value={dec(t.avg_per_day)} hint={`${dec(t.avg_per_min, 2)} por minuto`} />
                <Kpi label="Transferido" value={fmtBytes(t.bytes)} hint={t.requests ? `${fmtBytes(t.avg_bytes_per_request)} por request` : undefined} />
                <Kpi label="Errores" value={num(t.errors_4xx + t.errors_5xx)} hint={`${pctFmt(t.error_rate, 1)} · 5xx ${num(t.errors_5xx)}`}
                     tone={t.errors_5xx ? "down" : undefined} />
              </dl>

              <div className="flex flex-wrap gap-2 text-xs">
                {(["2xx", "3xx", "4xx", "5xx"] as const).map((c) => (
                  <span key={c} className="rounded-full border border-gray-200 dark:border-navy-700 px-2.5 py-0.5">
                    <span className="font-semibold text-gray-900 dark:text-white">{c}</span>{" "}
                    <span className="tabular-nums text-gray-700 dark:text-gray-300">{num(t.status_classes[c])}</span>
                  </span>
                ))}
                {t.status_codes.slice(0, 8).map((s) => (
                  <span key={s.code} className={`rounded-full bg-gray-100 dark:bg-navy-700 px-2.5 py-0.5 ${muted}`}>
                    <span className="font-mono">{s.code}</span> <span className="tabular-nums">{num(s.requests)}</span>
                  </span>
                ))}
              </div>

              {unmeasured > 0 && (
                <p className="text-xs rounded-lg bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-300 px-3 py-2">
                  {unmeasured} de {data.days_in_period} días sin datos: Cloudflare solo guarda los últimos días según el plan,
                  así que el detalle diario se guarda desde que se activó este reporte. Los promedios usan solo los días medidos.
                </p>
              )}
              {data.truncated && <p className={`text-xs ${muted}`}>Algún día superó el máximo de filas de Cloudflare; sus números pueden estar algo por debajo.</p>}

              <Daily days={t.daily} />

              <div className="overflow-x-auto">
                <table className="w-full text-sm text-left min-w-[640px]">
                  <thead>
                    <tr className="border-b border-gray-100 dark:border-navy-700">
                      <th className={th}>{data.scope === "client" ? "Integrador" : "Cliente"}</th>
                      <th className={`${th} text-right`}>Requests</th>
                      <th className={`${th} text-right`}>Prom./día</th>
                      <th className={`${th} text-right`}>Transferido</th>
                      <th className={`${th} text-right`}>2xx</th>
                      <th className={`${th} text-right`}>4xx</th>
                      <th className={`${th} text-right`}>5xx</th>
                      <th className={`${th} text-right`}>Días</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(data.scope === "client"
                      ? data.integrators.map((r) => ({ ...r, key: r.id }))
                      : data.integrators.flatMap((r) => r.clients.map((c) => ({ ...c, key: c.client_id, name: c.client_name })))
                    ).map((r) => (
                      <tr key={r.key} className="border-b border-gray-100 dark:border-navy-700/60 last:border-0">
                        <td className="py-2 pr-4 font-medium text-gray-900 dark:text-white">{r.name}</td>
                        <td className={td}>{num(r.requests)}</td>
                        <td className={td}>{dec(r.avg_per_day)}</td>
                        <td className={td}>{fmtBytes(r.bytes)}</td>
                        <td className={td}>{num(r.status_classes["2xx"])}</td>
                        <td className={td}>{num(r.errors_4xx)}</td>
                        <td className={`${td} ${r.errors_5xx ? "text-down font-medium" : ""}`}>{num(r.errors_5xx)}</td>
                        <td className={td}>{r.days_measured}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {data.integrators.some((r) => r.paths.length > 0) && (
                <div className="space-y-3">
                  <h4 className={`text-xs font-medium uppercase tracking-wide ${muted}`}>Endpoints más llamados</h4>
                  {data.integrators.filter((r) => r.paths.length).map((r) => (
                    <div key={r.id} className="overflow-x-auto">
                      {data.integrators.length > 1 && <p className="text-sm font-medium text-gray-900 dark:text-white mb-1">{r.name}</p>}
                      <table className="w-full text-sm text-left min-w-[560px]">
                        <tbody>
                          {r.paths.slice(0, 10).map((p) => (
                            <tr key={`${p.method} ${p.path}`} className="border-b border-gray-100 dark:border-navy-700/60 last:border-0">
                              <td className="py-1.5 pr-4 font-mono text-xs text-gray-700 dark:text-gray-200 break-all">
                                <span className={muted}>{p.method}</span> {p.path}
                              </td>
                              <td className={td}>{num(p.requests)}</td>
                              <td className={td}>{fmtBytes(p.bytes)}</td>
                              <td className={`${td} ${p.errors_5xx ? "text-down" : ""}`}>{num(p.errors_4xx + p.errors_5xx)} err.</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>

        <div className="p-4 border-t border-gray-100 dark:border-navy-700 flex flex-wrap items-center justify-end gap-3">
          <p className="mr-auto text-xs min-w-0" aria-live="polite">
            {sent && <span className="text-up">Enviado a {sent}</span>}
            {sendError && <span className="text-down">{sendError}</span>}
            {!sent && !sendError && data && !data.mail.configured && (
              <span className={muted}>El envío por correo no está configurado en el servidor (Postmark).</span>
            )}
          </p>
          <button type="button" onClick={() => data && downloadCsv(data)} disabled={!data} className="btn-secondary disabled:opacity-50">
            Descargar CSV
          </button>
          <button type="button" onClick={send} disabled={!data || sending || !data.mail.configured || data.syncing} className="btn-primary disabled:opacity-50">
            {sending ? "Enviando…" : `Enviar a ${data?.mail.to.join(", ") || "integradores"}`}
          </button>
        </div>
      </div>
    </div>
  );
}
