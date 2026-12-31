"""Security redirects (/security → Redirects): old URLs that still get hit (e.g. `/payments/v1`) are
sent somewhere harmless by a Cloudflare Single Redirect, so the request never reaches the origin.
Pure: no DB, no network.

One rule per redirect, in the zone's `http_request_dynamic_redirect` entrypoint, appended after the
existing rules (the panic button always puts its own rule first, so it still wins). Our rules are
recognised by their description (`rule_prefix()`), so no other rule of the zone is ever touched.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from app.services import cloudflare_service as cf
from app.services.panic import PHASE, host_variants  # noqa: F401  (same entrypoint as the panic button)

DESC_PREFIX = "[Deploy WM] Redirect #"
STATUS_CODES = (301, 302, 307, 308)
MATCHES = ("prefix", "exact")
LOG_KEEP = 300
MAX_NOTE = 300
# "to nowhere": the client is sent to its own machine, nothing of ours answers it
NOWHERE = "http://127.0.0.1/"
_BAD_PATH = re.compile(r'[\s"\\?#%]')
ANY_HOST = "*"


def is_wild(v: str) -> bool:
    return "*" in (v or "")


def parse_source(url: str) -> tuple[str, str]:
    """'https://www.api.tienda.com/payments/v1/' → ('api.tienda.com', '/payments/v1'). `*` is a wildcard
    anywhere (any characters, like Cloudflare's `wildcard` operator): '*/payments/v1' or '/payments/v1'
    → ('*', '/payments/v1') = every host of every zone; '*.tienda.com/x', 'tienda.com/*/v1'. Raises ValueError."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Poné la URL vieja que se quiere redirigir")
    if raw.startswith("/"):
        raw = ANY_HOST + raw
    raw = re.sub(r"^[a-z]+://", "", raw, flags=re.I)
    host_part, _, rest = raw.partition("/")
    if "?" in rest or "#" in rest or "?" in host_part or "#" in host_part:
        raise ValueError("Sacá el ?… o #… de la URL: el redirect se arma sobre el path")
    host = normalize_host_pattern(host_part)
    path = normalize_path("/" + rest)
    return host, path


def normalize_host_pattern(h: str) -> str:
    h = re.sub(r"\*{2,}", "*", (h or "").strip().lower())
    if h == ANY_HOST:
        return h
    if is_wild(h):
        h = h.split(":")[0]
        if h.startswith("www."):
            h = h[4:]
        if not re.fullmatch(r"[a-z0-9.*-]+", h) or "." not in h:
            raise ValueError("El host con comodín tiene que ser del estilo *.tienda.com (o * para todos)")
        return h
    host = cf.normalize_host(h)
    if not host or "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("La URL tiene que tener un host, por ejemplo api.tienda.com/payments/v1 (o */payments/v1 para todos)")
    return host


def normalize_path(path: str) -> str:
    p = (path or "").strip()
    if not p.startswith("/"):
        p = "/" + p
    p = re.sub(r"/{2,}", "/", p)
    p = re.sub(r"\*{2,}", "*", p)
    if len(p) > 1:
        p = p.rstrip("/")
    if p == "/" or not p.strip("/*"):
        raise ValueError("No se puede redirigir el sitio entero (para eso está el antipánico): poné un path, por ejemplo /payments/v1")
    if _BAD_PATH.search(p):
        raise ValueError("El path no puede tener espacios, comillas, ?, # ni %")
    if p.lower().startswith("/.well-known"):
        raise ValueError("/.well-known no se redirige: lo usan los certificados")
    if _glob(p).fullmatch("/.well-known/acme-challenge/x") or _glob(p + "/*").fullmatch("/.well-known/acme-challenge/x"):
        raise ValueError("Ese comodín también agarraría /.well-known, que usan los certificados: hacelo más específico")
    if len(p) > 300:
        raise ValueError("El path es demasiado largo")
    return p


def _glob(pattern: str) -> re.Pattern:
    """Cloudflare `wildcard`: `*` = any characters (slashes too), case-insensitive."""
    return re.compile("".join(".*" if c == "*" else re.escape(c) for c in pattern), re.I)


