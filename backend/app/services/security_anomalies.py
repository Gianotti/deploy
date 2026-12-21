"""Anomaly detection for the watched endpoints (/security → Anomalías). Pure: no DB, no network.

Inputs are the live per-endpoint analysis from `endpoint_security.analyze()` (last 15 min) and
the hourly history stored in `security_endpoint_hours` (`compact_hours()` output), which is the
baseline: Cloudflare keeps only a few days of adaptive analytics, so "what is normal" has to be
remembered by us. Every detector has minimum-volume guards so low traffic doesn't page anyone.

Severity: "high" > "medium" > "low". Each anomaly has a stable `kind`; the incident fingerprint is
endpoint key + kind, so a running attack updates one incident instead of opening one per check.
"""
from __future__ import annotations

import re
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
UA_KEEP_PER_HOUR = 40           # UA families stored per hour (top by requests)
NEW_UA_MIN_REQUESTS = 30        # a never-seen client needs this many requests in the window…
NEW_UA_MIN_SHARE = 0.05         # …and this share of the endpoint's traffic
NEW_UA_MIN_HOURS = 72           # hours of stored UA history before "new client" alerts
SPOOF_MIN_REQUESTS = 5
BACKFILL_HOURS = 7 * 24         # first sync goes back this far, as far as the plan allows
SCANNER_MIN_PATHS = 3          # distinct probe paths from one IP

# Probe paths that only scanners ask for (Cloudflare `clientRequestPath_like` patterns).
SCANNER_PATTERNS = [
    "%/.env%", "%/.git/%", "%/.aws/%", "%/.ssh/%", "%/.DS_Store%", "%/.htaccess%", "%/.svn/%",
    "%wp-login.php%", "%/wp-admin%", "%xmlrpc.php%", "%/wp-content/%", "%/wp-includes/%",
    "%phpmyadmin%", "%/phpinfo%", "%/vendor/phpunit/%", "%/cgi-bin/%", "%/server-status%",
    "%/actuator%", "%/boaform/%", "%/HNAP1%", "%/owa/%", "%/autodiscover/%", "%/config.json%",
    "%/.vscode/%", "%/backup.%", "%.sql%", "%/admin.php%", "%/shell%", "%/etc/passwd%",
    "%setup-config%", "%wlwmanifest%", "%/php-cgi%", "%/_ignition/%", "%thinkphp%", "%/.npmrc%", "%.bak%",
    "%/GponForm%", "%/solr/%", "%/jolokia%", "%/ecp/%", "%/remote/fgt%", "%/global-protect/%",
]
# Sites that don't run PHP: ANY .php request is a probe (Cloudflare `like` patterns are case-sensitive).
PHP_PATTERNS = ["%.php%", "%.PHP%", "%.phtml%"]


def scanner_patterns(uses_php: bool = False) -> list[str]:
    return SCANNER_PATTERNS if uses_php else SCANNER_PATTERNS + PHP_PATTERNS


