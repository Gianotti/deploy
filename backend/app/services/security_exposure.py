"""Exposure checks for /security → Exposición. Pure: no DB, no network (the fetches live in
api/endpoints/security_exposure.py), so every rule here is unit-tested.

What it looks at, all free:
- DNS records of every Cloudflare zone, diffed against the last snapshot (a hijacked or edited
  record is one of the most damaging attacks and nothing else would show it).
- TLS certificates of our hosts (expiry) and Certificate Transparency (crt.sh): certificates
  issued for names that aren't in our DNS can mean phishing or a forgotten subdomain.
- Our own sites: files that must never be served (.env, .git, backups…) and security headers.
- E-mail authentication (SPF / DKIM / DMARC), read from the zone's own DNS records.
- Posture regressions (a check that was OK and no longer is) and integrator traffic spikes.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from statistics import median

PROBE_UA = "DeployWM-SecurityCheck/1.0"

# path → signature that proves the real file came back (an SPA answering 200 with its HTML for
# every path must not count as exposed). Matched against the first bytes of the body.
PROBES: list[tuple[str, str, re.Pattern]] = [
    ("/.env", "Variables de entorno (claves, contraseñas)", re.compile(r"(?m)^\s*[A-Z][A-Z0-9_]{2,}\s*=\s*\S")),
    ("/.git/config", "Repositorio git (código fuente)", re.compile(r"\[core\]")),
    ("/.git/HEAD", "Repositorio git (código fuente)", re.compile(r"^ref: refs/")),
    ("/.aws/credentials", "Credenciales de AWS", re.compile(r"aws_access_key_id", re.I)),
    ("/.npmrc", "Token de npm", re.compile(r"_authToken")),
    ("/.DS_Store", "Listado de archivos (macOS)", re.compile(r"Bud1")),
    ("/phpinfo.php", "Configuración de PHP", re.compile(r"PHP Version|phpinfo\(\)")),
    ("/server-status", "Estado interno de Apache", re.compile(r"Apache Server Status")),
    ("/actuator/env", "Variables de Spring Boot", re.compile(r"propertySources|activeProfiles")),
    ("/docker-compose.yml", "Configuración de Docker", re.compile(r"(?m)^services:\s*$")),
    ("/backup.sql", "Volcado de base de datos", re.compile(r"CREATE TABLE|INSERT INTO", re.I)),
    ("/dump.sql", "Volcado de base de datos", re.compile(r"CREATE TABLE|INSERT INTO", re.I)),
    ("/db.sql", "Volcado de base de datos", re.compile(r"CREATE TABLE|INSERT INTO", re.I)),
    ("/backup.zip", "Backup comprimido", re.compile(r"^PK\x03\x04")),
    ("/wp-config.php.bak", "Configuración de WordPress", re.compile(r"DB_PASSWORD")),
]

CERT_HIGH_DAYS = 7
CERT_MEDIUM_DAYS = 14
CERT_WARN_DAYS = 30
HSTS_MIN_AGE = 15552000            # 180 days
SPIKE_FACTOR = 3.0
SPIKE_MIN_REQUESTS = 1000
SPIKE_MIN_DAYS = 5
NEW_PATH_MIN_REQUESTS = 100
CT_KEEP = 5000                     # crt.sh ids remembered per zone

DNS_SEVERITY = {"NS": "high", "MX": "high", "A": "medium", "AAAA": "medium", "CNAME": "medium"}


def _sev_max(items: list[str]) -> str:
    order = ["low", "medium", "high"]
    return max(items, key=order.index) if items else "low"


def _anomaly(kind: str, severity: str, title: str, detail: str, **evidence) -> dict:
    return {"kind": kind, "severity": severity, "title": title, "detail": detail, "evidence": evidence}


# ── DNS ───────────────────────────────────────────────────────────────────────

def compact_records(records: list[dict]) -> list[dict]:
    """Cloudflare dns_records → what we compare (TTL and ids are noise)."""
    out = [{"type": r.get("type") or "", "name": (r.get("name") or "").lower(), "content": str(r.get("content") or ""),
            "proxied": bool(r.get("proxied"))} for r in records]
    return sorted(out, key=lambda r: (r["name"], r["type"], r["content"]))


def diff_dns(old: list[dict], new: list[dict]) -> list[dict]:
    """[{change: added|removed|unproxied|proxied, type, name, content}] between two snapshots."""
    key = lambda r: (r["type"], r["name"], r["content"])  # noqa: E731
    o = {key(r): r for r in old}
    n = {key(r): r for r in new}
    out = [{"change": "added", **n[k]} for k in n.keys() - o.keys()]
    out += [{"change": "removed", **o[k]} for k in o.keys() - n.keys()]
    for k in n.keys() & o.keys():
        if o[k]["proxied"] != n[k]["proxied"]:
            out.append({"change": "unproxied" if o[k]["proxied"] else "proxied", **n[k]})
    return sorted(out, key=lambda c: (c["name"], c["type"], c["change"]))


def dns_anomaly(zone: str, changes: list[dict]) -> dict | None:
    if not changes:
        return None
    sevs = [DNS_SEVERITY.get(c["type"], "low") for c in changes]
    # a record taken out of the proxy exposes the origin's real IP
    sevs += ["medium" for c in changes if c["change"] == "unproxied"]
    words = {"added": "nuevo", "removed": "borrado", "unproxied": "sin proxy", "proxied": "con proxy"}
    first = changes[0]
    return _anomaly("dns_change", _sev_max(sevs), f"Cambió el DNS de {zone}: {first['type']} {first['name']} ({words[first['change']]})"
                    + (f" y {len(changes) - 1} más" if len(changes) > 1 else ""),
                    "Si nadie del equipo hizo este cambio, revisá ya quién tiene acceso a la cuenta de Cloudflare.",
                    changes=changes[:30])


# ── Certificates ──────────────────────────────────────────────────────────────

def cert_status(host: str, not_after: datetime | None, issuer: str, now: datetime, error: str | None = None) -> dict:
    """One host's certificate summary + anomaly when it is close to expiring."""
    if error or not not_after:
        return {"host": host, "status": "unknown", "detail": error or "sin datos", "days_left": None, "issuer": issuer, "anomaly": None}
    days = (not_after - now).days
    sev = "high" if days < CERT_HIGH_DAYS else "medium" if days < CERT_MEDIUM_DAYS else None
    status = "fail" if days < CERT_MEDIUM_DAYS else "warn" if days < CERT_WARN_DAYS else "ok"
    detail = "vencido" if days < 0 else f"vence en {days} días"
    anomaly = _anomaly("cert_expiry", sev, f"El certificado de {host} {detail}",
                       "Cloudflare renueva solo los certificados del edge; si es uno propio o de origen, renovalo.",
                       host=host, days_left=days, issuer=issuer) if sev else None
    return {"host": host, "status": status, "detail": f"{detail} · {issuer}", "days_left": days, "issuer": issuer,
            "not_after": not_after.isoformat(), "anomaly": anomaly}


