"""Security redirects (/security → Redirects): old URLs that still get hit (e.g. `/payments/v1`) are
sent somewhere harmless by a Cloudflare Single Redirect, so the request never reaches the origin.
Pure: no DB, no network.

One rule per redirect, in the zone's `http_request_dynamic_redirect` entrypoint, appended after the
existing rules (the panic button always puts its own rule first, so it still wins). Our rules are
recognised by their description (`rule_prefix()`), so no other rule of the zone is ever touched.
"""
from __future__ import annotations

import re
from datetime import datetime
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
_BAD_PATH = re.compile(r'[\s"\\*?#%]')


def parse_source(url: str) -> tuple[str, str]:
    """'https://www.api.tienda.com/payments/v1/' → ('api.tienda.com', '/payments/v1'). Raises ValueError."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Poné la URL vieja que se quiere redirigir")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = cf.normalize_host(parts.netloc)
    if not host or "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("La URL tiene que tener un host, por ejemplo api.tienda.com/payments/v1")
    if parts.query or parts.fragment:
        raise ValueError("Sacá el ?… o #… de la URL: el redirect se arma sobre el path")
    path = normalize_path(parts.path)
    return host, path


def normalize_path(path: str) -> str:
    p = (path or "").strip()
    if not p.startswith("/"):
        p = "/" + p
    p = re.sub(r"/{2,}", "/", p)
    if len(p) > 1:
        p = p.rstrip("/")
    if p == "/":
        raise ValueError("No se puede redirigir el sitio entero (para eso está el antipánico): poné un path, por ejemplo /payments/v1")
    if _BAD_PATH.search(p):
        raise ValueError("El path no puede tener espacios, comillas, *, ?, # ni %")
    if p.lower().startswith("/.well-known"):
        raise ValueError("/.well-known no se redirige: lo usan los certificados")
    if len(p) > 300:
        raise ValueError("El path es demasiado largo")
    return p


def check_target(target: str, host: str, path: str, match: str) -> str | None:
    """Error text, or None when the destination is valid and doesn't loop back into the rule."""
    t = (target or "").strip()
    if not re.match(r"^https?://[^\s/?#]+", t) or any(c in t for c in ' "\\'):
        return "El destino tiene que ser una URL que empiece con https:// (o http://)"
    if len(t) > 1000:
        return "El destino es demasiado largo"
    parts = urlsplit(t)
    th = cf.normalize_host(parts.netloc)
    if th in host_variants([host]):
        tp = (parts.path or "/").rstrip("/") or "/"
        if tp.lower() == path.lower() or (match == "prefix" and tp.lower().startswith(path.lower() + "/")):
            return "El destino cae dentro de la misma URL que se redirige: quedaría en un bucle"
    return None


def expression(host: str, path: str, match: str, syntax: str = "wildcard") -> str:
    """`wildcard` is case-insensitive (it also catches /PAYMENTS/V1); `starts_with` is the fallback for a
    zone that refuses the operator."""
    names = " ".join(f'"{h}"' for h in host_variants([host]))
    hosts = f"(http.host in {{{names}}})"
    if match == "exact":
        return f'{hosts} and (http.request.uri.path wildcard "{path}")' if syntax == "wildcard" \
            else f'{hosts} and (http.request.uri.path eq "{path}")'
    if syntax == "wildcard":
        return f'{hosts} and (http.request.uri.path wildcard "{path}" or http.request.uri.path wildcard "{path}/*")'
    return f'{hosts} and (http.request.uri.path eq "{path}" or starts_with(http.request.uri.path, "{path}/"))'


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


def summarize_hits(groups: list[dict]) -> dict:
    """Cloudflare groups (count × edgeResponseStatus × clientIP) → totals for the panel."""
    total, redirected, ips, statuses = 0, 0, set(), {}
    for g in groups:
        d = g.get("dimensions") or {}
        n = int(g.get("count") or 0)
        st = int(d.get("edgeResponseStatus") or 0)
        total += n
        if st in STATUS_CODES:
            redirected += n
        statuses[str(st)] = statuses.get(str(st), 0) + n
        if d.get("clientIP"):
            ips.add(d["clientIP"])
    return {"requests": total, "redirected": redirected, "ips": len(ips),
            "statuses": dict(sorted(statuses.items(), key=lambda kv: -kv[1]))}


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
