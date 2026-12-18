"""Month-to-date integrator report ("Enviar estadísticas del monitoreo"). Pure: no DB, no network.

Cloudflare only keeps a few days of per-request analytics, so each client's integrator traffic
is stored once per (UTC) day (table integrator_traffic_days, filled by the scheduler and on
demand). This module turns those stored days into the report shown on /landing/[slug] (one
client, all its integrators) and in /admin (one integrator, summed over all its clients), and
renders the e-mail.
"""
from __future__ import annotations

import hashlib
import html
import json
from datetime import date, datetime, timedelta

TOP_PATHS = 15
DAY_PATHS = 30                  # paths kept per stored day
STATUS_CLASSES = ("2xx", "3xx", "4xx", "5xx")
MB = 1024 * 1024

_MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
           "septiembre", "octubre", "noviembre", "diciembre")


# ── Periods ──────────────────────────────────────────────────────────────────

def parse_month(value: str | None, today: date) -> date:
    """'YYYY-MM' (or None = current month) -> first day of that month. Not in the future."""
    if not value:
        return today.replace(day=1)
    try:
        y, m = (int(x) for x in value.split("-"))
        first = date(y, m, 1)
    except (ValueError, TypeError):
        raise ValueError("month debe tener el formato AAAA-MM")
    if first > today:
        raise ValueError("Ese mes todavía no empezó")
    return first


def month_days(first: date, today: date) -> list[date]:
    """Days of `first`'s month up to today (whole month if it already ended)."""
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    last = min(nxt - timedelta(days=1), today)
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def month_label(first: date) -> str:
    return f"{_MONTHS[first.month - 1]} {first.year}"


# ── Scheduled sending ────────────────────────────────────────────────────────

def schedule_days(values) -> list[str]:
    """Days of the month the report is e-mailed: '1'..'28' or 'last' (29–31 don't exist every
    month, use 'last'). Deduplicated, sorted, 'last' at the end."""
    out: set[str] = set()
    for v in values or []:
        v = str(v).strip().lower()
        if v in ("last", "ultimo", "último"):
            out.add("last")
            continue
        try:
            n = int(v)
        except ValueError:
            raise ValueError(f"Día inválido: {v!r}")
        if not 1 <= n <= 28:
            raise ValueError("Los días van del 1 al 28; para fin de mes usá 'último día'")
        out.add(str(n))
    return sorted((d for d in out if d != "last"), key=int) + (["last"] if "last" in out else [])


def cron_days(days: list[str]) -> str:
    """APScheduler CronTrigger `day` expression, e.g. ['10', '20', 'last'] -> '10,20,last'."""
    return ",".join(days)


# ── Stored days ──────────────────────────────────────────────────────────────

