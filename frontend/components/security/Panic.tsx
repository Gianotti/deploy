"use client";
// /security → Antipánico: per client, redirect the whole store (site + API hosts) to the public
// maintenance page through a Cloudflare redirect rule, and undo it. See backend api/endpoints/panic.py.
import { useCallback, useEffect, useState } from "react";
import {
  activatePanic, deactivatePanic, extractError, getPanic, savePanicConfig,
  type PanicClient, type PanicOverview,
} from "@/lib/api";

const PAGE_DEFAULT = "Estamos haciendo tareas de mantenimiento. Volvé a intentar en unos minutos.";

const when = (iso: string) => new Date(iso).toLocaleString("es-AR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

const ZONE_STATE: Record<string, { label: string; cls: string }> = {
  active: { label: "redirigiendo", cls: "text-red-600 dark:text-red-400" },
  outdated: { label: "redirigiendo (regla desactualizada: volvé a activar)", cls: "text-orange-600 dark:text-orange-400" },
  disabled: { label: "regla desactivada a mano en Cloudflare", cls: "text-gray-500" },
  missing: { label: "normal", cls: "text-green-600 dark:text-green-400" },
};

function Box({ tone, children }: { tone: "error" | "warn" | "info"; children: React.ReactNode }) {
  const style = {
    info: "bg-gray-50 dark:bg-navy-700/50 border-gray-200 dark:border-navy-700 text-gray-600 dark:text-gray-300",
    warn: "bg-yellow-50 dark:bg-yellow-900/30 border-yellow-200 dark:border-yellow-800 text-yellow-700 dark:text-yellow-400",
    error: "bg-red-50 dark:bg-red-900/30 border-red-200 dark:border-red-800 text-red-600 dark:text-red-400",
  }[tone];
  return <div className={`rounded-xl border px-4 py-3 text-sm ${style}`}>{children}</div>;
}

function Dialog({ client, mode, defaultMessage, onClose, onDone }: {
  client: PanicClient; mode: "on" | "off"; defaultMessage: string; onClose: () => void; onDone: (msg: string) => void;
}) {
  const [confirm, setConfirm] = useState("");
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const on = mode === "on";
  const ok = !on || confirm.trim().replace(/\s+/g, " ").toLowerCase() === client.name.trim().replace(/\s+/g, " ").toLowerCase();

  const submit = async () => {
    setBusy(true); setErr("");
    try {
      if (on) {
        const r = await activatePanic(client.id, { confirm, reason, message });
        onDone(r.errors.length ? `Activado con errores: ${r.errors.join(" · ")}` : `Antipánico activado en ${client.name}`);
      } else {
        await deactivatePanic(client.id, reason);
        onDone(`${client.name} volvió a la normalidad`);
      }
    } catch (e) { setErr(extractError(e)); setBusy(false); }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={() => !busy && onClose()}>
      <div className="card w-full max-w-lg p-5 space-y-4" onClick={(e) => e.stopPropagation()}>
        <div>
          <h3 className={`text-lg font-semibold ${on ? "text-red-600 dark:text-red-400" : "text-gray-900 dark:text-white"}`}>
            {on ? `Activar antipánico en ${client.name}` : `Volver a la normalidad: ${client.name}`}
          </h3>
          <p className="text-sm text-gray-500 dark:text-gray-400 mt-1">
            {on
              ? "Todo el tráfico de estos hosts va a ir a la placa de mantenimiento (redirect 302 en Cloudflare), incluida la API: los integradores también dejan de funcionar."
              : "Se quitan los redirects de Cloudflare y la tienda vuelve a atender en unos segundos."}
          </p>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {client.hosts.map((h) => <span key={h} className="font-mono text-xs rounded bg-gray-100 dark:bg-navy-800 px-2 py-0.5">{h}</span>)}
        </div>
        {on && client.target && (
          <p className="text-xs text-gray-500 dark:text-gray-400">
            Destino: <a className="text-accent font-mono break-all" href={client.target} target="_blank" rel="noreferrer">{client.target}</a>
          </p>
        )}
        <label className="block">
          <span className="field-label">Motivo {on ? "(queda registrado y va a Google Chat)" : "(opcional)"}</span>
          <input className="field" value={reason} onChange={(e) => setReason(e.target.value)} placeholder={on ? "Ej.: defacement en la home" : "Ej.: incidente resuelto"} />
        </label>
        {on && (
          <>
            <label className="block">
              <span className="field-label">Mensaje de la placa (opcional)</span>
              <textarea className="field" rows={2} value={message} onChange={(e) => setMessage(e.target.value)} placeholder={defaultMessage} />
            </label>
            <label className="block">
              <span className="field-label">Para confirmar, escribí el nombre del cliente: <b>{client.name}</b></span>
              <input className="field" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoFocus />
            </label>
          </>
        )}
        {err && <Box tone="error">{err}</Box>}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-secondary" onClick={onClose} disabled={busy}>Cancelar</button>
          <button type="button" onClick={submit} disabled={busy || !ok}
                  className={on ? "rounded-lg px-4 py-2 text-sm font-semibold text-white bg-red-600 hover:bg-red-700 disabled:opacity-50"
                    : "btn-primary disabled:opacity-50"}>
            {busy ? "Aplicando…" : on ? "Activar antipánico" : "Volver a la normalidad"}
          </button>
        </div>
      </div>
    </div>
  );
}

export function PanicBanner({ onOpen }: { onOpen: () => void }) {
  const [names, setNames] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    const load = () => getPanic(false).then((d) => {
      if (live) setNames(d.clients.filter((c) => c.active || c.live).map((c) => c.name));
    }).catch(() => {});
    load();
    const t = setInterval(load, 60000);
    return () => { live = false; clearInterval(t); };
  }, []);
  if (!names.length) return null;
  return (
    <button type="button" onClick={onOpen}
            className="w-full text-left rounded-xl border border-red-300 dark:border-red-800 bg-red-600 text-white px-4 py-3 text-sm font-medium">
      🚨 Antipánico activo en {names.join(", ")}: la tienda está redirigida a la placa de mantenimiento. Tocá para ver o volver atrás.
    </button>
  );
}

