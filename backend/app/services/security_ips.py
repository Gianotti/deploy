"""/security → IPs: every IP seen on the watched hosts, per UTC hour, with a verdict. Pure: no DB, no network.

The verdict is our own explainable score (no data leaves the server): each signal adds points and
says why. `collect()` turns the Cloudflare GraphQL rows of one host into per (hour, IP) aggregates;
`assess()` scores one aggregate:

  scanner paths (.env, wp-login…)  +3, +5 from SCANNER_MIN_PATHS distinct paths, +2 a known exploit
  login / payments with ≥50% 4xx   +4 (credential stuffing / card testing)
  ≥60% 4xx overall                 +2
  ID enumeration                   +3 (many distinct ids under the same path template)
  burst                            +3 (peak req/min), high hourly volume +2
  script / empty User-Agent        +2
  Tor                              +3, unexpected country +1

Known traffic is never an attacker: a registered integrator IP, an allowlisted IP or UA, or our own
probes get verdict `conocido`. An integrator's UA from an unregistered IP keeps its score (it may be
spoofed) minus 2. Cloudflare already stopping ≥ MITIGATED_SHARE of the IP's requests is noted, and
such IPs are not sent to Chat.

Verdict: score ≥ ATTACK_SCORE → ataque, ≥ SUSPECT_SCORE → sospechoso, else normal.
Severity: ataque high from HIGH_SCORE (else medium), sospechoso medium from 4 (else low).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.services import cloudflare_service as cf
from app.services import endpoint_security as es
from app.services import security_anomalies as sa
from app.services import security_redirects as rd

KEEP_TOP = 200                 # IPs stored per host and hour by requests (plus every one with a signal)
ATTACK_SCORE = 6
SUSPECT_SCORE = 3
HIGH_SCORE = 8
SCANNER_MIN_PATHS = sa.SCANNER_MIN_PATHS
AUTH_MIN_REQUESTS = 20
AUTH_ERR_SHARE = 0.5
ERR_MIN_REQUESTS = 30
ERR_SHARE = 0.6
ENUM_MIN_IDS = 50
BURST_RPM = {"login": 20, "payments": 30, "api": 300, "public": 120}
VOLUME_HOUR = 3000
MITIGATED_SHARE = 0.9
NOTIFY_AGAIN = timedelta(hours=24)
NOTIFY_MAX = 15

VERDICTS = ("conocido", "normal", "sospechoso", "ataque")
ATTACK_TYPES = {
    "scan": "Escaneo de vulnerabilidades",
    "exploit": "Intento de exploit conocido",
    "credentials": "Fuerza bruta / credential stuffing",
    "carding": "Prueba de tarjetas",
    "errors": "Sondeo (muchos errores)",
    "enumeration": "Enumeración de IDs",
    "burst": "Ráfaga / DoS",
    "scraping": "Scraping / bot",
    "bot": "Bot / script",
    "anonymizer": "Tor / anonimizador",
    "dead_url": "Uso de URL dada de baja",
}
DEAD_URL_POINTS = 3

_SCANNER_RX = re.compile("|".join(
    re.escape(p.strip("%")).replace("%", ".*") for p in sa.scanner_patterns(uses_php=True)))
_PHP_RX = re.compile(r"\.(php\d?|phtml)\b", re.I)


# ── Aggregation ───────────────────────────────────────────────────────────────

def is_scanner_path(path: str, uses_php: bool = False) -> bool:
    return bool(_SCANNER_RX.search(path or "")) or (not uses_php and bool(_PHP_RX.search(path or "")))


def _agg(out: dict, hour: str, ip: str) -> dict:
    return out.setdefault((hour, ip), {
        "hour": hour, "ip": ip, "requests": 0, "country": "", "status": {}, "paths": {}, "uas": {},
        "peak_rpm": 0, "scan": {}, "mitigated": 0})


def collect(z: dict, mit_rows: list[dict] | None = None, mit_mode: str | None = None,
            uses_php: bool = False) -> dict[tuple[str, str], dict]:
    """GraphQL aliases of one host (`ips`, `status`, `paths`, `uas`, `minutes`, `scan`) plus the
    optional mitigation rows → {(hour ISO, ip): aggregate}."""
    out: dict[tuple[str, str], dict] = {}
    for g in z.get("ips") or []:
        d = g["dimensions"]
        a = _agg(out, d["datetimeHour"], d["clientIP"])
        a["requests"] += g["count"]
        a["country"] = a["country"] or d.get("clientCountryName") or ""
    for g in z.get("status") or []:
        d = g["dimensions"]
        a = _agg(out, d["datetimeHour"], d["clientIP"])
        code = str(d.get("edgeResponseStatus") or 0)
        a["status"][code] = a["status"].get(code, 0) + g["count"]
    for g in z.get("paths") or []:
        d = g["dimensions"]
        a = _agg(out, d["datetimeHour"], d["clientIP"])
        p = d.get("clientRequestPath") or "/"
        a["paths"][p] = a["paths"].get(p, 0) + g["count"]
    for g in z.get("uas") or []:
        d = g["dimensions"]
        a = _agg(out, d["datetimeHour"], d["clientIP"])
        u = d.get("userAgent") or ""
        a["uas"][u] = a["uas"].get(u, 0) + g["count"]
    for g in z.get("minutes") or []:
        d = g["dimensions"]
        hour = d["datetimeMinute"][:13] + ":00:00Z"
        a = _agg(out, hour, d["clientIP"])
        a["peak_rpm"] = max(a["peak_rpm"], g["count"])
    for g in z.get("scan") or []:
        d = g["dimensions"]
        p = d.get("clientRequestPath") or ""
        if not is_scanner_path(p, uses_php):
            continue
        a = _agg(out, d["datetimeHour"], d["clientIP"])
        a["scan"][p] = a["scan"].get(p, 0) + g["count"]
        a["country"] = a["country"] or d.get("clientCountryName") or ""
    for g in mit_rows or []:
        d = g["dimensions"]
        if mit_mode and es.is_mitigated(d, mit_mode):
            a = _agg(out, d["datetimeHour"], d["clientIP"])
            a["mitigated"] += g["count"]
    for a in out.values():
        # status/paths/scan come from separately limited queries: requests is at least what they saw
        a["requests"] = max(a["requests"], sum(a["status"].values()), sum(a["scan"].values()), a["mitigated"])
    return out


# ── Scoring ───────────────────────────────────────────────────────────────────

def _like(pattern: str, ua: str) -> bool:
    """Integrator UA patterns: 'contains', case-sensitive, `_` = any single char (Cloudflare like)."""
    rx = ".".join(re.escape(part) for part in pattern.split("_"))
    return bool(re.search(rx, ua or ""))


def _kind_for(path: str, endpoints: list[dict]) -> str | None:
    """Sensitivity of the longest watched prefix that contains this path."""
    best = None
    for e in endpoints:
        pre = e.get("path_prefix") or "/"
        if (path.startswith(pre) or path == pre.rstrip("/")) and (best is None or len(pre) > len(best["path_prefix"] or "")):
            best = e
    return (best or {}).get("kind")


def _signal(sid: str, points: int, label: str, kind: str | None = None) -> dict:
    return {"id": sid, "points": points, "label": label, "type": kind}


def _top(d: dict, n: int) -> list[str]:
    return [k for k, _ in sorted(d.items(), key=lambda kv: -kv[1])[:n]]


def _top_items(d: dict, n: int) -> list[tuple]:
    return sorted(d.items(), key=lambda kv: -kv[1])[:n]


def assess(a: dict, ctx: dict) -> dict:
    """Score one (hour, IP) aggregate. `ctx`: endpoints [{path_prefix, kind}] of the host, expected
    countries, integrators [{name, ips, patterns}], allow (active rules), probe_ua, dead (the host's
    redirected old URLs [{path, match}])."""
    req = a["requests"] or 0
    ua_main = _top(a["uas"], 1)[0] if a["uas"] else ""
    signals: list[dict] = []

    # Known traffic first: never an attacker
    for i in ctx.get("integrators") or []:
        if a["ip"] in (i.get("ips") or []):
            return _result(a, ua_main, [_signal("integrator", 0, f"IP registrada del integrador {i['name']}")], known=True)
    allow = ctx.get("allow") or []
    if any(r["type"] == "ip" and r["value"] == a["ip"] for r in allow):
        return _result(a, ua_main, [_signal("allow", 0, "IP en la lista de tráfico conocido")], known=True)
    uas = list(a["uas"]) or [""]
    if ctx.get("probe_ua") and any(ctx["probe_ua"] in u for u in uas):
        return _result(a, ua_main, [_signal("probe", 0, "Nuestros chequeos de Exposición")], known=True)
    if a["uas"] and all(any(r["type"] == "ua" and r["value"] and r["value"] in u for r in allow) for u in a["uas"]):
        return _result(a, ua_main, [_signal("allow", 0, "User-Agent en la lista de tráfico conocido")], known=True)

    # Scanner probes
    scan = a["scan"]
    if scan:
        fams = sorted({sa.scan_family(p) for p in scan})
        labels = {f[0]: f[1] for f in sa.SCAN_FAMILIES}
        fam_txt = ", ".join(labels.get(f, "otros") for f in fams)
        n = len(scan)
        signals.append(_signal("scanner", 5 if n >= SCANNER_MIN_PATHS else 3,
                               f"Pidió {n} ruta{'s' if n != 1 else ''} de escáner ({fam_txt}): {', '.join(_top(scan, 3))}", "scan"))
        hints = sorted({h for p in scan for rx, h in sa.SCAN_HINTS if rx.search(p)})
        if hints:
            signals.append(_signal("exploit", 2, "Exploit conocido: " + "; ".join(hints[:3]), "exploit"))

    # Errors on sensitive endpoints / overall
    paths = a["paths"]
    status = {int(k): v for k, v in a["status"].items()}
    e4 = sum(v for k, v in status.items() if 400 <= k < 500) - a.get("mitigated", 0)
    e4 = max(e4, 0)
    sensitive = {}
    for p, n in paths.items():
        k = _kind_for(p, ctx.get("endpoints") or [])
        if k in ("login", "payments"):
            sensitive[k] = sensitive.get(k, 0) + n
    auth_req = sum(sensitive.values())
    share4 = e4 / req if req else 0.0
    if auth_req >= AUTH_MIN_REQUESTS and share4 >= AUTH_ERR_SHARE:
        k = max(sensitive, key=sensitive.get)
        what = "login" if k == "login" else "pagos"
        signals.append(_signal("auth_errors", 4, f"{auth_req} requests a {what} con {round(share4 * 100)}% de errores 4xx",
                               "credentials" if k == "login" else "carding"))
    elif req >= ERR_MIN_REQUESTS and share4 >= ERR_SHARE:
        signals.append(_signal("errors", 2, f"{round(share4 * 100)}% de sus {req} requests dieron 4xx", "errors"))

    # ID enumeration: many distinct ids under one path template
    templates: dict[str, set] = {}
    for p in paths:
        t = cf.mask_path(p)
        if t != p:
            templates.setdefault(t, set()).add(p)
    if templates:
        t, ids = max(templates.items(), key=lambda kv: len(kv[1]))
        if len(ids) >= ENUM_MIN_IDS:
            signals.append(_signal("enumeration", 3, f"{len(ids)} IDs distintos en {t}", "enumeration"))

    # Rate
    limit = BURST_RPM["public"]
    if auth_req >= AUTH_MIN_REQUESTS:
        limit = min(BURST_RPM[k] for k in sensitive)
    if a["peak_rpm"] >= limit:
        signals.append(_signal("burst", 3, f"Pico de {a['peak_rpm']} req/min", "burst"))
    if req >= VOLUME_HOUR:
        signals.append(_signal("volume", 2, f"{req} requests en la hora", "scraping"))

    # Old URLs sent away by /security → Redirects: nobody legit should still call them
    dead = {}
    for r in ctx.get("dead") or []:
        n = sum(v for p, v in paths.items() if rd.path_matches(p, r))
        if n:
            dead[r["path"]] = dead.get(r["path"], 0) + n
    if dead:
        signals.append(_signal("dead_url", DEAD_URL_POINTS,
                               f"Pega a URL{'s' if len(dead) > 1 else ''} dada{'s' if len(dead) > 1 else ''} de baja: "
                               + ", ".join(f"{p} ({v})" for p, v in _top_items(dead, 3)), "dead_url"))

    # Client
    cls = cf.classify(ua_main, None)
    if cls and cls[0] == "script":
        signals.append(_signal("script", 2, f"Cliente automatizado ({cls[1]})", "bot"))

    # Origin
    c = a["country"]
    if c == sa.TOR:
        signals.append(_signal("tor", 3, "Sale por la red Tor", "anonymizer"))
    elif c and c not in sa.UNKNOWN_COUNTRIES and ctx.get("countries") and c not in ctx["countries"]:
        signals.append(_signal("country", 1, f"País no esperado ({c})"))

    # An integrator's UA from an IP it never registered: lowers the score, but it can be spoofed
    for i in ctx.get("integrators") or []:
        if any(_like(p, u) for p in i.get("patterns") or [] for u in a["uas"]):
            signals.append(_signal("integrator_ua", -2, f"User-Agent del integrador {i['name']} (IP no registrada)"))
            break

    mit = a.get("mitigated", 0)
    if mit and req:
        share = mit / req
        signals.append(_signal("mitigated", 0, f"Cloudflare frenó {round(share * 100)}% de sus requests"))
    return _result(a, ua_main, signals)


def _result(a: dict, ua_main: str, signals: list[dict], known: bool = False) -> dict:
    score = max(0, sum(s["points"] for s in signals))
    if known:
        verdict, severity = "conocido", ""
    elif score >= ATTACK_SCORE:
        verdict, severity = "ataque", "high" if score >= HIGH_SCORE else "medium"
    elif score >= SUSPECT_SCORE:
        verdict, severity = "sospechoso", "medium" if score >= 4 else "low"
    else:
        verdict, severity = "normal", ""
    types: list[str] = []
    for s in sorted(signals, key=lambda s: -s["points"]):
        if s["type"] and s["points"] > 0 and s["type"] not in types:
            types.append(s["type"])
    req = a["requests"] or 0
    status = {int(k): v for k, v in a["status"].items()}
    return {
        "hour": a["hour"], "ip": a["ip"], "requests": req, "country": a["country"],
        "e4xx": sum(v for k, v in status.items() if 400 <= k < 500),
        "e5xx": sum(v for k, v in status.items() if k >= 500),
        "mitigated": a.get("mitigated", 0),
        "stopped": bool(req) and a.get("mitigated", 0) / req >= MITIGATED_SHARE,
        "peak_rpm": a["peak_rpm"], "ua": ua_main[:300], "paths": _top({**a["paths"], **a["scan"]}, 5),
        "score": score, "verdict": verdict, "severity": severity, "types": types, "signals": signals,
    }


def keep(rows: list[dict], top: int = KEEP_TOP) -> list[dict]:
    """Per hour: the `top` IPs by requests plus every IP with a positive signal or that is known."""
    out = []
    by_hour: dict[str, list[dict]] = {}
    for r in rows:
        by_hour.setdefault(r["hour"], []).append(r)
    for hour_rows in by_hour.values():
        hour_rows.sort(key=lambda r: -r["requests"])
        for n, r in enumerate(hour_rows):
            if n < top or r["score"] > 0 or r["verdict"] == "conocido" and r["requests"] >= 10:
                out.append(r)
    return out


# ── Rollup and notification ───────────────────────────────────────────────────

def rollup(rows: list[dict]) -> list[dict]:
    """Hour rows (each with `host`) → one entry per IP: worst verdict, max score, totals, hosts, types."""
    ips: dict[str, dict] = {}
    for r in rows:
        e = ips.setdefault(r["ip"], {"ip": r["ip"], "country": r["country"], "requests": 0, "mitigated": 0, "hours": set(),
                                     "hosts": set(), "types": [], "score": 0, "verdict": r["verdict"], "severity": "",
                                     "first_seen": r["hour"], "last_seen": r["hour"], "signals": [], "ua": r["ua"]})
        e["requests"] += r["requests"]
        e["mitigated"] += r["mitigated"]
        e["hours"].add(r["hour"])
        e["hosts"].add(r["host"])
        e["country"] = e["country"] or r["country"]
        e["first_seen"] = min(e["first_seen"], r["hour"])
        e["last_seen"] = max(e["last_seen"], r["hour"])
        for t in r["types"]:
            if t not in e["types"]:
                e["types"].append(t)
        if VERDICTS.index(r["verdict"]) > VERDICTS.index(e["verdict"]):
            e["verdict"] = r["verdict"]
        if r["score"] > e["score"] or (r["score"] == e["score"] and not e["signals"]):
            e["score"], e["severity"], e["signals"], e["ua"] = r["score"], r["severity"], r["signals"], r["ua"]
    out = []
    for e in ips.values():
        e["hours"], e["hosts"] = len(e["hours"]), sorted(e["hosts"])
        e["stopped"] = bool(e["requests"]) and e["mitigated"] / e["requests"] >= MITIGATED_SHARE
        out.append(e)
    out.sort(key=lambda e: (-VERDICTS.index(e["verdict"]), -e["score"], -e["requests"]))
    return out


def to_notify(rows: list[dict], notified: dict[str, str], now: datetime) -> list[dict]:
    """High-severity attackers Cloudflare isn't stopping, not sent in the last NOTIFY_AGAIN.
    `notified` = {ip: ISO time sent}. One entry per IP, highest score first."""
    best: dict[str, dict] = {}
    for r in rows:
        if r["verdict"] != "ataque" or r["severity"] != "high" or r["stopped"]:
            continue
        sent = notified.get(r["ip"])
        if sent and now - datetime.fromisoformat(sent.replace("Z", "+00:00")) < NOTIFY_AGAIN:
            continue
        if r["ip"] not in best or r["score"] > best[r["ip"]]["score"]:
            best[r["ip"]] = r
    return sorted(best.values(), key=lambda r: (-r["score"], -r["requests"]))


def prune_notified(notified: dict[str, str], now: datetime, keep_days: int = 7) -> dict[str, str]:
    lim = now - timedelta(days=keep_days)
    return {ip: t for ip, t in notified.items() if datetime.fromisoformat(t.replace("Z", "+00:00")) >= lim}


def chat_text(rows: list[dict], base_url: str = "") -> str:
    n = len(rows)
    lines = [f"🎯 *Seguridad — {n} IP{'s' if n != 1 else ''} atacante{'s' if n != 1 else ''} nueva{'s' if n != 1 else ''}*",
             "Cloudflare no las está frenando:"]
    for r in rows[:NOTIFY_MAX]:
        types = ", ".join(ATTACK_TYPES.get(t, t) for t in r["types"][:2]) or "—"
        lines.append(f"• {r['ip']} ({r['country'] or '?'}) en {r['host']} — {types} — {r['requests']} req, puntaje {r['score']}")
    if n > NOTIFY_MAX:
        lines.append(f"… y {n - NOTIFY_MAX} más")
    if base_url:
        lines.append(f"{base_url.rstrip('/')}/security")
    return "\n".join(lines)