def _covered(name: str, known: set[str]) -> bool:
    name = name.lower().lstrip("*.")
    if name in known:
        return True
    parts = name.split(".")
    return any(f"*.{'.'.join(parts[i:])}" in known for i in range(1, len(parts)))


def new_certs(entries: list[dict], seen: set[int], dns_names: set[str], zone: str) -> tuple[list[dict], dict | None]:
    """crt.sh JSON rows → (new certificates, anomaly). `seen` empty = first run: everything is
    the baseline and nothing alerts. A certificate whose names aren't in our DNS records is the
    suspicious one (phishing lookalike on a subdomain, or a record someone forgot)."""
    known = {n.lower() for n in dns_names} | {zone.lower()}
    fresh: dict[int, dict] = {}
    for e in entries:
        cid = e.get("id")
        if cid is None or cid in seen or cid in fresh:
            continue
        names = sorted({n.strip().lower() for n in str(e.get("name_value") or "").split("\n") if n.strip()})
        unknown = [n for n in names if not _covered(n, known) and not n.startswith("*.")]
        fresh[cid] = {"id": cid, "issuer": e.get("issuer_name") or "", "names": names[:20], "unknown": unknown[:20],
                      "not_before": e.get("not_before") or "", "logged": e.get("entry_timestamp") or ""}
    out = sorted(fresh.values(), key=lambda c: c["logged"], reverse=True)
    if not seen:
        return out, None
    odd = [c for c in out if c["unknown"]]
    if not odd:
        return out, None
    names = sorted({n for c in odd for n in c["unknown"]})
    return out, _anomaly("cert_new", "medium", f"Certificado nuevo para {names[0]}" + (f" y {len(names) - 1} nombre(s) más" if len(names) > 1 else ""),
                         f"Se emitió un certificado para nombres de {zone} que no están en el DNS. Puede ser un subdominio olvidado "
                         "o alguien preparando un sitio falso.", certs=odd[:10])