def host_matches(host: str, r: dict) -> bool:
    h = cf.normalize_host(host or "") if host else ""
    if r["host"] == ANY_HOST:
        return True
    if is_wild(r["host"]):
        return bool(_glob(r["host"]).fullmatch(h) or _glob(r["host"]).fullmatch("www." + h))
    return h in host_variants([r["host"]])


def zone_hint(host: str) -> str | None:
    """The domain whose zone holds the rule, or None = every zone of the account."""
    if host == ANY_HOST:
        return None
    if not is_wild(host):
        return host
    tail = host.rsplit("*", 1)[1].lstrip(".-")
    return tail if "." in tail else None


def check_target(target: str, host: str, path: str, match: str) -> str | None:
    """Error text, or None when the destination is valid and doesn't loop back into the rule."""
    t = (target or "").strip()
    if not re.match(r"^https?://[^\s/?#]+", t) or any(c in t for c in ' "\\'):
        return "El destino tiene que ser una URL que empiece con https:// (o http://)"
    if len(t) > 1000:
        return "El destino es demasiado largo"
    parts = urlsplit(t)
    r = {"host": host, "path": path, "match": match}
    if host_matches(parts.netloc.split(":")[0], r) and path_matches(parts.path or "/", r):
        return "El destino cae dentro de la misma URL que se redirige: quedaría en un bucle"
    return None


def needs_wildcard(r: dict) -> bool:
    return is_wild(r["host"]) or is_wild(r["path"])


def expression(host: str, path: str, match: str, syntax: str = "wildcard") -> str:
    """`wildcard` is case-insensitive (it also catches /PAYMENTS/V1) and takes `*`; `starts_with` is the
    fallback for a zone that refuses the operator (only for URLs without `*`)."""
    if host == ANY_HOST:
        hosts = ""
    elif is_wild(host):
        hosts = f'(http.host wildcard "{host}") and '
    else:
        names = " ".join(f'"{h}"' for h in host_variants([host]))
        hosts = f"(http.host in {{{names}}}) and "
    if match == "exact":
        return f'{hosts}(http.request.uri.path wildcard "{path}")' if syntax == "wildcard" \
            else f'{hosts}(http.request.uri.path eq "{path}")'
    if syntax == "wildcard":
        return f'{hosts}(http.request.uri.path wildcard "{path}" or http.request.uri.path wildcard "{path}/*")'
    return f'{hosts}(http.request.uri.path eq "{path}" or starts_with(http.request.uri.path, "{path}/"))'


def rule_prefix(rid: int) -> str:
    return f"{DESC_PREFIX}{rid} "


def rule_body(r: dict, syntax: str = "wildcard") -> dict:
    return {
        "description": f"{rule_prefix(r['id'])}{r['host']}{r['path']}"[:500],
        "expression": expression(r["host"], r["path"], r["match"], syntax),
        "action": "redirect",
        "action_parameters": {"from_value": {"status_code": int(r["status_code"]), "target_url": {"value": r["target"]},
                                             "preserve_query_string": bool(r.get("preserve_query"))}},
        "enabled": True,
    }


def is_ours(rule: dict, rid: int | None = None) -> bool:
    d = rule.get("description") or ""
    return d.startswith(rule_prefix(rid)) if rid is not None else d.startswith(DESC_PREFIX)


def rule_id_of(rule: dict) -> int | None:
    m = re.match(re.escape(DESC_PREFIX) + r"(\d+) ", rule.get("description") or "")
    return int(m.group(1)) if m else None


def rule_state(rule: dict | None, r: dict) -> str:
    """'active' (live and as configured), 'outdated' (live but changed), 'disabled', 'missing'."""
    if not rule:
        return "missing"
    if not rule.get("enabled", True):
        return "disabled"
    fv = (rule.get("action_parameters") or {}).get("from_value") or {}
    same = (rule.get("expression") in (expression(r["host"], r["path"], r["match"], s) for s in ("wildcard", "starts_with"))
            and (fv.get("target_url") or {}).get("value") == r["target"]
            and int(fv.get("status_code") or 0) == int(r["status_code"]))
    return "active" if same else "outdated"


