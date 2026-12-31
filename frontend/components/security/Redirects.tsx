"use client";
// /security → Redirects: old URLs that still get hit (e.g. /payments/v1) are sent somewhere harmless by a
// Cloudflare Single Redirect, before the request reaches the origin. See backend api/endpoints/security_redirects.py.
import { useCallback, useEffect, useState } from "react";
import {
  createRedirect, deleteRedirect, extractError, getRedirectHits, getRedirects, saveRedirectsConfig, updateRedirect,
  type RedirectHits, type RedirectInput, type RedirectsOverview, type SecurityRedirect,
} from "@/lib/api";

const when = (iso: string) => new Date(iso).toLocaleString("es-AR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
const n = (v: number) => v.toLocaleString("es-AR");

const STATE: Record<string, { label: string; cls: string }> = {
  active: { label: "Redirigiendo", cls: "text-green-600 dark:text-green-400" },
  outdated: { label: "Desactualizada en Cloudflare: guardá de nuevo", cls: "text-orange-600 dark:text-orange-400" },
  disabled: { label: "Desactivada a mano en Cloudflare", cls: "text-orange-600 dark:text-orange-400" },
  missing: { label: "Sin regla en Cloudflare", cls: "text-gray-500" },
};
const ACTION: Record<string, string> = { create: "Creó", update: "Modificó", enable: "Activó", disable: "Pausó", delete: "Borró" };

function Box({ tone, children }: { tone: "error" | "warn" | "info" | "ok"; children: React.ReactNode }) {
  const style = {
    info: "bg-gray-50 dark:bg-navy-700/50 border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300",
    warn: "bg-yellow-50 dark:bg-yellow-900/30 border-yellow-200 dark:border-yellow-800 text-yellow-700 dark:text-yellow-400",
    error: "bg-red-50 dark:bg-red-900/30 border-red-200 dark:border-red-800 text-red-600 dark:text-red-400",
    ok: "bg-green-50 dark:bg-green-900/30 border-green-200 dark:border-green-800 text-green-700 dark:text-green-400",
  }[tone];
  return <div className={`rounded-xl border px-4 py-3 text-sm ${style}`}>{children}</div>;
}

const EMPTY: RedirectInput = { source: "", match: "prefix", target: "", status_code: 301, preserve_query: false, enabled: true, note: "" };
const toInput = (r: SecurityRedirect): RedirectInput => ({
  source: `${r.host}${r.path}`, match: r.match, target: r.target, status_code: r.status_code,
  preserve_query: r.preserve_query, enabled: r.enabled, note: r.note,
});

function Form({ data, initial, editing, onCancel, onSaved }: {
  data: RedirectsOverview; initial: RedirectInput; editing: SecurityRedirect | null; onCancel?: () => void; onSaved: (msg: string) => void;
}) {
  const [f, setF] = useState<RedirectInput>(initial);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const set = (k: keyof RedirectInput) => (v: string | number | boolean) => setF((x) => ({ ...x, [k]: v }));
  const presets: [string, string][] = [
    ["A la nada (127.0.0.1)", data.config.nowhere],
    ...(data.config.maintenance_page ? [["Placa de mantenimiento", data.config.maintenance_page] as [string, string]] : []),
  ];

  const submit = async () => {
    setBusy(true); setErr("");
    try {
      if (editing) { await updateRedirect(editing.id, f); onSaved("Redirect guardado"); }
      else { await createRedirect(f); onSaved("Redirect creado en Cloudflare"); setF(EMPTY); }
    } catch (e) { setErr(extractError(e)); } finally { setBusy(false); }
  };

  return (
    <div className="space-y-3">
      <div className="grid gap-3 md:grid-cols-2">
        <label className="block">
          <span className="field-label">URL vieja que consumen</span>
          <input className="field font-mono" list="redirect-hosts" value={f.source} onChange={(e) => set("source")(e.target.value)}
                 placeholder="api.tienda.com/payments/v1" />
          <datalist id="redirect-hosts">{data.hosts.map((h) => <option key={h} value={`${h}/`} />)}</datalist>
        </label>
        <label className="block">
          <span className="field-label">Redirigir a {data.config.default_target && !f.target && <span className="text-gray-400">(vacío = {data.config.default_target})</span>}</span>
          <input className="field font-mono" value={f.target} onChange={(e) => set("target")(e.target.value)}
                 placeholder={data.config.default_target || "https://…"} />
          <span className="flex gap-2 mt-1 flex-wrap">
            {presets.map(([l, v]) => (
              <button key={v} type="button" className="text-[11px] text-accent" onClick={() => set("target")(v)}>{l}</button>
            ))}
          </span>
        </label>
      </div>
      <div className="flex gap-4 flex-wrap items-end text-sm">
        <label className="block">
          <span className="field-label">Qué cubre</span>
          <select className="field !w-auto" value={f.match} onChange={(e) => set("match")(e.target.value)}>
            <option value="prefix">Esa URL y todo lo que cuelga (/payments/v1/…)</option>
            <option value="exact">Solo esa URL exacta</option>
          </select>
        </label>
        <label className="block">
          <span className="field-label">Código</span>
          <select className="field !w-auto" value={f.status_code} onChange={(e) => set("status_code")(Number(e.target.value))}>
            <option value={301}>301 · permanente</option>
            <option value={302}>302 · temporal</option>
            <option value={308}>308 · permanente (mantiene POST)</option>
            <option value={307}>307 · temporal (mantiene POST)</option>
          </select>
        </label>
        <label className="flex items-center gap-2 pb-2">
          <input type="checkbox" checked={f.preserve_query} onChange={(e) => set("preserve_query")(e.target.checked)} />
          Pasar el ?query al destino
        </label>
        {editing && (
          <label className="flex items-center gap-2 pb-2">
            <input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled")(e.target.checked)} />
            Activo
          </label>
        )}
      </div>
      <label className="block">
        <span className="field-label">Nota (por qué se redirige)</span>
        <input className="field" value={f.note} onChange={(e) => set("note")(e.target.value)} placeholder="API de pagos v1 dada de baja en 2024" />
      </label>
      {err && <Box tone="error">{err}</Box>}
      <div className="flex gap-2">
        <button type="button" className="btn-primary" onClick={submit} disabled={busy || !f.source.trim()}>
          {busy ? "Guardando…" : editing ? "Guardar" : "Crear redirect"}
        </button>
        {onCancel && <button type="button" className="btn-secondary" onClick={onCancel} disabled={busy}>Cancelar</button>}
      </div>
    </div>
  );
}

function Hits({ id }: { id: number }) {
  const [h, setH] = useState<RedirectHits | null>(null);
  useEffect(() => { getRedirectHits(id).then(setH).catch((e) => setH({ error: extractError(e) })); }, [id]);
  if (!h) return <span className="text-xs text-gray-400">…</span>;
  if (h.error) return <span className="text-xs text-gray-400" title={h.error}>sin datos</span>;
  return (
    <span className="text-xs" title={Object.entries(h.statuses ?? {}).map(([s, c]) => `${s}: ${n(c)}`).join(" · ")}>
      <span className="tabular-nums font-medium">{n(h.requests ?? 0)}</span> req · {n(h.ips ?? 0)} IPs
      <span className="text-gray-400"> ({h.hours} h)</span>
      {!!h.requests && <p className="text-gray-400">{n(h.redirected ?? 0)} ya redirigidas</p>}
    </span>
  );
}

export default function RedirectsTab() {
  const [data, setData] = useState<RedirectsOverview | null>(null);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [editing, setEditing] = useState<SecurityRedirect | null>(null);
  const [confirmDel, setConfirmDel] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const [defTarget, setDefTarget] = useState("");

  const load = useCallback(() => {
    getRedirects().then((d) => { setData(d); setDefTarget(d.config.default_target); }).catch((e) => setErr(extractError(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const done = (msg: string) => { setOk(msg); setErr(""); setEditing(null); load(); };
  const toggle = async (r: SecurityRedirect) => {
    setBusy(r.id); setErr("");
    try { await updateRedirect(r.id, { ...toInput(r), enabled: !r.enabled }); done(r.enabled ? "Redirect pausado" : "Redirect activado"); }
    catch (e) { setErr(extractError(e)); load(); } finally { setBusy(null); }
  };
  const remove = async (r: SecurityRedirect) => {
    setBusy(r.id); setErr("");
    try { await deleteRedirect(r.id); setConfirmDel(null); done("Redirect borrado de Cloudflare"); }
    catch (e) { setErr(extractError(e)); } finally { setBusy(null); }
  };
  const saveDefault = async () => {
    try { await saveRedirectsConfig(defTarget); done("Destino por defecto guardado"); } catch (e) { setErr(extractError(e)); }
  };

  if (!data) return err ? <Box tone="error">{err}</Box> : <p className="text-sm text-gray-400">Cargando…</p>;

  return (
    <div className="space-y-4">
      <p className="text-sm text-gray-500 dark:text-gray-400 max-w-3xl">
        URLs viejas que ya no sirven pero que siguen recibiendo tráfico (por ejemplo un <span className="font-mono">/payments/v1</span> dado
        de baja). Cada una se redirige en Cloudflare, así esas requests no llegan nunca al servidor. &quot;A la nada&quot; manda al cliente a su
        propia máquina (127.0.0.1), y ahí no le responde nadie. Las reglas se agregan después de las que ya tiene la zona; la del antipánico
        sigue siendo la primera.
      </p>
      {!data.configured && <Box tone="warn">Cloudflare no está configurado.</Box>}
      {err && <Box tone="error">{err}</Box>}
      {ok && <Box tone="ok">{ok}</Box>}
      {data.live_error && <Box tone="warn">No se pudo leer el estado en Cloudflare: {data.live_error}</Box>}

      <div className="card p-4 space-y-3">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Nuevo redirect</h3>
        <Form key={data.config.default_target} data={data} initial={EMPTY} editing={null} onSaved={done} />
      </div>

      <div className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-xs text-gray-400 text-left">
            <tr><th className="py-2 px-3 font-medium">URL vieja</th><th className="px-3 font-medium">Redirige a</th>
              <th className="px-3 font-medium">Estado</th><th className="px-3 font-medium">Le pegan</th><th /></tr>
          </thead>
          <tbody>
            {data.items.map((r) => (
              <tr key={r.id} className="border-t border-gray-100 dark:border-navy-700 align-top">
                {editing?.id === r.id ? (
                  <td colSpan={5} className="p-3">
                    <Form data={data} initial={toInput(r)} editing={r} onCancel={() => setEditing(null)} onSaved={done} />
                  </td>
                ) : (
                  <>
                    <td className="py-2 px-3">
                      <span className="font-mono break-all">{r.host}{r.path}{r.match === "prefix" && <span className="text-gray-400">/*</span>}</span>
                      {r.note && <p className="text-xs text-gray-500 dark:text-gray-400">{r.note}</p>}
                      <p className="text-[11px] text-gray-400">Creado {when(r.created_at)} por {r.created_by}</p>
                    </td>
                    <td className="px-3">
                      <span className="font-mono text-xs break-all">{r.target}</span>
                      <p className="text-[11px] text-gray-400">{r.status_code}{r.preserve_query && " · pasa el ?query"}</p>
                    </td>
                    <td className="px-3 text-xs">
                      {!r.enabled ? <span className="text-gray-500">Pausado</span>
                        : r.state ? <span className={STATE[r.state].cls}>{STATE[r.state].label}</span>
                        : <span className="text-gray-400">—</span>}
                      {r.zone && <p className="text-gray-400">{r.zone}{r.position && ` · regla ${r.position} de ${r.zone_rules}`}</p>}
                      {(r.error || r.live_error) && <p className="text-red-500">{r.error || r.live_error}</p>}
                    </td>
                    <td className="px-3"><Hits id={r.id} /></td>
                    <td className="px-3 text-right whitespace-nowrap space-x-3 text-xs">
                      {confirmDel === r.id ? (
                        <>
                          <span className="text-gray-500">¿Borrar?</span>
                          <button type="button" className="text-red-600" disabled={busy === r.id} onClick={() => remove(r)}>Sí, borrar</button>
                          <button type="button" className="text-gray-400" onClick={() => setConfirmDel(null)}>No</button>
                        </>
                      ) : (
                        <>
                          <button type="button" className="text-accent" disabled={busy === r.id} onClick={() => toggle(r)}>
                            {busy === r.id ? "…" : r.enabled ? "Pausar" : "Activar"}
                          </button>
                          <button type="button" className="text-accent" onClick={() => setEditing(r)}>Editar</button>
                          <button type="button" className="text-red-600" onClick={() => setConfirmDel(r.id)}>Borrar</button>
                        </>
                      )}
                    </td>
                  </>
                )}
              </tr>
            ))}
            {!data.items.length && <tr><td colSpan={5} className="py-4 px-3 text-gray-500">Todavía no hay redirects.</td></tr>}
          </tbody>
        </table>
      </div>

      <div className="card p-4 space-y-3">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Configuración</h3>
        <label className="block">
          <span className="field-label">Destino por defecto (se usa cuando un redirect no tiene destino propio)</span>
          <div className="flex gap-2">
            <input className="field font-mono" value={defTarget} onChange={(e) => setDefTarget(e.target.value)} placeholder={data.config.nowhere} />
            <button type="button" className="btn-secondary shrink-0" onClick={saveDefault}>Guardar</button>
          </div>
        </label>
        <p className="text-xs text-gray-500 dark:text-gray-400">
          Usa el mismo permiso del token que el antipánico (<b>Zone → Single Redirect → Edit</b>). El plan Free permite 10 reglas de
          redirect por zona, contando la del antipánico. El host tiene que estar proxied (nube naranja). 301 y 308 quedan guardados en
          el navegador de quien los recibe; si después vas a volver a usar la URL, mejor 302.
        </p>
      </div>

      {data.log.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Historial</h3>
          <div className="card overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-gray-400 text-left">
                <tr><th className="py-2 px-3 font-medium">Cuándo</th><th className="px-3 font-medium">Acción</th>
                  <th className="px-3 font-medium">URL</th><th className="px-3 font-medium">Por</th></tr>
              </thead>
              <tbody>
                {data.log.map((l, i) => (
                  <tr key={i} className="border-t border-gray-100 dark:border-navy-700 align-top">
                    <td className="py-2 px-3 text-xs whitespace-nowrap">{when(l.at)}</td>
                    <td className="px-3 text-xs">{ACTION[l.action] ?? l.action}{l.error && <p className="text-red-500">{l.error}</p>}</td>
                    <td className="px-3 text-xs font-mono break-all">{l.source} → {l.target}</td>
                    <td className="px-3 text-xs">{l.by}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