# What the scanner is looking for. First match wins, so the specific families go first.
SCAN_FAMILIES = [
    ("wordpress", "WordPress", re.compile(r"/wp-|xmlrpc\.php|wlwmanifest", re.I),
     "Buscan un WordPress: paneles, instalaciones a medio terminar y fuerza bruta de contraseñas."),
    ("php", "Vulnerabilidades de PHP", re.compile(r"\.(php\d?|phtml)\b|php-cgi|phpunit|phpmyadmin|/pma/|thinkphp|_ignition|/vendor/", re.I),
     "Prueban fallas conocidas de PHP y sus frameworks (PHPUnit, PHP-CGI, Laravel, ThinkPHP, phpMyAdmin)."),
    ("secrets", "Archivos con secretos", re.compile(r"/\.(env|git|aws|ssh|svn|vscode|htaccess|npmrc|DS_Store)|config\.json", re.I),
     "Buscan claves y contraseñas publicadas por error (.env, .git, credenciales de AWS)."),
    ("backups", "Backups y bases de datos", re.compile(r"\.sql|/backup\.|\.bak\b", re.I),
     "Buscan copias de la base de datos o del sitio."),
    ("java", "Java / Spring", re.compile(r"/actuator|/jolokia|/solr/", re.I),
     "Prueban consolas de administración de Java (Spring Boot Actuator, Jolokia, Solr)."),
    ("corporate", "VPN y correo corporativo", re.compile(r"/owa/|/autodiscover|/ecp/|/remote/fgt|/global-protect", re.I),
     "Prueban fallas de Exchange, Fortinet y Palo Alto."),
    ("devices", "Routers y cámaras (IoT)", re.compile(r"/cgi-bin/|/boaform|/HNAP1|/GponForm", re.I),
     "Bots que buscan routers y cámaras para sumarlos a una botnet. No apuntan a ustedes en particular."),
    ("rce", "Ejecución remota / path traversal", re.compile(r"/etc/passwd|\.\./|%2e%2e|/shell", re.I),
     "Intentan leer archivos del servidor o ejecutar comandos."),
]
# Exploit paths with a well-known name: shown next to the family so the hits are easy to google.
SCAN_HINTS = [
    (re.compile(r"vendor/phpunit/.*eval-stdin", re.I), "CVE-2017-9841 · PHPUnit eval-stdin (ejecución remota)"),
    (re.compile(r"php-cgi", re.I), "CVE-2024-4577 · PHP-CGI en Windows (ejecución remota)"),
    (re.compile(r"_ignition/execute-solution", re.I), "CVE-2021-3129 · Laravel Ignition (ejecución remota)"),
    (re.compile(r"thinkphp|invokefunction", re.I), "CVE-2018-20062 · ThinkPHP (ejecución remota)"),
    (re.compile(r"setup-config\.php|wp-admin/install\.php", re.I), "Toma de instalaciones de WordPress sin terminar"),
    (re.compile(r"xmlrpc\.php", re.I), "Fuerza bruta de contraseñas por XML-RPC de WordPress"),
    (re.compile(r"wp-login\.php", re.I), "Fuerza bruta del login de WordPress"),
    (re.compile(r"phpmyadmin|/pma/", re.I), "Paneles phpMyAdmin expuestos"),
    (re.compile(r"/actuator/gateway", re.I), "CVE-2022-22947 · Spring Cloud Gateway"),
    (re.compile(r"/actuator/(env|heapdump)", re.I), "Spring Boot Actuator expuesto (filtra variables y memoria)"),
    (re.compile(r"/autodiscover/autodiscover\.json|/mapi/", re.I), "CVE-2021-34473 · Exchange ProxyShell"),
    (re.compile(r"/remote/fgt", re.I), "CVE-2018-13379 · Fortinet SSL-VPN"),
    (re.compile(r"/GponForm", re.I), "CVE-2018-10561 · routers GPON"),
    (re.compile(r"/boaform", re.I), "Routers con servidor Boa (botnets tipo Mirai)"),
]


def scan_family(path: str) -> str:
    for fid, _, rx, _ in SCAN_FAMILIES:
        if rx.search(path):
            return fid
    return "other"


def scan_families(ips: list[dict]) -> list[dict]:
    """Per-family totals from scanner_findings() IPs (each with `hits` = {path: requests})."""
    meta = {f[0]: (f[1], f[3]) for f in SCAN_FAMILIES}
    fams: dict[str, dict] = {}
    for i in ips:
        for path, n in i["hits"].items():
            fid = scan_family(path)
            label, about = meta.get(fid, ("Otros sondeos", "Rutas que solo piden los escáneres."))
            f = fams.setdefault(fid, {"id": fid, "label": label, "about": about, "requests": 0, "ips": set(),
                                      "paths": {}, "hints": set()})
            f["requests"] += n
            f["ips"].add(i["ip"])
            f["paths"][path] = f["paths"].get(path, 0) + n
            f["hints"] |= {h for rx, h in SCAN_HINTS if rx.search(path)}
    out = []
    for f in sorted(fams.values(), key=lambda f: -f["requests"]):
        out.append({**f, "ips": len(f["ips"]), "hints": sorted(f["hints"]),
                    "paths": [p for p, _ in sorted(f["paths"].items(), key=lambda x: -x[1])[:8]]})
    return out