def clean(payload: dict, default_target: str = "") -> dict:
    """Validated redirect fields from the form. Raises ValueError with a message for the UI."""
    host, path = parse_source(payload.get("source") or "")
    match = payload.get("match") or "prefix"
    if match not in MATCHES:
        raise ValueError("Tipo de coincidencia inválido")
    status = int(payload.get("status_code") or 301)
    if status not in STATUS_CODES:
        raise ValueError("El código tiene que ser 301, 302, 307 o 308")
    target = (payload.get("target") or default_target or "").strip()
    err = check_target(target, host, path, match)
    if err:
        raise ValueError(err)
    return {"host": host, "path": path, "match": match, "target": target, "status_code": status,
            "preserve_query": bool(payload.get("preserve_query")), "enabled": payload.get("enabled", True) is not False,
            "note": (payload.get("note") or "").strip()[:MAX_NOTE]}


def duplicate(items: list[dict], host: str, path: str, skip_id: int | None = None) -> dict | None:
    return next((i for i in items if i["id"] != skip_id and i["host"] == host and i["path"].lower() == path.lower()), None)


def next_id(items: list[dict]) -> int:
    return max((int(i["id"]) for i in items), default=0) + 1


def source_url(r: dict) -> str:
    return f"{r['host']}{r['path']}{'/*' if r['match'] == 'prefix' else ''}"


# ── Traffic of each redirect (stored per UTC hour by the `redirect_sync` job) ────────────────────

KEEP_IPS = 200          # per hour
KEEP_UAS = 3            # per IP and hour
SPIKE_MIN = 100         # requests in an hour before a spike can be flagged
SPIKE_FACTOR = 5        # × the usual hour (median of the previous 7 days)
ORIGIN_MIN = 20         # requests that reached the server in one hour while the rule is on
ALERT_AGAIN_H = 6


def hour_key(r: dict) -> str:
    return f"redirect|{r['id']}"


def path_matches(path: str, r: dict) -> bool:
    """Same as the rule: case-insensitive, `*` = any characters, the path itself or (prefix) anything under it."""
    p = (path or "").rstrip("/") or "/"
    return bool(_glob(r["path"]).fullmatch(p) or (r["match"] == "prefix" and _glob(r["path"] + "/*").fullmatch(p)))


def path_variants(path: str) -> list[str]:
    """Cloudflare's GraphQL path filter is case-sensitive: ask for the usual spellings."""
    out = []
    for v in (path, path.lower(), path.upper()):
        if v not in out:
            out.append(v)
    return out


def hits_filter(r: dict, start_iso: str, end_iso: str) -> dict:
    """Wider than the rule (LIKE `_` is any char, case spellings): collect_hits() keeps the exact match."""
    ors = []
    for v in path_variants(r["path"]):
        if is_wild(v):
            ors.append({"clientRequestPath_like": v.replace("*", "%")})
        else:
            ors.append({"clientRequestPath": v})
        if r["match"] == "prefix":
            ors.append({"clientRequestPath_like": f"{v.replace('*', '%')}/%"})
    f = {"datetime_geq": start_iso, "datetime_lt": end_iso, "OR": ors}
    if r["host"] == ANY_HOST:
        pass
    elif is_wild(r["host"]):
        f["clientRequestHTTPHost_like"] = r["host"].replace("*", "%")
    else:
        f["clientRequestHTTPHost_in"] = host_variants([r["host"]])
    return f


def outcome(edge: int, origin: int) -> str:
    """'redirected' (answered by a redirect at the edge), 'origin' (reached our server) or 'stopped'
    (answered at the edge otherwise: WAF block, challenge…)."""
    if origin:
        return "origin"
    return "redirected" if 300 <= edge < 400 else "stopped"


