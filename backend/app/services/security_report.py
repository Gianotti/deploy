"""Detailed intraday security report for Google Chat ("Resumen diario"), sent every N minutes inside
a local time window (e.g. 09:00–18:00 every 45 min). Pure: no DB, no network.

The scheduler ticks every minute and asks `due_slot()` whether a slot has come up; the router
gathers the data and `report_text()` renders it.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.services.security_anomalies import KIND_NAMES, SEVERITIES, UNKNOWN_COUNTRIES

SEV_ICON = {"high": "🔴", "medium": "🟠", "low": "🟡"}
SEV_NAME = {"high": "Alta", "medium": "Media", "low": "Baja"}
MIN_EVERY, MAX_EVERY = 15, 720
LATE_GRACE = timedelta(minutes=10)   # a slot missed by more than this (restart, downtime) is skipped
CERT_WARN_DAYS = 30
WORST_FIRST = tuple(reversed(SEVERITIES))


def _hm(text: str) -> int:
    h, m = map(int, text.split(":"))
    return h * 60 + m


def report_slots(start: str, end: str, every: int) -> list[str]:
    """'09:00', '18:00', 45 → ['09:00', '09:45', …, '17:15', '18:00'] (end included when it lands on a slot)."""
    a, b = _hm(start), _hm(end)
    if every < 1 or b < a:
        return []
    return [f"{m // 60:02d}:{m % 60:02d}" for m in range(a, b + 1, every)]


def due_slot(now_local: datetime, start: str, end: str, every: int, days: list[int], last_slot: str | None) -> str | None:
    """The slot to send now ('YYYY-MM-DD HH:MM', local time) or None: the latest slot that already
    started less than LATE_GRACE ago, on an enabled weekday (0 = Monday), not sent yet."""
    if now_local.weekday() not in days:
        return None
    minute = now_local.hour * 60 + now_local.minute
    past = [s for s in report_slots(start, end, every) if _hm(s) <= minute]
    if not past or minute - _hm(past[-1]) > LATE_GRACE.total_seconds() / 60:
        return None
    key = f"{now_local:%Y-%m-%d} {past[-1]}"
    return None if key == last_slot else key


def period_start(slot_local: datetime, start: str, end: str, every: int, days: list[int]) -> datetime:
    """Start of the period a slot covers: the previous slot; for the first slot of the day, the last
    slot of the previous enabled day (so the morning report covers the night and the weekend)."""
    slots = report_slots(start, end, every)
    if not slots or f"{slot_local:%H:%M}" != slots[0]:
        return slot_local - timedelta(minutes=every)
    last = _hm(slots[-1])
    for back in range(1, 8):
        d = slot_local - timedelta(days=back)
        if d.weekday() in days:
            return d.replace(hour=last // 60, minute=last % 60)
    return slot_local - timedelta(days=1)


# ── Today's traffic from the stored hours ────────────────────────────────────

def day_so_far(history: dict[datetime, dict], day_start: datetime, now: datetime, expected: list[str]) -> dict:
    """Stored hourly rows (SecurityEndpointHour, UTC) from `day_start` (local midnight in UTC) to
    `now` → today's totals plus the average of the same span over the previous 7 days that have data."""
    def span(a: datetime, b: datetime) -> dict:
        tot = {"requests": 0, "4xx": 0, "5xx": 0, "outside": 0, "countries": {}, "hours": 0}
        for h, d in history.items():
            if a <= h < b:
                tot["hours"] += 1
                tot["requests"] += d.get("requests") or 0
                st = d.get("status") or {}
                tot["4xx"] += st.get("4xx", 0)
                tot["5xx"] += st.get("5xx", 0)
                for c, n in (d.get("countries") or {}).items():
                    if c not in expected and c not in UNKNOWN_COUNTRIES:
                        tot["outside"] += n
                        tot["countries"][c] = tot["countries"].get(c, 0) + n
        return tot

    today = span(day_start, now)
    prev = [span(day_start - timedelta(days=k), now - timedelta(days=k)) for k in range(1, 8)]
    prev = [p for p in prev if p["hours"]]
    usual = round(sum(p["requests"] for p in prev) / len(prev)) if prev else None
    top = sorted(today["countries"].items(), key=lambda kv: -kv[1])[:3]
    return {"requests": today["requests"], "usual": usual, "errors_4xx": today["4xx"], "errors_5xx": today["5xx"],
            "outside": today["outside"], "outside_countries": [{"country": c, "requests": n} for c, n in top]}