def block_expression(host: str, families: list[str], uses_php: bool = False) -> str | None:
    """Copyable Cloudflare custom rule (action Block, works on Free) for what the scanners probed.
    PHP/WordPress only when the sites don't run PHP; dotfiles keep /.well-known (certs, app links)."""
    p = "http.request.uri.path"
    parts = []
    if not uses_php and {"php", "wordpress"} & set(families):
        parts += [f'lower({p}) contains ".php"', f'starts_with({p}, "/wp-")']
    if "secrets" in families:
        parts.append(f'(starts_with({p}, "/.") and not starts_with({p}, "/.well-known/"))')
    if "backups" in families:
        parts += [f'ends_with(lower({p}), ".sql")', f'ends_with(lower({p}), ".bak")']
    if "java" in families:
        parts.append(f'starts_with({p}, "/actuator")')
    if not parts:
        return None
    return f'(http.host eq "{host}" and ({" or ".join(parts)}))'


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
        ua = g["dimensions"].get("userAgent") or ""
        row = hour(g)
        hit = classify(ua, None)
        if hit and hit[0] in ("script", "bot"):
            row["scripted"] += g["count"]
        fam = ua_family(ua)
        fams = row.setdefault("uas", {})
        fams[fam] = fams.get(fam, 0) + g["count"]
    for row in out.values():
        if "uas" in row and len(row["uas"]) > UA_KEEP_PER_HOUR:
            row["uas"] = dict(sorted(row["uas"].items(), key=lambda kv: -kv[1])[:UA_KEEP_PER_HOUR])
    return out


def ua_family(ua: str) -> str:
    """User-Agent without version numbers, so a browser update isn't a "new client":
    'Mozilla/5.0 (Windows NT 10.0) Chrome/120.0.1' → 'Mozilla/# (Windows NT #) Chrome/#'."""
    fam = re.sub(r"\d+(?:[._]\d+)*", "#", (ua or "").strip())
    return re.sub(r"\s+", " ", fam)[:160] or "(vacío)"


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
    uas_seen: set[str] = set()
    ua_hours = 0
    total_req = 0
    for h, d in history.items():
        if h >= hod or h < hod - timedelta(days=days):
            continue
        seen.update(c for c, n in (d.get("countries") or {}).items() if n > 0)
        if "uas" in d:
            ua_hours += 1
            uas_seen.update(d["uas"])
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
        "ua_hours": ua_hours,
        "uas_seen": sorted(uas_seen),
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
    mitigated_4xx = (live.get("mitigation") or {}).get("mitigated_4xx", 0)
    if total >= ERRORS_MIN_REQUESTS:
        share = max(status.get("4xx", 0) - mitigated_4xx, 0) / total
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