def collect_hits(z: dict, r: dict) -> dict[str, dict]:
    """GraphQL aliases `ips` (hour × IP × country × path × edge/origin status) and `uas`
    (hour × IP × User-Agent) → {hour_iso: hour data}."""
    hours: dict[str, dict] = {}
    for g in z.get("ips") or []:
        d = g.get("dimensions") or {}
        path = d.get("clientRequestPath") or ""
        host = d.get("clientRequestHTTPHost") or ""
        if not path_matches(path, r) or (host and not host_matches(host, r)):
            continue
        n = int(g.get("count") or 0)
        h = hours.setdefault(d.get("datetimeHour") or "", {"requests": 0, "redirected": 0, "origin": 0, "stopped": 0,
                                                            "statuses": {}, "paths": {}, "countries": {}, "hosts": {}, "ips": {}})
        o = outcome(int(d.get("edgeResponseStatus") or 0), int(d.get("originResponseStatus") or 0))
        h["requests"] += n
        h[o] += n
        st = str(d.get("edgeResponseStatus") or 0)
        h["statuses"][st] = h["statuses"].get(st, 0) + n
        h["paths"][path] = h["paths"].get(path, 0) + n
        if host:
            h["hosts"][host] = h["hosts"].get(host, 0) + n
        c = d.get("clientCountryName") or ""
        h["countries"][c] = h["countries"].get(c, 0) + n
        ip = d.get("clientIP") or ""
        e = h["ips"].setdefault(ip, {"requests": 0, "redirected": 0, "origin": 0, "stopped": 0, "country": c, "uas": {},
                                     "statuses": {}, "hosts": {}})
        e["requests"] += n
        if host:
            e["hosts"][host] = e["hosts"].get(host, 0) + n
        e[o] += n
        e["statuses"][st] = e["statuses"].get(st, 0) + n
    for g in z.get("uas") or []:
        d = g.get("dimensions") or {}
        e = (hours.get(d.get("datetimeHour") or "") or {}).get("ips", {}).get(d.get("clientIP") or "")
        if e is not None:
            ua = d.get("userAgent") or ""
            e["uas"][ua] = e["uas"].get(ua, 0) + int(g.get("count") or 0)
    return {k: compact_hour(v) for k, v in hours.items() if k}


def _top(d: dict, n: int) -> dict:
    return dict(sorted(d.items(), key=lambda kv: -kv[1])[:n])


def merge_hours(parts: list[dict[str, dict]]) -> dict[str, dict]:
    """Hours of the same redirect read from several zones (a `*` host) → one set of hours."""
    out: dict[str, dict] = {}
    for hours in parts:
        for k, d in hours.items():
            if k not in out:
                out[k] = d
                continue
            m = out[k]
            for f in ("requests", "redirected", "origin", "stopped", "ips_total"):
                m[f] = m.get(f, 0) + d.get(f, 0)
            for f in ("statuses", "paths", "countries", "hosts"):
                for kk, v in (d.get(f) or {}).items():
                    m.setdefault(f, {})[kk] = m.get(f, {}).get(kk, 0) + v
            m["ips"] = {**m.get("ips", {}), **(d.get("ips") or {})}      # an IP hits one zone's hosts per row
    return out


def compact_hour(h: dict) -> dict:
    ips = dict(sorted(h["ips"].items(), key=lambda kv: -kv[1]["requests"])[:KEEP_IPS])
    for e in ips.values():
        e["uas"] = _top(e["uas"], KEEP_UAS)
        e["hosts"] = _top(e.get("hosts") or {}, KEEP_UAS)
    return {**h, "paths": _top(h["paths"], 50), "countries": _top(h["countries"], 50), "hosts": _top(h.get("hosts") or {}, 50), "ips": ips,
            "ips_total": len(h["ips"])}