def signature(owner: dict[str, int], ua_owner: list[tuple[str, int]], path_owner: dict[int, list[str]]) -> str:
    """Fingerprint of how a client's traffic was attributed (IPs, User-Agents, paths). A stored
    day whose signature differs was measured with another setup and is fetched again."""
    blob = json.dumps({"ip": sorted(owner.items()), "ua": sorted(ua_owner),
                       "path": sorted((k, sorted(v)) for k, v in path_owner.items())}, sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def compact_day(summary: dict) -> dict:
    """summarize_zone() entry -> what is stored for one integrator on one day."""
    return {
        "requests": summary.get("requests", 0), "bytes": summary.get("bytes", 0),
        "cached": summary.get("cached", 0), "errors_4xx": summary.get("errors_4xx", 0),
        "errors_5xx": summary.get("errors_5xx", 0), "status": dict(summary.get("status") or {}),
        "paths": [{k: p[k] for k in ("method", "path", "requests", "bytes", "errors_4xx", "errors_5xx")}
                  for p in (summary.get("paths") or [])[:DAY_PATHS]],
    }


def days_to_fetch(days: list[date], stored: dict[date, dict], sig: str, now: datetime,
                  today_ttl: timedelta = timedelta(minutes=10)) -> list[date]:
    """Which days must be asked to Cloudflare. stored: {day: {complete, error, sig, updated_at}}.
    A past day is fetched when missing, measured before it ended (`complete` False) or with
    another setup (unless Cloudflare already refused it: that won't change). Today is refreshed
    every `today_ttl`."""
    today = now.date()
    out = []
    for d in days:
        s = stored.get(d)
        if d >= today:
            if not s or s.get("sig") != sig or now - s["updated_at"] >= today_ttl:
                out.append(d)
        elif not s or (not s.get("complete")) or (s.get("sig") != sig and not s.get("error")):
            out.append(d)
    return out


# ── Report ───────────────────────────────────────────────────────────────────

def status_class(code: str | int) -> str | None:
    try:
        c = f"{int(code) // 100}xx"
    except (TypeError, ValueError):
        return None
    return c if c in STATUS_CLASSES else None


def _blank() -> dict:
    return {"requests": 0, "bytes": 0, "cached": 0, "errors_4xx": 0, "errors_5xx": 0, "status": {}, "paths": {}, "daily": {}}


def _add(acc: dict, day: date, e: dict) -> None:
    for k in ("requests", "bytes", "cached", "errors_4xx", "errors_5xx"):
        acc[k] += e.get(k, 0) or 0
    for code, n in (e.get("status") or {}).items():
        acc["status"][str(code)] = acc["status"].get(str(code), 0) + n
    for p in e.get("paths") or []:
        key = (p.get("method") or "", p.get("path") or "/")
        row = acc["paths"].setdefault(key, {"method": key[0], "path": key[1], "requests": 0, "bytes": 0,
                                            "errors_4xx": 0, "errors_5xx": 0})
        for k in ("requests", "bytes", "errors_4xx", "errors_5xx"):
            row[k] += p.get(k, 0) or 0
    d = acc["daily"].setdefault(day.isoformat(), {"requests": 0, "bytes": 0})
    d["requests"] += e.get("requests", 0) or 0
    d["bytes"] += e.get("bytes", 0) or 0


def _measured_days(days: set[date], now: datetime) -> float:
    """Days with data; today counts by the fraction already elapsed (so averages aren't diluted)."""
    today = now.date()
    elapsed = (now - datetime.combine(today, datetime.min.time(), tzinfo=now.tzinfo)).total_seconds() / 86400
    return sum(max(elapsed, 1 / 1440) if d == today else 1.0 for d in days)


def _finish(acc: dict, days: list[date], measured: set[date], now: datetime) -> dict:
    eff = _measured_days(measured, now)
    req = acc["requests"]
    classes = {c: 0 for c in STATUS_CLASSES}
    for code, n in acc["status"].items():
        c = status_class(code)
        if c:
            classes[c] += n
    daily = [{"day": d.isoformat(), **acc["daily"].get(d.isoformat(), {"requests": 0, "bytes": 0}),
              "measured": d in measured} for d in days]
    peak = max((x for x in daily if x["measured"]), key=lambda x: x["requests"], default=None)
    return {
        "requests": req, "bytes": acc["bytes"], "mb": round(acc["bytes"] / MB, 2), "cached": acc["cached"],
        "errors_4xx": acc["errors_4xx"], "errors_5xx": acc["errors_5xx"],
        "error_rate": round((acc["errors_4xx"] + acc["errors_5xx"]) / req, 4) if req else 0.0,
        "avg_per_day": round(req / eff, 1) if eff else 0.0,
        "avg_per_min": round(req / (eff * 1440), 3) if eff else 0.0,
        "avg_bytes_per_request": round(acc["bytes"] / req) if req else 0,
        "days_measured": len(measured),
        "status_classes": classes,
        "status_codes": [{"code": c, "requests": n} for c, n in sorted(acc["status"].items(), key=lambda kv: -kv[1])],
        "peak_day": {"day": peak["day"], "requests": peak["requests"]} if peak and peak["requests"] else None,
        "daily": daily,
        "paths": sorted(acc["paths"].values(), key=lambda p: -p["requests"])[:TOP_PATHS],
    }


def build_report(stored: list[dict], integrators: list[dict], clients: list[dict], first: date,
                 now: datetime, scope: str) -> dict:
    """stored: [{day, client_id, error, data: {integrator_id(str): compact_day()}}] for the month.
    integrators: [{id, name, client_ids}] in scope; clients: [{id, name}] in scope.
    scope: "client" (one client, one row per integrator) or "integrator" (one integrator, one row
    per client). Totals add up every row. A day counts as measured for a client when it has a
    stored row without error."""
    days = month_days(first, now.date())
    in_month = {d for d in days}
    names = {c["id"]: c["name"] for c in clients}
    linked = {(i["id"], cid) for i in integrators for cid in i.get("client_ids", [])}
    measured_by_client: dict[int, set[date]] = {c["id"]: set() for c in clients}
    errors_by_client: dict[int, set[date]] = {c["id"]: set() for c in clients}
    it_acc = {i["id"]: _blank() for i in integrators}
    cl_acc: dict[tuple[int, int], dict] = {}
    total = _blank()
    for row in stored:
        d, cid = row["day"], row["client_id"]
        if d not in in_month or cid not in names:
            continue
        if row.get("error"):
            errors_by_client[cid].add(d)
            continue
        measured_by_client[cid].add(d)
        for iid_s, e in (row.get("data") or {}).items():
            iid = int(iid_s)
            if (iid, cid) not in linked:
                continue
            _add(it_acc[iid], d, e)
            _add(cl_acc.setdefault((iid, cid), _blank()), d, e)
            _add(total, d, e)

    def measured_for(cids) -> set[date]:
        out: set[date] = set()
        for cid in cids:
            out |= measured_by_client.get(cid, set())
        return out

    all_measured = measured_for(names)
    rows = []
    for i in integrators:
        cids = [c for c in i.get("client_ids", []) if c in names]
        by_client = [{"client_id": cid, "client_name": names[cid],
                      **{k: v for k, v in _finish(cl_acc.get((i["id"], cid), _blank()), days,
                                                  measured_by_client[cid], now).items()
                         if k not in ("daily", "paths", "status_codes")}}
                     for cid in cids]
        by_client.sort(key=lambda c: (-c["requests"], c["client_name"].lower()))
        rows.append({"id": i["id"], "name": i["name"], **_finish(it_acc[i["id"]], days, measured_for(cids), now),
                     "clients": by_client})
    rows.sort(key=lambda r: (-r["requests"], r["name"].lower()))
    unmeasured = [d.isoformat() for d in days if d not in all_measured]
    return {
        "scope": scope,
        "month": first.strftime("%Y-%m"), "month_label": month_label(first),
        "from": days[0].isoformat(), "to": days[-1].isoformat(),
        "partial": days[-1] == now.date(),
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "timezone": "UTC",
        "days_in_period": len(days),
        "unmeasured_days": unmeasured,
        "client_errors": [{"client_id": cid, "client_name": names[cid], "days": len(ds)}
                          for cid, ds in sorted(errors_by_client.items()) if ds - measured_by_client[cid]],
        "totals": _finish(total, days, all_measured, now),
        "integrators": rows,
    }


# ── E-mail ───────────────────────────────────────────────────────────────────

def _n(v: float | int, dec: int = 0) -> str:
    s = f"{v:,.{dec}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _pct(v: float) -> str:
    return _n(v * 100, 1) + " %"


def _mb(b: int) -> str:
    return _n(b / MB, 2) + " MB"


def _period(r: dict) -> str:
    def dm(s: str) -> str:
        d = date.fromisoformat(s)
        return f"{d.day:02d}/{d.month:02d}"
    tail = " (mes en curso, hasta ahora)" if r["partial"] else ""
    return f"{month_label(date.fromisoformat(r['from']))}: del {dm(r['from'])} al {dm(r['to'])}{tail} · horario UTC"


def report_subject(r: dict, title: str) -> str:
    return f"Estadísticas de integradores · {title} · {month_label(date.fromisoformat(r['from']))}"


def _coverage_note(r: dict) -> str | None:
    if not r["unmeasured_days"]:
        return None
    n = len(r["unmeasured_days"])
    return (f"{n} de {r['days_in_period']} días sin datos (Cloudflare no los conserva o no respondió); "
            f"los promedios usan solo los días medidos.")


def report_text(r: dict, title: str) -> str:
    t = r["totals"]
    lines = [f"Estadísticas del monitoreo de integradores · {title}", _period(r), ""]
    lines += [f"Requests: {_n(t['requests'])}",
              f"Promedio por día: {_n(t['avg_per_day'], 1)} · por minuto: {_n(t['avg_per_min'], 2)}",
              f"Transferido: {_mb(t['bytes'])}",
              "Status: " + " · ".join(f"{c} {_n(n)}" for c, n in t["status_classes"].items()),
              f"Errores: 4xx {_n(t['errors_4xx'])} · 5xx {_n(t['errors_5xx'])} ({_pct(t['error_rate'])})"]
    if note := _coverage_note(r):
        lines += ["", note]
    for it in r["integrators"]:
        lines += ["", f"── {it['name']} ──",
                  f"Requests {_n(it['requests'])} · {_n(it['avg_per_day'], 1)}/día · {_mb(it['bytes'])} · "
                  f"4xx {_n(it['errors_4xx'])} · 5xx {_n(it['errors_5xx'])}"]
        if it["peak_day"]:
            lines.append(f"Día pico: {it['peak_day']['day']} ({_n(it['peak_day']['requests'])})")
        if it["status_codes"]:
            lines.append("Códigos: " + ", ".join(f"{s['code']}: {_n(s['requests'])}" for s in it["status_codes"][:8]))
        if r["scope"] == "integrator" and len(it["clients"]) > 1:
            for c in it["clients"]:
                lines.append(f"  · {c['client_name']}: {_n(c['requests'])} requests, {_mb(c['bytes'])}")
        for p in it["paths"][:5]:
            lines.append(f"  {p['method']} {p['path']}: {_n(p['requests'])}")
    lines += ["", f"Generado {r['generated_at']} por Deploy Window Manager."]
    return "\n".join(lines)


_TD = 'style="padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:right;font-variant-numeric:tabular-nums"'
_TDL = 'style="padding:6px 10px;border-bottom:1px solid #e5e7eb;text-align:left"'
_TH = 'style="padding:6px 10px;border-bottom:2px solid #d1d5db;text-align:right;font-weight:600;color:#6b7280;font-size:12px"'
_THL = 'style="padding:6px 10px;border-bottom:2px solid #d1d5db;text-align:left;font-weight:600;color:#6b7280;font-size:12px"'


def _kpi(label: str, value: str) -> str:
    return (f'<td style="padding:10px 14px;border:1px solid #e5e7eb;border-radius:8px">'
            f'<div style="font-size:12px;color:#6b7280">{html.escape(label)}</div>'
            f'<div style="font-size:20px;font-weight:600;color:#111827">{html.escape(value)}</div></td>')


def report_html(r: dict, title: str) -> str:
    e = html.escape
    t = r["totals"]
    kpis = [("Requests", _n(t["requests"])), ("Promedio por día", _n(t["avg_per_day"], 1)),
            ("Transferido", _mb(t["bytes"])), ("Errores", f"{_n(t['errors_4xx'] + t['errors_5xx'])} ({_pct(t['error_rate'])})")]
    parts = [
        '<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111827;max-width:760px">',
        f'<h2 style="margin:0 0 4px">Estadísticas del monitoreo · {e(title)}</h2>',
        f'<p style="margin:0 0 16px;color:#6b7280">{e(_period(r))}</p>',
        '<table style="border-collapse:separate;border-spacing:8px 0;margin:0 -8px 16px"><tr>'
        + "".join(_kpi(a, b) for a, b in kpis) + "</tr></table>",
        '<p style="margin:0 0 16px">Status: ' + " · ".join(f"<b>{c}</b> {_n(n)}" for c, n in t["status_classes"].items())
        + f' · por minuto {_n(t["avg_per_min"], 2)}</p>',
    ]
    if note := _coverage_note(r):
        parts.append(f'<p style="margin:0 0 16px;color:#92400e">{e(note)}</p>')
    first_col = "Integrador"
    parts.append(f'<table style="border-collapse:collapse;width:100%;font-size:14px"><tr><th {_THL}>{first_col}</th>'
                 f'<th {_TH}>Requests</th><th {_TH}>Prom./día</th><th {_TH}>MB</th><th {_TH}>2xx</th><th {_TH}>4xx</th>'
                 f'<th {_TH}>5xx</th><th {_TH}>Día pico</th></tr>')
    for it in r["integrators"]:
        sc = it["status_classes"]
        peak = f"{it['peak_day']['day'][8:]}/{it['peak_day']['day'][5:7]} · {_n(it['peak_day']['requests'])}" if it["peak_day"] else "—"
        parts.append(f'<tr><td {_TDL}><b>{e(it["name"])}</b></td><td {_TD}>{_n(it["requests"])}</td>'
                     f'<td {_TD}>{_n(it["avg_per_day"], 1)}</td><td {_TD}>{_n(it["bytes"] / MB, 2)}</td>'
                     f'<td {_TD}>{_n(sc["2xx"])}</td><td {_TD}>{_n(it["errors_4xx"])}</td><td {_TD}>{_n(it["errors_5xx"])}</td>'
                     f'<td {_TD}>{e(peak)}</td></tr>')
    parts.append("</table>")
    for it in r["integrators"]:
        if not it["requests"]:
            continue
        parts.append(f'<h3 style="margin:24px 0 6px">{e(it["name"])}</h3>')
        if it["status_codes"]:
            parts.append('<p style="margin:0 0 8px;color:#374151;font-size:13px">Códigos: '
                         + ", ".join(f"{e(s['code'])}: {_n(s['requests'])}" for s in it["status_codes"][:10]) + "</p>")
        if r["scope"] == "integrator" and len(it["clients"]) > 1:
            parts.append(f'<table style="border-collapse:collapse;width:100%;font-size:13px;margin-bottom:8px"><tr>'
                         f'<th {_THL}>Cliente</th><th {_TH}>Requests</th><th {_TH}>Prom./día</th><th {_TH}>MB</th>'
                         f'<th {_TH}>4xx</th><th {_TH}>5xx</th></tr>')
            for c in it["clients"]:
                parts.append(f'<tr><td {_TDL}>{e(c["client_name"])}</td><td {_TD}>{_n(c["requests"])}</td>'
                             f'<td {_TD}>{_n(c["avg_per_day"], 1)}</td><td {_TD}>{_n(c["bytes"] / MB, 2)}</td>'
                             f'<td {_TD}>{_n(c["errors_4xx"])}</td><td {_TD}>{_n(c["errors_5xx"])}</td></tr>')
            parts.append("</table>")
        if it["paths"]:
            parts.append(f'<table style="border-collapse:collapse;width:100%;font-size:13px"><tr><th {_THL}>Endpoint</th>'
                         f'<th {_TH}>Requests</th><th {_TH}>MB</th><th {_TH}>4xx</th><th {_TH}>5xx</th></tr>')
            for p in it["paths"][:10]:
                parts.append(f'<tr><td {_TDL}><code>{e(p["method"])} {e(p["path"])}</code></td><td {_TD}>{_n(p["requests"])}</td>'
                             f'<td {_TD}>{_n(p["bytes"] / MB, 2)}</td><td {_TD}>{_n(p["errors_4xx"])}</td><td {_TD}>{_n(p["errors_5xx"])}</td></tr>')
            parts.append("</table>")
    parts.append(f'<p style="margin:24px 0 0;color:#9ca3af;font-size:12px">Generado {e(r["generated_at"])} · '
                 f'fuente: Cloudflare (tráfico identificado por IP o user-agent de cada integrador).</p></div>')
    return "".join(parts)