def detect_new_uas(live: dict, base: dict) -> list[dict]:
    """Clients (UA families) never seen on this endpoint that suddenly carry real volume."""
    if (base.get("ua_hours") or 0) < NEW_UA_MIN_HOURS:
        return []
    total = live.get("requests") or 0
    seen = set(base.get("uas_seen") or [])
    fams: dict[str, dict] = {}
    for u in live.get("user_agents") or []:
        f = fams.setdefault(ua_family(u.get("user_agent") or ""), {"requests": 0, "kind": u.get("kind"),
                                                                    "label": u.get("label"), "example": u.get("user_agent") or ""})
        f["requests"] += u["requests"]
    new = [{"family": k, **v} for k, v in fams.items()
           if k not in seen and v["requests"] >= NEW_UA_MIN_REQUESTS and total and v["requests"] / total >= NEW_UA_MIN_SHARE]
    if not new:
        return []
    new.sort(key=lambda x: -x["requests"])
    reqs = sum(x["requests"] for x in new)
    sev = "medium" if any(x["kind"] in ("script", "bot") for x in new) else "low"
    return [_anomaly("new_ua", sev, f"Cliente nuevo: {new[0]['label'] or new[0]['example'][:60] or '(sin User-Agent)'}"
                     + (f" y {len(new) - 1} más" if len(new) > 1 else ""),
                     f"{_pct(reqs / total)} del tráfico viene de User-Agents que nunca se vieron en este endpoint.",
                     user_agents=[{"user_agent": x["example"][:200], "label": x["label"], "requests": x["requests"]} for x in new[:10]],
                     share=round(reqs / total, 3))]


def detect_spoofing(live: dict, integrators: list[dict], expected: list[str]) -> list[dict]:
    """Someone using a registered integrator's User-Agent from somewhere that isn't the integrator.
    `integrators` = [{id, name, ips: [..], patterns: [..]}] (active ones). If the integrator has
    registered IPs, any other IP with its UA is suspicious; if it has none (many never share
    them), only Tor or a country outside `expected` is."""
    from app.services.integrators import _ua_regex, normalize_ip

    def norm(ip: str) -> str:
        try:
            return normalize_ip(ip)
        except ValueError:
            return ip
    all_ips = {norm(ip) for i in integrators for ip in i.get("ips") or []}
    rx = [(i, [_ua_regex(p) for p in i.get("patterns") or []]) for i in integrators]
    exp = set(expected)
    hits = []
    for ip in live.get("top_ips") or []:
        ua, addr = ip.get("user_agent") or "", norm(ip.get("ip") or "")
        if not ua or addr in all_ips or (ip.get("requests") or 0) < SPOOF_MIN_REQUESTS:
            continue
        for integ, pats in rx:
            if not any(r.search(ua) for r in pats):
                continue
            odd_place = ip.get("country") == TOR or (ip.get("country") not in exp and ip.get("country") not in UNKNOWN_COUNTRIES)
            if integ.get("ips") or odd_place:
                hits.append({**_ip_brief(ip), "integrator": integ["name"],
                             "reason": "IP no registrada" if integ.get("ips") else "país inusual"})
                break
    if not hits:
        return []
    names = sorted({h["integrator"] for h in hits})
    sev = "high" if sum(h["requests"] or 0 for h in hits) >= 200 or any(h["country"] == TOR for h in hits) else "medium"
    return [_anomaly("spoofing", sev, f"Posible suplantación de {', '.join(names[:3])}",
                     f"{len(hits)} IP(s) usan el User-Agent de un integrador sin ser una IP suya: alguien puede estar "
                     "haciéndose pasar por él para no levantar sospechas.",
                     ips=hits[:20], integrators=names)]


def _ip_brief(ip: dict) -> dict:
    return {k: ip.get(k) for k in ("ip", "country", "requests", "distinct_ids", "peak_rpm", "label", "user_agent", "mitigated")
            if k != "mitigated" or ip.get("mitigated") is not None}


def detect(live: dict, expected: list[str], base: dict, kind: str, window_minutes: int,
           integrators: list[dict] | None = None) -> list[dict]:
    """All anomalies for one endpoint, most severe first."""
    found = (detect_geo(live, expected, base) + detect_volume(live, base, window_minutes)
             + detect_ips(live, kind) + detect_automation(live, base, kind) + detect_errors(live, base, kind)
             + detect_new_uas(live, base) + detect_spoofing(live, integrators or [], expected))
    return sorted(mark_mitigated(found, live, window_minutes, base),
                  key=lambda a: (bool(a.get("mitigated")), -SEVERITIES.index(a["severity"])))