# ── Rendering ─────────────────────────────────────────────────────────────────

def _n(v: float | int | None) -> str:
    return "?" if v is None else f"{v:,.0f}".replace(",", ".")


def _pct(v: float | None) -> str:
    return "?" if v is None else f"{v * 100:.1f}%".replace(".0%", "%")


def _inc_line(i: dict) -> str:
    hits = f" · {i['hits']} veces" if i.get("hits", 1) > 1 else ""
    return f"{SEV_ICON.get(i['severity'], '•')} {i['title']} — {i.get('endpoint_label') or i['endpoint_key']}{hits}"


def report_text(*, now_local: datetime, since_local: datetime, every: int, incidents: list[dict],
                endpoints: list[dict], scanners: list[dict], exposure: dict, offenders: list[dict],
                checked_at_local: datetime | None, check_error: str | None, base_url: str = "") -> str:
    """incidents: every incident with last_seen ≥ since (first_seen/last_seen/resolved_at as aware datetimes,
    in any tz) plus the still-open ones. endpoints: [{label, live?, today?, anomalies, error?}]."""
    since_utc = since_local   # aware datetimes compare across time zones
    span = f"{since_local:%H:%M}" if since_local.date() == now_local.date() else f"{since_local:%d/%m %H:%M}"
    lines = [f"🛡️ *Seguridad — reporte de las {now_local:%H:%M}*",
             f"Período {span}–{now_local:%H:%M} (cada {every} min)"
             + (f" · última revisión {checked_at_local:%H:%M}" if checked_at_local else " · todavía no hubo revisión")]
    if check_error:
        lines.append(f"⚠️ La última revisión falló: {check_error[:160]}")

    def stopped(i: dict) -> bool:
        return bool((i.get("evidence") or {}).get("mitigated"))
    open_ = [i for i in incidents if i["status"] != "resolved" and not stopped(i)]
    shielded = [i for i in incidents if i["status"] != "resolved" and stopped(i)]
    new = [i for i in incidents if i["first_seen"] >= since_utc and not stopped(i)]
    resolved = [i for i in incidents if i["status"] == "resolved" and i.get("resolved_at") and i["resolved_at"] >= since_utc]
    lines.append("")
    if open_:
        sev = {s: sum(1 for i in open_ if i["severity"] == s) for s in SEVERITIES}
        lines.append("*Abiertos ahora:* " + " · ".join(f"{SEV_ICON[s]} {sev[s]} {SEV_NAME[s].lower()}" for s in WORST_FIRST if sev[s]))
    else:
        lines.append("✅ *Sin incidentes abiertos*")
    if new:
        lines.append(f"*Nuevos en el período ({len(new)}):*")
        lines += [f"  {_inc_line(i)}" for i in sorted(new, key=lambda i: WORST_FIRST.index(i["severity"]))[:8]]
    still = [i for i in open_ if i not in new]
    if still:
        lines.append(f"*Siguen abiertos ({len(still)}):*")
        lines += [f"  {_inc_line(i)}" for i in sorted(still, key=lambda i: WORST_FIRST.index(i["severity"]))[:5]]
    if shielded:
        lines.append(f"🛡️ Ya frenados por Cloudflare ({len(shielded)}): "
                     + ", ".join(sorted({KIND_NAMES.get(i['kind'], i['kind']) for i in shielded})[:4]) + " — no hace falta actuar")
    if resolved:
        lines.append(f"Resueltos en el período: {len(resolved)} ("
                     + ", ".join(sorted({KIND_NAMES.get(i['kind'], i['kind']) for i in resolved})[:4]) + ")")

    if endpoints:
        lines += ["", "*URLs vigiladas*"]
    for e in endpoints:
        lines.append(f"• *{e['label']}*")
        if e.get("error"):
            lines.append(f"  ⚠️ {e['error'][:140]}")
        lv = e.get("live")
        if lv:
            peak = f", pico {_n(lv.get('rpm_peak'))}/min" if lv.get("rpm_peak") else ""
            lines.append(f"  Últimos 15 min: {_n(lv.get('requests'))} pedidos ({lv.get('rpm', 0)}/min{peak}) · "
                         f"{_n(lv.get('unique_ips'))} IPs · 4xx {_pct(lv.get('error_4xx_share'))} · 5xx {_pct(lv.get('error_5xx_share'))} · "
                         f"scripts {_pct(lv.get('scripted_share'))}")
            if lv.get("mitigated"):
                lines.append(f"  🛡️ Cloudflare frenó {_n(lv['mitigated'])} ({_pct(lv.get('mitigated_share'))})"
                             + (": " + ", ".join(f"{k} {_n(v)}" for k, v in sorted((lv.get("mitigated_actions") or {}).items(),
                                                                                   key=lambda kv: -kv[1])[:3])
                                if lv.get("mitigated_actions") else ""))
            odd = [c for c in lv.get("countries") or [] if not c.get("expected") and c["country"] not in UNKNOWN_COUNTRIES][:3]
            if odd:
                lines.append(f"  Fuera de los países esperados: {_pct(lv.get('outside_share'))} ("
                             + ", ".join(f"{c['country']} {_n(c['requests'])}" for c in odd) + ")")
        t = e.get("today")
        if t and t["requests"]:
            vs = ""
            if t.get("usual"):
                diff = (t["requests"] - t["usual"]) / t["usual"]
                vs = f" (habitual {_n(t['usual'])}, {'+' if diff >= 0 else ''}{diff * 100:.0f}%)"
            extra = f" · fuera de países {_n(t['outside'])}" if t["outside"] else ""
            lines.append(f"  Hoy: {_n(t['requests'])} pedidos{vs} · 4xx {_n(t['errors_4xx'])} · 5xx {_n(t['errors_5xx'])}{extra}")
        if not e.get("error") and not lv and not (t and t["requests"]):
            lines.append("  Sin datos todavía")
        for a in (e.get("anomalies") or [])[:3]:
            lines.append(f"  🛡️ {a['title']} (ya frenado)" if a.get("mitigated")
                         else f"  {SEV_ICON.get(a['severity'], '•')} {a['title']}")

    scans = [s for s in scanners if s.get("requests")]
    if scans:
        lines += ["", "*Escaneos (últimos 15 min)*"]
        for s in scans:
            fams = ", ".join(f"{f['label']} {_n(f['requests'])}" for f in (s.get("families") or [])[:4])
            cut = f" · 🛡️ frenados {_pct(s['mitigated_share'])}" if s.get("mitigated_share") else ""
            lines.append(f"• {s['host']}: {_n(s['requests'])} pedidos de {len(s.get('ips') or [])} IP(s)"
                         + (f" — {fams}" if fams else "") + cut)
            hints = sorted({h for f in s.get("families") or [] for h in f.get("hints") or []})
            if hints:
                lines.append("  ⚠ " + "; ".join(hints[:3]))

    ex_lines = _exposure_lines(exposure)
    if ex_lines:
        lines += ["", "*Exposición*"] + ex_lines

    if offenders:
        lines += ["", "*IPs reincidentes (hoy)*"]
        lines += [f"• {o['ip']} ({o.get('country') or '?'}) — {o['incidents']} incidentes en {len(o.get('endpoints') or [])} URL(s)"
                  for o in offenders[:5]]

    if base_url:
        lines += ["", f"{base_url.rstrip('/')}/security"]
    return "\n".join(lines)


