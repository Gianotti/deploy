"""Panic button ("Antipánico" in /security): redirect a client's whole store to a maintenance page
in case of a hack, and undo it. Pure: no DB, no network.

The cut is one Cloudflare Single Redirect (302) per zone, in the zone's `http_request_dynamic_redirect`
entrypoint, placed first so it wins over any other redirect. It covers every monitored host of the
client (store + API hosts, each with and without `www.`) except `/.well-known/` (certificate
renewals keep working). Our rules are recognised by their description (`rule_prefix()`), so undo
works even if the stored state is lost, and no other rule of the zone is ever touched.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

PHASE = "http_request_dynamic_redirect"
DESC_PREFIX = "[Deploy WM] Antipánico #"
STATUS_CODE = 302               # temporary: browsers and search engines don't keep it after undo
DEFAULT_MESSAGE = "Estamos haciendo tareas de mantenimiento. Volvé a intentar en unos minutos."
LOG_KEEP = 300
MAX_MESSAGE = 500


def slugify(name: str, client_id: int) -> str:
    """Same as the frontend's clientSlug(): accent-stripped kebab-case name, else the id."""
    s = unicodedata.normalize("NFD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or str(client_id)


def host_variants(hosts: list[str]) -> list[str]:
    out: list[str] = []
    for h in hosts:
        for v in (h, f"www.{h}"):
            if v not in out:
                out.append(v)
    return out


def expression(hosts: list[str]) -> str:
    names = " ".join(f'"{h}"' for h in host_variants(hosts))
    return f'(http.host in {{{names}}}) and not starts_with(http.request.uri.path, "/.well-known/")'


def rule_prefix(client_id: int) -> str:
    return f"{DESC_PREFIX}{client_id} "


def rule_body(client_id: int, name: str, hosts: list[str], target: str) -> dict:
    return {
        "description": f"{rule_prefix(client_id)}{name}"[:500],
        "expression": expression(hosts),
        "action": "redirect",
        "action_parameters": {"from_value": {"status_code": STATUS_CODE, "target_url": {"value": target},
                                             "preserve_query_string": False}},
        "enabled": True,
    }


def is_ours(rule: dict, client_id: int) -> bool:
    return (rule.get("description") or "").startswith(rule_prefix(client_id))


def rule_state(rule: dict | None, body: dict) -> str:
    """'active' (live and as expected), 'outdated' (live but hosts/target changed), 'disabled', 'missing'."""
    if not rule:
        return "missing"
    if not rule.get("enabled", True):
        return "disabled"
    target = (((rule.get("action_parameters") or {}).get("from_value") or {}).get("target_url") or {}).get("value")
    same = rule.get("expression") == body["expression"] and target == body["action_parameters"]["from_value"]["target_url"]["value"]
    return "active" if same else "outdated"


def target_url(base_url: str, slug: str) -> str:
    return f"{base_url.rstrip('/')}/mantenimiento/{slug}"


def check_target(base_url: str, hosts: list[str]) -> str | None:
    """Error text, or None when the maintenance page can host this client's redirect."""
    b = (base_url or "").strip()
    if not b:
        return "Configurá la URL pública de esta app (la placa de mantenimiento vive ahí)"
    m = re.match(r"^https://([^/:?#]+)", b)
    if not m:
        return "La URL pública tiene que empezar con https://"
    host = m.group(1).lower()
    if host in host_variants(hosts):
        return f"La placa está en {host}, que es uno de los hosts que se cortan: el redirect quedaría en un bucle"
    return None


def validate_confirm(typed: str, name: str) -> bool:
    norm = lambda s: " ".join((s or "").split()).casefold()  # noqa: E731
    return bool(norm(typed)) and norm(typed) == norm(name)


def clean_message(msg: str | None) -> str:
    msg = (msg or "").strip()
    return msg[:MAX_MESSAGE]


def _fmt(at: datetime) -> str:
    return at.strftime("%d/%m %H:%M UTC")


def chat_text(activated: bool, client: str, hosts: list[str], by: str, reason: str, at: datetime,
              errors: list[str], link: str = "") -> str:
    if activated:
        head = f"🚨 *Antipánico ACTIVADO* — {client}"
        body = [f"La tienda redirige a la placa de mantenimiento desde {_fmt(at)}.",
                f"Hosts cortados: {', '.join(hosts)}"]
    else:
        head = f"✅ *Antipánico desactivado* — {client}"
        body = [f"La tienda volvió a atender normalmente desde {_fmt(at)}.", f"Hosts: {', '.join(hosts)}"]
    body.append(f"Por: {by}")
    if reason:
        body.append(f"Motivo: {reason}")
    if errors:
        body.append("⚠️ Con errores: " + " · ".join(errors))
    if link:
        body.append(link)
    return "\n".join([head, *body])


def append_log(log: list[dict], entry: dict) -> list[dict]:
    return [entry, *log][:LOG_KEEP]