# ── What Cloudflare already stopped ───────────────────────────────────────────
MITIGATED_SHARE = 0.9       # an anomaly whose traffic Cloudflare stopped at least this much is not an alarm
MITIGATED_KEEP = 0.7        # once stopped, it stays "stopped" until the share falls below this (no flapping)
MITIGATED_NOTE = 0.2        # below MITIGATED_SHARE but above this, the detail says how much was stopped


def _subject(a: dict, live: dict, window_minutes: int, base: dict) -> tuple[int, int] | None:
    """(requests, stopped by Cloudflare) of the traffic that makes up the anomaly, or None if unknown."""
    mit = live.get("mitigation")
    if not mit:
        return None
    ev = a["evidence"]
    ips = {ip["ip"]: ip for ip in live.get("top_ips") or []}
    by_country = mit.get("by_country") or {}

    def of_ips(addrs) -> tuple[int, int]:
        rows = [ips[x] for x in addrs if x in ips]
        return sum(r.get("requests") or 0 for r in rows), sum(r.get("mitigated") or 0 for r in rows)

    kind = a["kind"]
    if ev.get("ips") and all("mitigated" in i for i in ev["ips"]):      # scanner IPs carry their own count
        return sum(i.get("requests") or 0 for i in ev["ips"]), sum(i["mitigated"] for i in ev["ips"])
    if ev.get("ips"):
        return of_ips(i["ip"] for i in ev["ips"])
    if kind == "tor":
        return ev.get("requests") or 0, by_country.get(TOR, 0)
    if kind == "geo":
        cs = ev.get("countries") or []
        return sum(c["requests"] for c in cs), sum(by_country.get(c["country"], 0) for c in cs)
    if kind == "automation":
        return of_ips(ip["ip"] for ip in ips.values() if ip.get("kind") in ("script", "bot"))
    if kind == "new_ua":
        fams = {ua_family(u.get("user_agent") or "") for u in ev.get("user_agents") or []}
        return of_ips(ip["ip"] for ip in ips.values() if ua_family(ip.get("user_agent") or "") in fams)
    if kind == "volume":                 # the excess over the usual volume is what has to be stopped
        total = live.get("requests") or 0
        excess = total - (base.get("rpm") or 0) * window_minutes
        return (round(excess), min(mit.get("mitigated", 0), round(excess))) if excess > 0 else None
    return None


def mark_mitigated(anomalies: list[dict], live: dict, window_minutes: int = 15, base: dict | None = None) -> list[dict]:
    """Annotates each anomaly with how much of its traffic Cloudflare already stopped (block, challenge,
    rate limit). At ≥ MITIGATED_SHARE it is marked `mitigated`, drops to low severity and is not notified:
    it is already handled. The original severity is kept in the evidence."""
    out = []
    for a in anomalies:
        sub = _subject(a, live, window_minutes, base or {})
        if not sub or not sub[0]:
            out.append(a)
            continue
        reqs, stopped = sub
        share = round(min(stopped / reqs, 1.0), 3)
        a = {**a, "evidence": {**a["evidence"], "cf_mitigated_share": share}}
        if share >= MITIGATED_SHARE:
            a["evidence"].update(mitigated=True, original_severity=a["severity"])
            a.update(mitigated=True, severity="low",
                     detail=a["detail"] + f" Cloudflare ya frenó el {_pct(share)} de este tráfico (bloqueo/desafío): no hace falta actuar.")
        elif share >= MITIGATED_NOTE:
            a["detail"] += f" Cloudflare ya frenó el {_pct(share)}; el resto pasó."
        out.append(a)
    return out


def keep_mitigated(anomaly: dict, was_mitigated: bool) -> dict:
    """Hysteresis: an incident already marked as stopped stays so while Cloudflare stops ≥ MITIGATED_KEEP."""
    share = anomaly["evidence"].get("cf_mitigated_share")
    if not was_mitigated or anomaly.get("mitigated") or share is None or share < MITIGATED_KEEP:
        return anomaly
    return {**anomaly, "mitigated": True, "severity": "low",
            "evidence": {**anomaly["evidence"], "mitigated": True, "original_severity": anomaly["severity"]}}