def summarize(rows: list[tuple[str, dict]], days: int) -> dict:
    """Stored hours ([(hour_iso, data)]) → totals, a per-hour (1 day) or per-day series, and the IPs."""
    tot = {"requests": 0, "redirected": 0, "origin": 0, "stopped": 0}
    series: dict[str, dict] = {}
    countries: dict[str, int] = {}
    paths: dict[str, int] = {}
    statuses: dict[str, int] = {}
    hosts: dict[str, int] = {}
    ips: dict[str, dict] = {}
    for hour, d in sorted(rows):
        b = series.setdefault(hour if days <= 1 else hour[:10], {"requests": 0, "redirected": 0, "origin": 0, "stopped": 0})
        for k in tot:
            tot[k] += d.get(k, 0)
            b[k] += d.get(k, 0)
        for src, dst in ((d.get("countries"), countries), (d.get("paths"), paths), (d.get("statuses"), statuses),
                         (d.get("hosts"), hosts)):
            for k, v in (src or {}).items():
                dst[k] = dst.get(k, 0) + v
        for ip, e in (d.get("ips") or {}).items():
            a = ips.setdefault(ip, {"ip": ip, "country": e.get("country") or "", "requests": 0, "redirected": 0, "origin": 0,
                                    "stopped": 0, "hours": 0, "first_seen": hour, "last_seen": hour, "uas": {}, "hosts": {}})
            for k in ("requests", "redirected", "origin", "stopped"):
                a[k] += e.get(k, 0)
            a["hours"] += 1
            a["last_seen"] = hour
            for u, v in (e.get("uas") or {}).items():
                a["uas"][u] = a["uas"].get(u, 0) + v
            for u, v in (e.get("hosts") or {}).items():
                a["hosts"][u] = a["hosts"].get(u, 0) + v
    out_ips = []
    for a in sorted(ips.values(), key=lambda x: (-x["requests"], x["ip"])):
        ua = max(a["uas"], key=a["uas"].get) if a["uas"] else ""
        out_ips.append({**{k: v for k, v in a.items() if k not in ("uas", "hosts")}, "ua": ua, "uas": len(a["uas"]),
                        "hosts": sorted(a["hosts"], key=lambda h: -a["hosts"][h])})
    return {"totals": {**tot, "ips": len(ips)}, "series": [{"t": k, **v} for k, v in series.items()],
            "countries": _top(countries, 20), "paths": _top(paths, 20), "hosts": _top(hosts, 20), "statuses": _top(statuses, 10), "ips": out_ips}


def _median(xs: list[int]) -> float:
    s = sorted(xs)
    if not s:
        return 0.0
    m = len(s) // 2
    return float(s[m]) if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def alerts(r: dict, rows: dict[str, dict], now: datetime) -> list[dict]:
    """Things worth a Chat message for one redirect, from its stored hours ({hour_iso: data}):
    `spike`: the last hour (current or previous) has ≥SPIKE_MIN requests and ≥SPIKE_FACTOR × the usual
    hour of the 7 days before; `origin`: with the rule on, ≥ORIGIN_MIN requests of an hour fully after
    it was applied still reached the server (the rule isn't catching them)."""
    out: list[dict] = []
    cur = now.replace(minute=0, second=0, microsecond=0)
    recent = [(h, d) for h, d in rows.items() if _dt(h) >= cur - timedelta(hours=1)]
    if recent:
        h, d = max(recent, key=lambda x: x[1].get("requests", 0))
        base_start = cur - timedelta(hours=1) - timedelta(days=7)
        prev = {k: v.get("requests", 0) for k, v in rows.items() if base_start <= _dt(k) < cur - timedelta(hours=1)}
        hours_back = [prev.get(cf._iso(base_start + timedelta(hours=i)), 0) for i in range(7 * 24)]
        usual = _median(hours_back)
        req = d.get("requests", 0)
        if req >= SPIKE_MIN and req >= SPIKE_FACTOR * max(usual, 1):
            out.append({"kind": "spike", "hour": h, "requests": req, "usual": usual, "ips": d.get("ips_total", len(d.get("ips") or {})),
                        "top": _top({ip: e["requests"] for ip, e in (d.get("ips") or {}).items()}, 5),
                        "countries": {ip: e.get("country") or "" for ip, e in (d.get("ips") or {}).items()}})
    applied = r.get("applied_at")
    if r.get("enabled") and applied:
        after = [(h, d) for h, d in rows.items() if _dt(h) >= _dt(applied) and _dt(h) >= cur - timedelta(hours=1)]
        for h, d in sorted(after, key=lambda x: -x[1].get("origin", 0))[:1]:
            if d.get("origin", 0) >= ORIGIN_MIN:
                out.append({"kind": "origin", "hour": h, "requests": d.get("origin", 0)})
    return out