# ── Our own sites: exposed files and headers ─────────────────────────────────

def probe_findings(host: str, results: list[dict]) -> tuple[list[dict], dict | None]:
    """results = [{path, status, body (first bytes, str)}] for PROBES → (exposed files, anomaly)."""
    sig = {p: (label, rx) for p, label, rx in PROBES}
    exposed = []
    for r in results:
        if r.get("status") != 200 or r["path"] not in sig:
            continue
        label, rx = sig[r["path"]]
        if rx.search(r.get("body") or ""):
            exposed.append({"path": r["path"], "label": label})
    if not exposed:
        return [], None
    return exposed, _anomaly("exposed_file", "high", f"{host} expone {exposed[0]['path']}" + (f" y {len(exposed) - 1} más" if len(exposed) > 1 else ""),
                             "Cualquiera puede descargar estos archivos. Bloquealos en el servidor y rotá las claves que contengan.",
                             host=host, files=exposed)


def _check(cid: str, label: str, status: str, detail: str, fix: str = "") -> dict:
    return {"id": cid, "label": label, "status": status, "detail": detail, "fix": fix}


def header_checks(headers: dict[str, str], cookies: list[str], http_redirect: str | None, api: bool = False) -> list[dict]:
    """headers: lower-case name → value of GET https://host/; cookies: raw Set-Cookie values;
    http_redirect: Location of GET http://host/ ('' = no redirect, None = couldn't check).
    API hosts skip the browser-only headers (CSP, framing)."""
    h = {k.lower(): v for k, v in headers.items()}
    out = []
    if http_redirect is None:
        out.append(_check("http_redirect", "HTTP redirige a HTTPS", "unknown", "no se pudo pedir por http://"))
    elif http_redirect.startswith("https://"):
        out.append(_check("http_redirect", "HTTP redirige a HTTPS", "ok", "sí"))
    else:
        out.append(_check("http_redirect", "HTTP redirige a HTTPS", "fail", "responde por http sin redirigir",
                          "Cloudflare → SSL/TLS → Edge Certificates → Always Use HTTPS"))
    m = re.search(r"max-age=(\d+)", h.get("strict-transport-security", ""))
    if not m:
        out.append(_check("hsts", "HSTS", "fail", "no está", "Cloudflare → SSL/TLS → Edge Certificates → HSTS (6 meses o más)"))
    else:
        age = int(m.group(1))
        out.append(_check("hsts", "HSTS", "ok" if age >= HSTS_MIN_AGE else "warn", f"max-age {age // 86400} días",
                          "" if age >= HSTS_MIN_AGE else "Subilo a 6 meses o más"))
    if not api:
        csp = h.get("content-security-policy", "")
        out.append(_check("csp", "Content-Security-Policy", "ok" if csp else "warn", "configurada" if csp else "no está",
                          "" if csp else "Limita de dónde se cargan scripts: frena robo de datos de tarjeta por scripts inyectados"))
        framing = h.get("x-frame-options") or ("frame-ancestors" in csp and "frame-ancestors")
        out.append(_check("framing", "Protección contra clickjacking", "ok" if framing else "warn",
                          str(framing) if framing else "no está", "" if framing else "X-Frame-Options: SAMEORIGIN o CSP frame-ancestors"))
    nosniff = h.get("x-content-type-options", "").lower() == "nosniff"
    out.append(_check("nosniff", "X-Content-Type-Options", "ok" if nosniff else "warn", "nosniff" if nosniff else "no está",
                      "" if nosniff else "Agregar X-Content-Type-Options: nosniff"))
    leak = [f"{k}: {h[k]}" for k in ("server", "x-powered-by", "x-aspnet-version") if k in h and re.search(r"\d", h[k])]
    out.append(_check("version_leak", "No revela versiones del servidor", "warn" if leak else "ok", "; ".join(leak) or "no revela",
                      "Ocultar la versión (server_tokens off, quitar X-Powered-By)" if leak else ""))
    insecure = []
    for c in cookies:
        name = c.split("=", 1)[0].strip()
        attrs = c.lower()
        missing = [a for a in ("secure", "httponly") if not re.search(rf";\s*{a}\b", attrs)]
        if missing:
            insecure.append(f"{name} (sin {', '.join(missing)})")
    if cookies:
        out.append(_check("cookies", "Cookies con Secure y HttpOnly", "warn" if insecure else "ok",
                          "; ".join(insecure[:5]) or f"{len(cookies)} cookie(s) bien", "Marcar las cookies de sesión Secure; HttpOnly" if insecure else ""))
    return out