def scanner_findings(rows: list[dict], host: str = "", uses_php: bool = False, mitigation: dict | None = None) -> dict:
    """Rows grouped by (clientIP, clientRequestPath, clientCountryName, userAgent) for the scanner
    patterns → summary + anomaly (if any IP probed ≥ SCANNER_MIN_PATHS distinct paths).
    `mitigation` = endpoint_security.summarize_mitigation() of the same filter, when the plan allows it."""
    by_ip: dict[str, dict] = {}
    total = 0
    for g in rows:
        d = g["dimensions"]
        total += g["count"]
        ip = by_ip.setdefault(d["clientIP"], {"ip": d["clientIP"], "country": d.get("clientCountryName") or "",
                                              "user_agent": d.get("userAgent") or "", "requests": 0, "hits": {}})
        ip["requests"] += g["count"]
        path = d["clientRequestPath"][:120]
        ip["hits"][path] = ip["hits"].get(path, 0) + g["count"]
    ips = sorted(by_ip.values(), key=lambda i: (-len(i["hits"]), -i["requests"]))
    families = scan_families(ips)
    for i in ips:
        i["distinct_paths"] = len(i["hits"])
        i["families"] = sorted({scan_family(p) for p in i["hits"]})
        i["paths"] = sorted(i.pop("hits"))[:15]
        if mitigation:
            i["mitigated"] = min(mitigation["by_ip"].get(i["ip"], 0), i["requests"])
    scanners = [i for i in ips if i["distinct_paths"] >= SCANNER_MIN_PATHS]
    anomaly = None
    if scanners:
        sev = "high" if len(scanners) >= 5 or total >= 500 else "medium"
        seen = {f for i in scanners for f in i["families"]}
        labels = [f["label"] for f in families if f["id"] in seen and f["id"] != "other"][:3]
        what = f"Búsqueda de {', '.join(labels)}" if labels else "Escaneo de vulnerabilidades"
        hints = sorted({h for f in families if f["id"] in seen for h in f["hints"]})
        anomaly = _anomaly("scanner", sev, f"{what} desde {len(scanners)} IP(s)",
                           "Pedidos a archivos y paneles que no existen en el sitio: es el reconocimiento previo a un ataque."
                           + (f" Exploits conocidos: {'; '.join(hints[:4])}." if hints else ""),
                           ips=scanners[:20], requests=total, families=[f["id"] for f in families])
        anomaly = mark_mitigated([anomaly], {"mitigation": mitigation})[0]
    block = block_expression(host, [f["id"] for f in families], uses_php) if host and families else None
    stopped = sum(i.get("mitigated") or 0 for i in ips) if mitigation else None
    return {"requests": total, "ips": ips[:50], "families": families, "block_rule": block, "anomaly": anomaly,
            "mitigated": stopped, "mitigated_share": round(stopped / total, 3) if stopped is not None and total else None}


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


def stopped_text(endpoint_label: str, anomaly: dict, base_url: str = "") -> str:
    """Short follow-up for an incident that was alerted and that Cloudflare now stops."""
    share = anomaly["evidence"].get("cf_mitigated_share")
    lines = [f"🛡️ *Seguridad — ahora frenado por Cloudflare*",
             f"*{anomaly['title']}* — {endpoint_label}",
             f"Cloudflare ya bloquea o desafía el {_pct(share)} de este tráfico: no hace falta actuar." if share is not None
             else "Cloudflare ya bloquea o desafía este tráfico: no hace falta actuar.",
             "Si deja de frenarlo, vuelve a llegar la alerta."]
    if base_url:
        lines.append(f"{base_url.rstrip('/')}/security")
    return "\n".join(lines)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ── Allowlist ("conocido / silenciar") ────────────────────────────────────────