def to_alert(r: dict, found: list[dict], alerted: dict, now: datetime) -> list[dict]:
    """Drops alerts already sent for this redirect and kind in the last ALERT_AGAIN_H hours."""
    out = []
    for a in found:
        last = alerted.get(f"{r['id']}|{a['kind']}")
        if last and now - _dt(last) < timedelta(hours=ALERT_AGAIN_H):
            continue
        out.append(a)
    return out


def prune_alerted(alerted: dict, now: datetime) -> dict:
    return {k: v for k, v in alerted.items() if now - _dt(v) < timedelta(days=2)}


def alert_text(r: dict, a: dict, base_url: str = "") -> str:
    src = source_url(r)
    if a["kind"] == "spike":
        top = ", ".join(f"{ip} ({a['countries'].get(ip) or '?'}) {n}" for ip, n in a["top"].items())
        lines = [f"📈 *Redirect de seguridad — le están pegando fuerte* — {src}",
                 f"{a['requests']} requests en la hora de las {a['hour'][11:16]} UTC (lo normal: ~{round(a['usual'])}), {a['ips']} IPs.",
                 f"Las que más: {top}" if top else ""]
    else:
        lines = [f"⚠️ *Redirect de seguridad — el tráfico llega al servidor* — {src}",
                 f"{a['requests']} requests de la hora de las {a['hour'][11:16]} UTC pasaron sin redirigir aunque la regla está activa.",
                 "Revisá la regla en Cloudflare (que esté activa y el host proxied)."]
    if base_url:
        lines.append(f"{base_url.rstrip('/')}/security")
    return "\n".join(x for x in lines if x)


def ip_aggs(redirects: list[dict], hours_by_redirect: dict[int, dict[str, dict]]) -> dict[tuple, dict]:
    """Per (hour, IP, host) aggregates in the shape security_ips.assess() takes, for IPs that hit the
    redirected URLs (merged across redirects). An IP goes to the host it hit most (the redirect's own
    host when the data has no host)."""
    out: dict[tuple, dict] = {}
    for r in redirects:
        for hour, d in (hours_by_redirect.get(r["id"]) or {}).items():
            for ip, e in (d.get("ips") or {}).items():
                hs = e.get("hosts") or {}
                host = max(hs, key=hs.get) if hs else r["host"]
                if host == ANY_HOST or is_wild(host):
                    continue
                host = cf.normalize_host(host)
                a = out.setdefault((hour, ip, host), {"hour": hour, "ip": ip, "host": host, "requests": 0,
                                                      "country": e.get("country") or "", "status": {}, "paths": {},
                                                      "uas": {}, "peak_rpm": 0, "scan": {}, "mitigated": 0})
                a["requests"] += e.get("requests", 0)
                for k, v in (e.get("statuses") or {}).items():
                    a["status"][k] = a["status"].get(k, 0) + v
                a["paths"][r["path"]] = a["paths"].get(r["path"], 0) + e.get("requests", 0)
                for u, v in (e.get("uas") or {}).items():
                    a["uas"][u] = a["uas"].get(u, 0) + v
    return out


def chat_text(action: str, r: dict, by: str, at: datetime, error: str = "") -> str:
    head = {"create": "↪️ *Redirect de seguridad creado*", "update": "↪️ *Redirect de seguridad modificado*",
            "enable": "↪️ *Redirect de seguridad activado*", "disable": "⏸️ *Redirect de seguridad pausado*",
            "delete": "🗑️ *Redirect de seguridad borrado*"}.get(action, "↪️ *Redirect de seguridad*")
    lines = [head, f"{source_url(r)} → {r['target']} ({r['status_code']})", f"Por: {by} · {at.strftime('%d/%m %H:%M UTC')}"]
    if r.get("note"):
        lines.append(f"Nota: {r['note']}")
    if error:
        lines.append(f"⚠️ {error}")
    return "\n".join(lines)


def append_log(log: list[dict], entry: dict) -> list[dict]:
    return [entry, *log][:LOG_KEEP]
