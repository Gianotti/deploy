"""Anomaly detection for the watched endpoints (/security → Anomalías). Pure: no DB, no network.

Inputs are the live per-endpoint analysis from `endpoint_security.analyze()` (last 15 min) and
the hourly history stored in `security_endpoint_hours` (`compact_hours()` output), which is the
baseline: Cloudflare keeps only a few days of adaptive analytics, so "what is normal" has to be
remembered by us. Every detector has minimum-volume guards so low traffic doesn't page anyone.

Severity: "high" > "medium" > "low". Each anomaly has a stable `kind`; the incident fingerprint is
endpoint key + kind, so a running attack updates one incident instead of opening one per check.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from statistics import median

DEFAULT_COUNTRIES = ["AR", "CO", "PA", "US"]
KINDS = ("login", "payments", "api", "public")      # endpoint sensitivity
SEVERITIES = ("low", "medium", "high")
TOR = "T1"                                          # Cloudflare's pseudo-country for Tor exit nodes
UNKNOWN_COUNTRIES = {"", "XX", "?"}

# Guards / thresholds
GEO_MIN_REQUESTS = 20          # an unexpected country needs this many requests in the window…
GEO_MIN_SHARE = 0.05           # …or this share of the endpoint's traffic
GEO_HIGH_SHARE = 0.30
GEO_HIGH_REQUESTS = 200
TOR_MIN_REQUESTS = 5
BASELINE_MIN_DAYS = 3          # samples of the same hour of day needed for a volume baseline
BASELINE_DAYS = 14
VOLUME_MIN_RPM = 10
VOLUME_MEDIUM, VOLUME_HIGH = 4.0, 10.0
ENUM_HIGH, ENUM_MEDIUM = 20, 10                     # distinct publicIds per IP in the window
RATE_MEDIUM = {"login": 10, "payments": 30, "api": 120, "public": 60}   # req/min peak per IP
AUTOMATION_MIN_REQUESTS = 50
AUTOMATION_SHARE = 0.30
ERRORS_MIN_REQUESTS = 50
ERRORS_4XX_SHARE = 0.50
ERRORS_5XX_MIN, ERRORS_5XX_SHARE = 20, 0.10
SCANNER_MIN_PATHS = 3          # distinct probe paths from one IP

# Probe paths that only scanners ask for (Cloudflare `clientRequestPath_like` patterns).
SCANNER_PATTERNS = [
    "%/.env%", "%/.git/%", "%/.aws/%", "%/.ssh/%", "%/.DS_Store%", "%/.htaccess%", "%/.svn/%",
    "%wp-login.php%", "%/wp-admin%", "%xmlrpc.php%", "%/wp-content/%", "%/wp-includes/%",
    "%phpmyadmin%", "%/phpinfo%", "%/vendor/phpunit/%", "%/cgi-bin/%", "%/server-status%",
    "%/actuator%", "%/boaform/%", "%/HNAP1%", "%/owa/%", "%/autodiscover/%", "%/config.json%",
    "%/.vscode/%", "%/backup.%", "%.sql%", "%/admin.php%", "%/shell%", "%/etc/passwd%",
]


def normalize_countries(values: list[str] | None) -> list[str]:
    """['ar', ' CO ', 'ar'] → ['AR', 'CO']. ISO 3166 alpha-2 codes (plus T1 = Tor); ValueError otherwise."""
    out = []
    for v in values or []:
        c = (v or "").strip().upper()
        if not c:
            continue
        if len(c) != 2 or not c.isalnum():
            raise ValueError(f"Código de país inválido: {v!r} (usá ISO de 2 letras, ej. AR)")
        if c not in out:
            out.append(c)
    return sorted(out)


# ── Stored hourly history ─────────────────────────────────────────────────────

def compact_hours(z: dict) -> dict[str, dict]:
    """Cloudflare groups by `datetimeHour` (aliases total/countries/status/uas, see
    security_service._HOURS_QUERY) → {hour ISO: {requests, countries, status, scripted}}."""
    from app.services.cloudflare_service import classify

    out: dict[str, dict] = {}

    def hour(g: dict) -> dict:
        h = g["dimensions"]["datetimeHour"]
        return out.setdefault(h, {"requests": 0, "countries": {}, "status": {}, "scripted": 0})

    for g in z.get("total") or []:
        hour(g)["requests"] += g["count"]
    for g in z.get("countries") or []:
        c = g["dimensions"].get("clientCountryName") or "XX"
        row = hour(g)
        row["countries"][c] = row["countries"].get(c, 0) + g["count"]
    for g in z.get("status") or []:
        code = g["dimensions"].get("edgeResponseStatus") or 0
        b = f"{code // 100}xx" if 100 <= code < 600 else "otro"
        row = hour(g)
        row["status"][b] = row["status"].get(b, 0) + g["count"]
    for g in z.get("uas") or []:
        hit = classify(g["dimensions"].get("userAgent") or "", None)
        if hit and hit[0] in ("script", "bot"):
            hour(g)["scripted"] += g["count"]
    return out


def hours_to_fetch(stored: dict[datetime, bool], now: datetime, lookback_hours: int = 23) -> datetime | None:
    """Earliest hour start in the last `lookback_hours` that isn't stored complete (None = all
    stored). `stored` maps hour start → complete."""
    top = now.replace(minute=0, second=0, microsecond=0)
    h = top - timedelta(hours=lookback_hours)
    while h <= top:
        if not stored.get(h):
            return h
        h += timedelta(hours=1)
    return None


def baseline(history: dict[datetime, dict], now: datetime, days: int = BASELINE_DAYS) -> dict:
    """Typical traffic for the current hour of day: median requests/min of that hour over the
    previous `days` days (complete hours only), the countries ever seen and the usual shares
    of scripted clients and 4xx. `samples` < BASELINE_MIN_DAYS means "not enough history"."""
    hod = now.replace(minute=0, second=0, microsecond=0)
    rpms, scripted, err4, seen = [], [], [], set()
    total_req = 0
    for h, d in history.items():
        if h >= hod or h < hod - timedelta(days=days):
            continue
        seen.update(c for c, n in (d.get("countries") or {}).items() if n > 0)
        req = d.get("requests") or 0
        total_req += req
        if h.hour == hod.hour:
            rpms.append(req / 60)
        if req:
            scripted.append((d.get("scripted") or 0) / req)
            err4.append((d.get("status") or {}).get("4xx", 0) / req)
    return {
        "samples": len(rpms),
        "rpm": round(median(rpms), 2) if rpms else None,
        "countries_seen": sorted(seen),
        "scripted_share": round(median(scripted), 3) if scripted else None,
        "error_4xx_share": round(median(err4), 3) if err4 else None,
        "requests": total_req,
    }


# ── Detectors ─────────────────────────────────────────────────────────────────

def _anomaly(kind: str, severity: str, title: str, detail: str, **evidence) -> dict:
    return {"kind": kind, "severity": severity, "title": title, "detail": detail, "evidence": evidence}


def _pct(v: float) -> str:
    return f"{round(v * 100)}%"


def detect_geo(live: dict, expected: list[str], base: dict) -> list[dict]:
    total = live.get("requests") or 0
    if not total:
        return []
    exp = {c.upper() for c in expected}
    seen = set(base.get("countries_seen") or [])
    out = []
    tor = sum(c["requests"] for c in live.get("countries") or [] if c["country"] == TOR)
    if tor >= TOR_MIN_REQUESTS:
        out.append(_anomaly("tor", "high", f"Tráfico desde Tor ({tor} requests)",
                            "Cloudflare marca estas IPs como nodos de salida de Tor: se usan para ocultar el origen.",
                            requests=tor, share=round(tor / total, 3)))
    unexpected = [c for c in live.get("countries") or []
                  if c["country"] not in exp and c["country"] not in UNKNOWN_COUNTRIES and c["country"] != TOR
                  and (c["requests"] >= GEO_MIN_REQUESTS or c["requests"] / total >= GEO_MIN_SHARE)
                  and c["requests"] >= TOR_MIN_REQUESTS]
    if unexpected:
        reqs = sum(c["requests"] for c in unexpected)
        share = reqs / total
        new = [c["country"] for c in unexpected if base.get("samples", 0) >= BASELINE_MIN_DAYS and c["country"] not in seen]
        sev = "high" if share >= GEO_HIGH_SHARE or reqs >= GEO_HIGH_REQUESTS or new else "medium"
        names = ", ".join(f"{c['country']} ({c['requests']})" for c in unexpected[:6])
        detail = f"{_pct(share)} del tráfico viene de países donde no operamos: {names}."
        if new:
            detail += f" Nunca vistos antes en este endpoint: {', '.join(new)}."
        out.append(_anomaly("geo", sev, f"Tráfico desde países no esperados ({_pct(share)})", detail,
                            countries=[{"country": c["country"], "requests": c["requests"]} for c in unexpected],
                            new_countries=new, share=round(share, 3), requests=reqs))
    return out


def detect_volume(live: dict, base: dict, window_minutes: int) -> list[dict]:
    if base.get("samples", 0) < BASELINE_MIN_DAYS or base.get("rpm") is None:
        return []
    rpm = (live.get("requests") or 0) / window_minutes
    usual = max(base["rpm"], 0.1)
    ratio = rpm / usual
    if rpm < VOLUME_MIN_RPM or ratio < VOLUME_MEDIUM:
        return []
    sev = "high" if ratio >= VOLUME_HIGH else "medium"
    return [_anomaly("volume", sev, f"Pico de tráfico: {round(ratio, 1)}× lo habitual",
                     f"{round(rpm, 1)} req/min contra {round(usual, 1)} req/min habituales a esta hora.",
                     rpm=round(rpm, 1), usual_rpm=round(usual, 2), ratio=round(ratio, 1))]


def detect_ips(live: dict, kind: str) -> list[dict]:
    """Per-IP behaviour from analyze(): ID enumeration and request bursts."""
    out = []
    ips = live.get("top_ips") or []
    enum = [ip for ip in ips if ip.get("distinct_ids", 0) >= ENUM_MEDIUM]
    if enum:
        top = max(ip["distinct_ids"] for ip in enum)
        sev = "high" if top >= ENUM_HIGH else "medium"
        out.append(_anomaly("enumeration", sev, f"Enumeración de IDs desde {len(enum)} IP(s)",
                            f"Hasta {top} IDs distintos pedidos por una misma IP: alguien está recorriendo registros.",
                            ips=[_ip_brief(ip) for ip in enum[:20]]))
    limit = RATE_MEDIUM.get(kind, RATE_MEDIUM["public"])
    burst = [ip for ip in ips if ip.get("peak_rpm", 0) >= limit]
    if burst:
        top = max(ip["peak_rpm"] for ip in burst)
        sev = "high" if top >= limit * 4 else "medium"
        out.append(_anomaly("rate", sev, f"Ráfagas de requests desde {len(burst)} IP(s)",
                            f"Pico de {top} req/min de una sola IP (umbral para este endpoint: {limit}).",
                            ips=[_ip_brief(ip) for ip in burst[:20]], limit=limit))
    return out


def detect_automation(live: dict, base: dict, kind: str) -> list[dict]:
    if kind == "api":            # APIs are called by scripts on purpose
        return []
    total = live.get("requests") or 0
    if total < AUTOMATION_MIN_REQUESTS:
        return []
    scripted = sum(u["requests"] for u in live.get("user_agents") or [] if u.get("kind") in ("script", "bot"))
    share = scripted / total
    usual = base.get("scripted_share") or 0.0
    if share < AUTOMATION_SHARE or share < usual * 2 + 0.1:
        return []
    top = [u for u in live.get("user_agents") or [] if u.get("kind") in ("script", "bot")][:5]
    return [_anomaly("automation", "medium", f"{_pct(share)} del tráfico es de scripts o bots",
                     f"Clientes automatizados (curl, Python, headless…) en un endpoint pensado para personas; lo habitual es {_pct(usual)}.",
                     share=round(share, 3), usual_share=usual,
                     user_agents=[{"user_agent": u["user_agent"][:200], "label": u.get("label"), "requests": u["requests"]} for u in top])]


def detect_errors(live: dict, base: dict, kind: str) -> list[dict]:
    out = []
    total = live.get("requests") or 0
    status = live.get("status") or {}
    if total >= ERRORS_MIN_REQUESTS:
        share = status.get("4xx", 0) / total
        usual = base.get("error_4xx_share") or 0.0
        if share >= ERRORS_4XX_SHARE and share >= usual * 2:
            sev = "high" if kind == "login" else "medium"
            title = "Muchos intentos fallidos (posible prueba de contraseñas)" if kind == "login" else f"{_pct(share)} de respuestas 4xx"
            out.append(_anomaly("errors_4xx", sev, title,
                                f"{_pct(share)} de las respuestas son 4xx (lo habitual es {_pct(usual)}): accesos rechazados o IDs inexistentes.",
                                share=round(share, 3), usual_share=usual, codes=live.get("status_codes")))
    e5 = status.get("5xx", 0)
    if e5 >= ERRORS_5XX_MIN and total and e5 / total >= ERRORS_5XX_SHARE:
        out.append(_anomaly("errors_5xx", "medium", f"{_pct(e5 / total)} de errores 5xx",
                            "El backend está fallando con este tráfico: puede ser un ataque que rompe algo o un problema propio.",
                            share=round(e5 / total, 3), requests=e5))
    return out


def _ip_brief(ip: dict) -> dict:
    return {k: ip.get(k) for k in ("ip", "country", "requests", "distinct_ids", "peak_rpm", "label", "user_agent")}


def detect(live: dict, expected: list[str], base: dict, kind: str, window_minutes: int) -> list[dict]:
    """All anomalies for one endpoint, most severe first."""
    found = (detect_geo(live, expected, base) + detect_volume(live, base, window_minutes)
             + detect_ips(live, kind) + detect_automation(live, base, kind) + detect_errors(live, base, kind))
    return sorted(found, key=lambda a: -SEVERITIES.index(a["severity"]))


def scanner_findings(rows: list[dict]) -> dict:
    """Rows grouped by (clientIP, clientRequestPath, clientCountryName, userAgent) for the scanner
    patterns → summary + anomaly (if any IP probed ≥ SCANNER_MIN_PATHS distinct paths)."""
    by_ip: dict[str, dict] = {}
    total = 0
    for g in rows:
        d = g["dimensions"]
        total += g["count"]
        ip = by_ip.setdefault(d["clientIP"], {"ip": d["clientIP"], "country": d.get("clientCountryName") or "",
                                              "user_agent": d.get("userAgent") or "", "requests": 0, "paths": set()})
        ip["requests"] += g["count"]
        ip["paths"].add(d["clientRequestPath"][:120])
    ips = sorted(by_ip.values(), key=lambda i: (-len(i["paths"]), -i["requests"]))
    for i in ips:
        i["distinct_paths"] = len(i["paths"])
        i["paths"] = sorted(i["paths"])[:15]
    scanners = [i for i in ips if i["distinct_paths"] >= SCANNER_MIN_PATHS]
    anomaly = None
    if scanners:
        sev = "high" if len(scanners) >= 5 or total >= 500 else "medium"
        anomaly = _anomaly("scanner", sev, f"Escaneo de vulnerabilidades desde {len(scanners)} IP(s)",
                           "Pedidos a archivos y paneles que no existen en el sitio (.env, .git, wp-admin…): "
                           "es el reconocimiento previo a un ataque.",
                           ips=scanners[:20], requests=total)
    return {"requests": total, "ips": ips[:50], "anomaly": anomaly}


# ── Incidents ─────────────────────────────────────────────────────────────────

INCIDENT_MERGE = timedelta(hours=2)     # a repeat within this time updates the same incident
INCIDENT_AUTO_RESOLVE = timedelta(hours=6)


def fingerprint(endpoint_key: str, kind: str) -> str:
    return f"{endpoint_key}|{kind}"


def merge_decision(existing: dict | None, anomaly: dict, now: datetime) -> str:
    """'new' | 'update' | 'escalate' for an anomaly against the latest incident with the same
    fingerprint ({status, severity, last_seen}). Resolved or stale incidents start a new one."""
    if not existing or existing["status"] == "resolved" or now - existing["last_seen"] > INCIDENT_MERGE:
        return "new"
    if SEVERITIES.index(anomaly["severity"]) > SEVERITIES.index(existing["severity"]):
        return "escalate"
    return "update"


def should_notify(severity: str, min_severity: str) -> bool:
    return SEVERITIES.index(severity) >= SEVERITIES.index(min_severity if min_severity in SEVERITIES else "medium")


def chat_text(endpoint_label: str, anomaly: dict, escalated: bool = False, base_url: str = "") -> str:
    icon = {"high": "🔴", "medium": "🟠", "low": "🟡"}[anomaly["severity"]]
    head = "subió de severidad" if escalated else "nueva anomalía"
    lines = [f"{icon} *Seguridad — {head}*", f"*{anomaly['title']}*", f"Endpoint: {endpoint_label}", anomaly["detail"]]
    ips = anomaly["evidence"].get("ips") or []
    if ips:
        lines.append("IPs: " + ", ".join(f"{i['ip']} ({i.get('country') or '?'})" for i in ips[:5]))
    if base_url:
        lines.append(f"{base_url.rstrip('/')}/security")
    return "\n".join(lines)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