export default function PanicTab() {
  const [data, setData] = useState<PanicOverview | null>(null);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [dialog, setDialog] = useState<{ client: PanicClient; mode: "on" | "off" } | null>(null);
  const [cfg, setCfg] = useState({ page_url: "", message: "" });
  const [saving, setSaving] = useState(false);
  const [q, setQ] = useState("");

  const load = useCallback(() => {
    getPanic().then((d) => { setData(d); setCfg({ page_url: d.config.page_url, message: d.config.message }); setErr(""); })
      .catch((e) => setErr(extractError(e)));
  }, []);
  useEffect(() => { load(); }, [load]);

  const save = async () => {
    setSaving(true);
    try { await savePanicConfig(cfg); setOk("Configuración guardada"); load(); } catch (e) { setErr(extractError(e)); }
    finally { setSaving(false); }
  };

  if (!data) return err ? <Box tone="error">{err}</Box> : <p className="text-sm text-gray-400">Cargando…</p>;
  const rows = data.clients.filter((c) => !q || c.name.toLowerCase().includes(q.toLowerCase()));
  const isOn = (c: PanicClient) => c.active || !!c.live;

  return (
    <div className="space-y-4">
      <p className="text-sm text-gray-500 dark:text-gray-400 max-w-3xl">
        En caso de hackeo, el antipánico manda toda la tienda del cliente (su host y sus Hosts de API, con y sin www) a una placa de
        mantenimiento con un redirect 302 en Cloudflare, sin tocar el servidor. Volver atrás quita el redirect. Solo cambia la regla
        &quot;[Deploy WM] Antipánico&quot; de cada zona, nunca otras reglas. Cada activación queda registrada y se avisa por Google Chat.
      </p>
      {err && <Box tone="error">{err}</Box>}
      {ok && <Box tone="info">{ok}</Box>}
      {!data.configured && <Box tone="warn">Cloudflare no está configurado (Admin → Cloudflare).</Box>}
      {data.config.live_error && <Box tone="warn">No se pudo leer el estado en Cloudflare: {data.config.live_error}</Box>}
      {!data.config.webhook && <Box tone="warn">No hay webhook de Google Chat en la configuración de seguridad: las activaciones no se van a avisar.</Box>}

      <div className="flex items-center justify-between gap-2 flex-wrap">
        <input className="field !w-64 !py-1.5 text-sm" placeholder="Buscar cliente" value={q} onChange={(e) => setQ(e.target.value)} />
        <button type="button" className="btn-secondary !py-1.5 text-sm" onClick={() => { setOk(""); load(); }}>Actualizar estado</button>
      </div>

      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {rows.map((c) => (
          <div key={c.id} className={`card p-4 space-y-3 ${isOn(c) ? "ring-2 ring-red-500" : ""}`}>
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="font-semibold text-gray-900 dark:text-white truncate">{c.name}</p>
                <p className={`text-xs font-medium ${isOn(c) ? "text-red-600 dark:text-red-400" : "text-green-600 dark:text-green-400"}`}>
                  {isOn(c) ? "EN MANTENIMIENTO" : "Normal"}
                </p>
              </div>
              {isOn(c) ? (
                <button type="button" className="btn-primary !py-1.5 text-sm shrink-0" onClick={() => { setOk(""); setDialog({ client: c, mode: "off" }); }}>
                  Volver atrás
                </button>
              ) : (
                <button type="button" disabled={!!c.blocker || !data.configured}
                        title={c.blocker ?? undefined}
                        className="rounded-lg px-3 py-1.5 text-sm font-semibold text-white bg-red-600 hover:bg-red-700 disabled:opacity-40 shrink-0"
                        onClick={() => { setOk(""); setDialog({ client: c, mode: "on" }); }}>
                  Antipánico
                </button>
              )}
            </div>
            {c.hosts.length > 0 && (
              <div className="space-y-0.5 text-xs">
                {c.zones.length ? c.zones.map((z) => (
                  <p key={z.zone}>
                    <span className="font-mono">{z.hosts.join(", ")}</span>{" "}
                    {z.error ? <span className="text-red-500">· {z.error}</span>
                      : z.state && <span className={ZONE_STATE[z.state].cls}>· {ZONE_STATE[z.state].label}</span>}
                  </p>
                )) : <p className="font-mono text-gray-500">{c.hosts.join(", ")}</p>}
              </div>
            )}
            {c.blocker && <p className="text-xs text-gray-500">{c.blocker}</p>}
            {isOn(c) && c.activated_at && (
              <p className="text-xs text-gray-500 dark:text-gray-400">
                Activado {when(c.activated_at)} por {c.activated_by}{c.reason && ` · ${c.reason}`}
              </p>
            )}
            {c.errors.length > 0 && <p className="text-xs text-red-500">{c.errors.join(" · ")}</p>}
            {c.target && (
              <a className="text-xs text-accent" href={c.target} target="_blank" rel="noreferrer">Ver la placa</a>
            )}
          </div>
        ))}
      </div>

      <div className="card p-4 space-y-3">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Configuración</h3>
        <label className="block">
          <span className="field-label">URL de la placa de mantenimiento (página estática en Cloudflare Pages)</span>
          <input className="field font-mono" value={cfg.page_url} onChange={(e) => setCfg({ ...cfg, page_url: e.target.value })} placeholder="https://mantenimiento.ejemplo.com" />
        </label>
        <label className="block">
          <span className="field-label">Mensaje por defecto de la placa (vacío = el texto propio de la página)</span>
          <textarea className="field" rows={2} value={cfg.message} onChange={(e) => setCfg({ ...cfg, message: e.target.value })} placeholder={PAGE_DEFAULT} />
        </label>
        <p className="text-xs text-gray-500 dark:text-gray-400">
          La página está en el repo, en <span className="font-mono">cloudflare/maintenance/</span>: subila una vez a Cloudflare Pages
          (Workers &amp; Pages → Create → Pages → Upload assets) y, si querés, asignale un dominio propio. El redirect le agrega el nombre
          de la tienda (<span className="font-mono">?c=</span>) y el mensaje (<span className="font-mono">?m=</span>), así no depende de esta app.
          El token de Cloudflare necesita el permiso <b>Zone → Single Redirect → Edit</b> en las zonas de los clientes. El plan Free
          permite 10 reglas de redirect por zona. Los hosts tienen que estar proxied (nube naranja) para que el redirect funcione.
        </p>
        <button type="button" className="btn-primary" onClick={save} disabled={saving}>{saving ? "Guardando…" : "Guardar"}</button>
      </div>

      {data.log.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-sm font-semibold text-gray-900 dark:text-white">Historial</h3>
          <div className="card overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-gray-400 text-left">
                <tr><th className="py-2 px-3 font-medium">Cuándo</th><th className="px-3 font-medium">Cliente</th><th className="px-3 font-medium">Acción</th>
                  <th className="px-3 font-medium">Por</th><th className="px-3 font-medium">Motivo</th></tr>
              </thead>
              <tbody>
                {data.log.map((l, i) => (
                  <tr key={i} className="border-t border-gray-100 dark:border-navy-700 align-top">
                    <td className="py-2 px-3 text-xs whitespace-nowrap">{when(l.at)}</td>
                    <td className="px-3">{l.client}</td>
                    <td className={`px-3 text-xs font-medium ${l.action === "deactivate" ? "text-green-600 dark:text-green-400" : l.action === "activate" ? "text-red-600 dark:text-red-400" : "text-orange-600 dark:text-orange-400"}`}>
                      {l.action === "activate" ? "Activó" : l.action === "deactivate" ? "Volvió atrás" : "Intentó activar (falló)"}
                      {l.errors.length > 0 && <p className="font-normal text-red-500">{l.errors.join(" · ")}</p>}
                    </td>
                    <td className="px-3 text-xs">{l.by}</td>
                    <td className="px-3 text-xs">{l.reason || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {dialog && (
        <Dialog client={dialog.client} mode={dialog.mode} defaultMessage={data.config.message || PAGE_DEFAULT}
                onClose={() => setDialog(null)} onDone={(msg) => { setDialog(null); setOk(msg); load(); }} />
      )}
    </div>
  );
}