# ── E-mail authentication ────────────────────────────────────────────────────

def _txt(r: dict) -> str:
    return re.sub(r'"\s*"', "", r["content"]).strip('"').strip()


def email_checks(zone: str, records: list[dict]) -> list[dict]:
    """SPF / DMARC / DKIM from the zone's own DNS records (compact_records output)."""
    zone = zone.lower()
    sends = any(r["type"] == "MX" and r["name"] == zone for r in records)
    spf = [_txt(r) for r in records if r["type"] == "TXT" and r["name"] == zone and _txt(r).lower().startswith("v=spf1")]
    dmarc = [_txt(r) for r in records if r["type"] == "TXT" and r["name"] == f"_dmarc.{zone}" and _txt(r).lower().startswith("v=dmarc1")]
    dkim = [r for r in records if "._domainkey." in r["name"] and r["type"] in ("TXT", "CNAME")]
    out = []
    if not spf:
        out.append(_check("spf", "SPF", "fail", "no hay registro SPF",
                          'Si el dominio no manda mails: TXT "v=spf1 -all". Si manda, listá los servidores autorizados'))
    elif len(spf) > 1:
        out.append(_check("spf", "SPF", "fail", f"{len(spf)} registros SPF (debe haber uno solo)", "Unificalos en uno"))
    else:
        tail = re.search(r"([~?+-]?)all\b", spf[0])
        q = tail.group(1) if tail else None
        status = "ok" if q in ("-", "~") else "fail" if q in ("+", "") else "warn"
        out.append(_check("spf", "SPF", status, spf[0][:120], "" if status == "ok" else "Terminalo en -all o ~all"))
    if not dmarc:
        out.append(_check("dmarc", "DMARC", "fail", "no hay registro DMARC",
                          f'TXT en _dmarc.{zone}: "v=DMARC1; p=quarantine; rua=mailto:…" (Cloudflare → Email → DMARC Management es gratis)'))
    else:
        p = re.search(r"\bp=(\w+)", dmarc[0])
        pol = p.group(1).lower() if p else "none"
        out.append(_check("dmarc", "DMARC", "ok" if pol in ("quarantine", "reject") else "warn", dmarc[0][:120],
                          "" if pol in ("quarantine", "reject") else "p=none solo observa: pasá a quarantine o reject"))
    if sends:
        out.append(_check("dkim", "DKIM", "ok" if dkim else "warn",
                          f"{len(dkim)} selector(es)" if dkim else "no encontré registros *._domainkey",
                          "" if dkim else "Activá la firma DKIM en tu proveedor de correo"))
    return out