def _exposure_lines(ex: dict) -> list[str]:
    out = []
    for s in ex.get("sites") or []:
        if s.get("exposed"):
            out.append(f"🔴 {s['host']} expone " + ", ".join(f["path"] for f in s["exposed"][:4]))
        c = s.get("cert") or {}
        if c.get("days_left") is not None and c["days_left"] <= CERT_WARN_DAYS:
            out.append(f"{'🔴' if c['days_left'] <= 7 else '🟠'} Certificado de {s['host']} vence en {c['days_left']} días")
    for z in ex.get("zones") or []:
        if z.get("dns_error"):
            out.append(f"⚠️ DNS de {z['zone']}: sin acceso")
        bad = [c["label"] for c in z.get("email") or [] if c["status"] == "fail"]
        if bad:
            out.append(f"🟠 Correo de {z['zone']}: falta {', '.join(bad)}")
        unknown = [n for c in z.get("ct_new") or [] for n in c.get("unknown") or []]
        if unknown:
            out.append(f"🟠 Certificados nuevos en {z['zone']} para nombres fuera del DNS: {', '.join(sorted(set(unknown))[:3])}")
    changes = ex.get("dns_recent") or []
    if changes:
        out.append("🟠 Cambios de DNS en el período: " + ", ".join(f"{l['zone']} ({len(l['changes'])})" for l in changes[:3]))
    for i in (ex.get("integrators") or [])[:3]:
        out.append(f"🟠 {i['integrator']} → {i['client']} ({i['day']}): {'; '.join(i['reasons'])[:140]}")
    return out