ALLOW_TYPES = ("ip", "ua", "kind")


def active_allow(rules: list[dict], now: datetime, endpoint_key: str | None) -> list[dict]:
    """Rules in force for an endpoint: not expired, global (endpoint_key None) or for this key."""
    return [r for r in rules if (not r.get("expires_at") or r["expires_at"] > now)
            and (not r.get("endpoint_key") or r["endpoint_key"] == endpoint_key)]


def _ua_allowed(ua: str, rules: list[dict]) -> bool:
    return any(r["type"] == "ua" and r["value"] and r["value"] in (ua or "") for r in rules)


def apply_allow_to_live(live: dict, rules: list[dict]) -> dict:
    """Takes allowed IPs and User-Agents out of the live analysis before the detectors run: their
    requests leave the totals, the country counts and the IP / UA lists."""
    ips = {r["value"] for r in rules if r["type"] == "ip"}
    if not ips and not any(r["type"] == "ua" for r in rules):
        return live
    keep, drop = [], []
    for ip in live.get("top_ips") or []:
        (drop if ip.get("ip") in ips or _ua_allowed(ip.get("user_agent") or "", rules) else keep).append(ip)
    removed = sum(ip.get("requests") or 0 for ip in drop)
    by_country: dict[str, int] = {}
    for ip in drop:
        by_country[ip.get("country") or ""] = by_country.get(ip.get("country") or "", 0) + (ip.get("requests") or 0)
    countries = [{**c, "requests": c["requests"] - by_country.get(c["country"], 0)} for c in live.get("countries") or []]
    uas = [u for u in live.get("user_agents") or [] if not _ua_allowed(u.get("user_agent") or "", rules)]
    ua_removed = sum(u["requests"] for u in live.get("user_agents") or []) - sum(u["requests"] for u in uas)
    removed = max(removed, ua_removed)
    return {**live, "requests": max((live.get("requests") or 0) - removed, 0), "top_ips": keep,
            "countries": [c for c in countries if c["requests"] > 0], "user_agents": uas, "allowed_requests": removed}


def apply_allow_to_anomalies(anomalies: list[dict], rules: list[dict]) -> list[dict]:
    """Drops muted kinds, and allowed IPs from the evidence (an IP-based anomaly left without IPs goes)."""
    muted = {r["value"] for r in rules if r["type"] == "kind"}
    ips = {r["value"] for r in rules if r["type"] == "ip"}
    out = []
    for a in anomalies:
        if a["kind"] in muted:
            continue
        ev = a["evidence"].get("ips")
        if ev is not None and (ips or any(r["type"] == "ua" for r in rules)):
            left = [i for i in ev if i.get("ip") not in ips and not _ua_allowed(i.get("user_agent") or "", rules)]
            if not left and ev:
                continue
            a = {**a, "evidence": {**a["evidence"], "ips": left}}
        out.append(a)
    return out


# ── Repeat offenders and weekly digest ────────────────────────────────────────

def repeat_offenders(incidents: list[dict], min_incidents: int = 2) -> list[dict]:
    """IPs that show up in the evidence of several incidents (or on several endpoints).
    `incidents` = [{id, endpoint_key, endpoint_label, kind, severity, last_seen, evidence}]."""
    by_ip: dict[str, dict] = {}
    for inc in incidents:
        for ip in inc["evidence"].get("ips") or []:
            addr = ip.get("ip")
            if not addr:
                continue
            e = by_ip.setdefault(addr, {"ip": addr, "country": ip.get("country") or "", "incidents": set(), "endpoints": set(),
                                        "kinds": set(), "worst": "low", "requests": 0, "first_seen": inc["last_seen"],
                                        "last_seen": inc["last_seen"], "user_agent": ip.get("user_agent") or ""})
            e["incidents"].add(inc["id"])
            e["endpoints"].add(inc.get("endpoint_label") or inc["endpoint_key"])
            e["kinds"].add(inc["kind"])
            e["requests"] += ip.get("requests") or 0
            e["first_seen"] = min(e["first_seen"], inc["last_seen"])
            e["last_seen"] = max(e["last_seen"], inc["last_seen"])
            if SEVERITIES.index(inc["severity"]) > SEVERITIES.index(e["worst"]):
                e["worst"] = inc["severity"]
    out = []
    for e in by_ip.values():
        if len(e["incidents"]) >= min_incidents or len(e["endpoints"]) >= 2:
            out.append({**e, "incidents": len(e["incidents"]), "endpoints": sorted(e["endpoints"]), "kinds": sorted(e["kinds"])})
    return sorted(out, key=lambda e: (-e["incidents"], -SEVERITIES.index(e["worst"]), -e["requests"]))