# ── Posture regressions and integrator spikes ────────────────────────────────

def posture_regressions(prev: dict[str, str], checks: list[dict]) -> list[dict]:
    """prev = {check id: status} from the last run. A check that got worse (ok → warn/fail,
    warn → fail). Unknown (no permission) never counts."""
    rank = {"ok": 0, "warn": 1, "fail": 2}
    out = []
    for c in checks:
        before = prev.get(c["id"])
        if before in rank and c["status"] in rank and rank[c["status"]] > rank[before]:
            out.append({"id": c["id"], "label": c["label"], "before": before, "now": c["status"], "detail": c["detail"]})
    return out


def posture_anomaly(zone: str, regs: list[dict]) -> dict | None:
    if not regs:
        return None
    sev = "high" if any(r["now"] == "fail" for r in regs) else "medium"
    return _anomaly("posture", sev, f"Empeoró la configuración de {zone}: {regs[0]['label']}" + (f" y {len(regs) - 1} más" if len(regs) > 1 else ""),
                    "Algo que estaba bien en Cloudflare cambió. Si nadie lo tocó a propósito, revisá el registro de auditoría de la cuenta.",
                    zone=zone, checks=regs)


def integrator_spikes(days: dict[date, dict], today: date) -> dict | None:
    """days = {UTC day: compact_day() data} for one client × integrator (complete days only).
    Compares the last complete day with the median of the 14 before it: a sudden multiple of
    the usual volume, paths it never called, or an error burst can mean leaked credentials."""
    last = today - timedelta(days=1)
    if last not in days:
        return None
    prev = {d: v for d, v in days.items() if last - timedelta(days=14) <= d < last}
    if len(prev) < SPIKE_MIN_DAYS:
        return None
    cur = days[last]
    usual = median(v.get("requests", 0) for v in prev.values())
    out: dict = {"day": last.isoformat(), "requests": cur.get("requests", 0), "usual": round(usual), "reasons": []}
    if cur.get("requests", 0) >= SPIKE_MIN_REQUESTS and cur["requests"] >= SPIKE_FACTOR * max(usual, 1):
        out["reasons"].append(f"{cur['requests']:,} requests vs {round(usual):,} habituales".replace(",", "."))
    known = {(p["method"], p["path"]) for v in prev.values() for p in v.get("paths") or []}
    new_paths = [p for p in cur.get("paths") or [] if (p["method"], p["path"]) not in known and p["requests"] >= NEW_PATH_MIN_REQUESTS]
    if new_paths:
        out["new_paths"] = [{"method": p["method"], "path": p["path"], "requests": p["requests"]} for p in new_paths[:10]]
        out["reasons"].append(f"{len(new_paths)} endpoint(s) que nunca había llamado")
    total = cur.get("requests", 0)
    prev_total = sum(v.get("requests", 0) for v in prev.values())
    prev_4xx = sum(v.get("errors_4xx", 0) for v in prev.values()) / prev_total if prev_total else 0
    if total >= SPIKE_MIN_REQUESTS and cur.get("errors_4xx", 0) / total >= 0.5 and prev_4xx < 0.2:
        out["reasons"].append(f"{round(cur['errors_4xx'] / total * 100)}% de errores 4xx (antes {round(prev_4xx * 100)}%)")
    return out if out["reasons"] else None


def summarize_checks(checks: list[dict]) -> str:
    """Worst status of a list of checks (unknown ignored unless everything is unknown)."""
    st = [c["status"] for c in checks if c["status"] != "unknown"]
    if not st:
        return "unknown"
    return "fail" if "fail" in st else "warn" if "warn" in st else "ok"