KIND_NAMES = {"geo": "Países no esperados", "tor": "Tor", "volume": "Picos de tráfico", "enumeration": "Enumeración de IDs",
              "rate": "Ráfagas por IP", "automation": "Scripts/bots", "errors_4xx": "Errores 4xx", "errors_5xx": "Errores 5xx",
              "scanner": "Escaneos", "new_ua": "Clientes nuevos", "spoofing": "Suplantación de integrador",
              "dns_change": "Cambios de DNS", "cert_expiry": "Certificado por vencer", "cert_new": "Certificados nuevos",
              "exposed_file": "Archivos expuestos", "posture": "Postura empeoró", "integrator_spike": "Tráfico raro de integrador"}


def incident_label(key: str, labels: dict[str, str]) -> str:
    """Human name for an incident's endpoint key: a watched URL's label, an "A → B" key as is,
    otherwise a host or zone."""
    return labels.get(key) or (key if "→" in key else f"{key} (todo el sitio)")


def digest_text(incidents: list[dict], offenders: list[dict], posture: list[dict], open_now: int, base_url: str = "") -> str:
    """Weekly Google Chat summary. `incidents` = the ones seen in the last 7 days."""
    lines = ["🛡️ *Seguridad — resumen semanal*"]
    if not incidents:
        lines.append("Sin incidentes en los últimos 7 días.")
    else:
        sev = {s: sum(1 for i in incidents if i["severity"] == s) for s in SEVERITIES}
        lines.append(f"{len(incidents)} incidente(s): {sev['high']} alta, {sev['medium']} media, {sev['low']} baja · {open_now} abierto(s) ahora")
        kinds: dict[str, int] = {}
        for i in incidents:
            kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
        lines.append("Tipos: " + ", ".join(f"{KIND_NAMES.get(k, k)} ({n})" for k, n in sorted(kinds.items(), key=lambda kv: -kv[1])))
        eps: dict[str, int] = {}
        for i in incidents:
            eps[i.get("endpoint_label") or i["endpoint_key"]] = eps.get(i.get("endpoint_label") or i["endpoint_key"], 0) + 1
        lines.append("Más afectados: " + ", ".join(f"{k} ({n})" for k, n in sorted(eps.items(), key=lambda kv: -kv[1])[:3]))
        shielded = sum(1 for i in incidents if (i.get("evidence") or {}).get("mitigated"))
        if shielded:
            lines.append(f"🛡️ {shielded} de ellos ya los estaba frenando Cloudflare.")
    if offenders:
        lines.append("IPs reincidentes: " + ", ".join(f"{o['ip']} ({o['country'] or '?'}, {o['incidents']} inc.)" for o in offenders[:5]))
    for z in posture:
        bad = [c["label"] for c in z.get("checks") or [] if c["status"] == "fail"]
        score = z.get("score")
        lines.append(f"Postura {z['zone']}: {score if score is not None else '?'}/100" + (f" — falta: {', '.join(bad[:3])}" if bad else ""))
    if base_url:
        lines.append(f"{base_url.rstrip('/')}/security")
    return "\n".join(lines)
