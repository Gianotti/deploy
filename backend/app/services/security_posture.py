"""Security posture per Cloudflare zone (/security → Postura).

`fetch_zone()` reads the zone's settings, Bot Fight Mode and the rate-limiting / custom-rules
entrypoints through the REST API (needs token permissions Zone Settings:Read, Zone WAF:Read and
Bot Management:Read; whatever the token can't read comes back as `None` and its checks show as
"sin permiso"). `evaluate()` is pure and turns that into checks + suggested rules.
"""
from __future__ import annotations

import time

from app.services import cloudflare_service as cf

TTL = 600
_cache: dict[str, tuple[float, dict]] = {}


def _get(token: str, path: str) -> tuple[object | None, str | None]:
    """(result, error). 404 on a ruleset entrypoint means "no rules yet" → ([], None)."""
    try:
        d = cf._request(token, "GET", path)
    except Exception as e:
        return None, str(e)[:200]
    if d.get("success"):
        return d.get("result"), None
    errs = d.get("errors") or []
    codes = {e.get("code") for e in errs}
    msg = "; ".join(str(e.get("message")) for e in errs)[:200]
    if "entrypoint" in path and (10003 in codes or "not found" in msg.lower() or "could not find" in msg.lower()):
        return [], None
    return None, msg or "error"


def fetch_zone(token: str, zone: dict) -> dict:
    zid = zone["id"]
    settings, s_err = _get(token, f"/zones/{zid}/settings")
    bot, b_err = _get(token, f"/zones/{zid}/bot_management")
    rl, rl_err = _get(token, f"/zones/{zid}/rulesets/phases/http_ratelimit/entrypoint")
    custom, c_err = _get(token, f"/zones/{zid}/rulesets/phases/http_request_firewall_custom/entrypoint")
    rules = lambda r: (r.get("rules") or []) if isinstance(r, dict) else ([] if r == [] else None)  # noqa: E731
    return {
        "ruleset_ids": {"ratelimit": rl.get("id") if isinstance(rl, dict) else None,
                        "custom": custom.get("id") if isinstance(custom, dict) else None},
        "settings": {s["id"]: s.get("value") for s in settings} if isinstance(settings, list) else None,
        "bot": bot if isinstance(bot, dict) else None,
        "ratelimit_rules": rules(rl),
        "custom_rules": rules(custom),
        "errors": {k: v for k, v in {"settings": s_err, "bot": b_err, "ratelimit": rl_err, "custom": c_err}.items() if v},
    }


def _zones_for(account_id: str, token: str, endpoints: list[dict]) -> dict[str, dict]:
    """{zone id: {zone, hosts: {host: [prefixes]}, geo_hosts: same but without kind "api"}}."""
    zones = cf.list_zones(account_id, token)
    by_zone: dict[str, dict] = {}
    for w in endpoints:
        z = cf.resolve_zone(w["host"], zones)
        if not z:
            continue
        e = by_zone.setdefault(z["id"], {"zone": z, "hosts": {}, "geo_hosts": {}})
        e["hosts"].setdefault(w["host"], []).append(w["path_prefix"])
        if (w.get("kind") or "public") != "api":
            e["geo_hosts"].setdefault(w["host"], []).append(w["path_prefix"])
    return by_zone


def _raw(token: str, zone: dict, refresh: bool) -> dict:
    cached = _cache.get(zone["id"])
    if cached and not refresh and time.time() - cached[0] < TTL:
        return cached[1]
    raw = fetch_zone(token, zone)
    _cache[zone["id"]] = (time.time(), raw)
    return raw


def get_posture(account_id: str, token: str, endpoints: list[dict], countries: list[str],
                allow_ips: list[str] | None = None, refresh: bool = False) -> list[dict]:
    """One entry per zone that contains a watched endpoint ({host, path_prefix, kind})."""
    out = []
    for zid, e in _zones_for(account_id, token, endpoints).items():
        raw = _raw(token, e["zone"], refresh)
        out.append({"zone": e["zone"]["name"], "zone_id": zid, "plan": e["zone"].get("plan"),
                    **evaluate(raw, e["hosts"], countries, e["geo_hosts"], allow_ips)})
    return out


def apply_rule(account_id: str, token: str, endpoints: list[dict], countries: list[str], allow_ips: list[str],
               zone_id: str, kind: str, threshold: int = 30) -> dict:
    """Creates or updates OUR rule ("[Deploy WM] …" description) in the zone's custom-rules or
    rate-limiting entrypoint; other rules are never touched. Needs Zone WAF: Edit on the token."""
    e = _zones_for(account_id, token, endpoints).get(zone_id)
    if not e:
        raise ValueError("Esa zona no tiene URLs vigiladas")
    rule = next((r for r in suggested_rules(e["hosts"], countries, e["geo_hosts"], allow_ips, threshold) if r["kind"] == kind), None)
    if not rule:
        raise ValueError("No hay regla para aplicar en esta zona")
    phase = PHASES[kind]
    body = rule["rule"]
    cur = cf._request(token, "GET", f"/zones/{zone_id}/rulesets/phases/{phase}/entrypoint")
    if not cur.get("success"):
        d = cf._request(token, "PUT", f"/zones/{zone_id}/rulesets/phases/{phase}/entrypoint", {"rules": [body]})
    else:
        rs = cur["result"]
        mine = next((r for r in rs.get("rules") or [] if (r.get("description") or "") == body["description"]), None)
        if mine:
            d = cf._request(token, "PATCH", f"/zones/{zone_id}/rulesets/{rs['id']}/rules/{mine['id']}", body)
        else:
            d = cf._request(token, "POST", f"/zones/{zone_id}/rulesets/{rs['id']}/rules", body)
    if not d.get("success"):
        msg = "; ".join(str(x.get("message")) for x in d.get("errors") or []) or "error"
        if any(x.get("code") in (10000, 9109) for x in d.get("errors") or []) or "auth" in msg.lower():
            msg += " — el token necesita el permiso Zone → Zone WAF → Edit"
        raise RuntimeError(msg[:400])
    _cache.pop(zone_id, None)
    return {"ok": True, "kind": kind, "zone": e["zone"]["name"], "expression": body["expression"]}


# ── Pure evaluation ───────────────────────────────────────────────────────────

def _check(cid: str, label: str, status: str, detail: str, fix: str = "") -> dict:
    return {"id": cid, "label": label, "status": status, "detail": detail, "fix": fix}


def path_condition(prefixes: list[str]) -> str:
    conds = [f'starts_with(http.request.uri.path, "{p}")' for p in sorted(set(prefixes))]
    return conds[0] if len(conds) == 1 else "(" + " or ".join(conds) + ")"


PHASES = {"geo": "http_request_firewall_custom", "ratelimit": "http_ratelimit"}
RULE_DESC = {"geo": "[Deploy WM] Desafío fuera de países operados", "ratelimit": "[Deploy WM] Límite por IP en endpoints vigilados"}


def suggested_rules(hosts: dict[str, list[str]], countries: list[str], geo_hosts: dict[str, list[str]] | None = None,
                    allow_ips: list[str] | None = None, threshold: int = 30) -> list[dict]:
    """Copyable expressions + the exact ruleset rule `apply_rule()` would write.
    Geo: Managed Challenge outside `countries` (Tor is a "country", T1, so it's covered) on the
    browser-facing endpoints only (`geo_hosts`: kind "api" excluded, a challenge breaks scripts),
    skipping known good bots and the integrators' registered IPs. Rate limit: the Free plan only
    allows the URI path in the expression, so it is path-only (all hosts of the zone)."""
    out = []
    geo_hosts = hosts if geo_hosts is None else geo_hosts
    gp = sorted({p for ps in geo_hosts.values() for p in ps})
    if gp:
        hostset = " ".join(f'"{h}"' for h in sorted(geo_hosts))
        ctry = " ".join(f'"{c}"' for c in sorted(countries))
        expr = f"(http.host in {{{hostset}}} and {path_condition(gp)} and not ip.src.country in {{{ctry}}} and not cf.client.bot"
        ips = sorted(set(allow_ips or []))
        if ips:
            expr += f" and not ip.src in {{{' '.join(ips)}}}"
        expr += ")"
        out.append({"kind": "geo", "title": "Desafío a países donde no operamos (y Tor)",
                    "where": "Security → WAF → Custom rules → Acción: Managed Challenge",
                    "expression": expr,
                    "note": ("Excluye endpoints de tipo API (un desafío rompe a los scripts), bots verificados"
                             + (f" y {len(ips)} IP(s) de integradores." if ips else ".")),
                    "rule": {"description": RULE_DESC["geo"], "expression": expr, "action": "managed_challenge", "enabled": True}})
    ap = sorted({p for ps in hosts.values() for p in ps})
    if ap:
        expr = path_condition(ap)
        expr = expr if expr.startswith("(") else f"({expr})"
        out.append({"kind": "ratelimit", "title": f"Límite de {threshold} requests cada 10 s por IP",
                    "where": "Security → WAF → Rate limiting rules (plan Free: 1 regla, período 10 s) → Acción: Block",
                    "expression": expr,
                    "note": "Por IP; si un integrador legítimo llega al límite, subí el umbral. En Free la condición solo puede usar el path.",
                    "rule": {"description": RULE_DESC["ratelimit"], "expression": expr, "action": "block", "enabled": True,
                             "ratelimit": {"characteristics": ["cf.colo.id", "ip.src"], "period": 10,
                                           "requests_per_period": threshold, "mitigation_timeout": 10}}})
    return out


def _rule_state(rules: list[dict] | None, suggested: dict) -> str | None:
    """'applied' | 'outdated' | None: whether OUR rule exists and matches the suggestion."""
    mine = next((r for r in rules or [] if (r.get("description") or "") == suggested["rule"]["description"]), None)
    if not mine:
        return None
    if "ratelimit" in suggested["rule"]:
        suggested["current_threshold"] = (mine.get("ratelimit") or {}).get("requests_per_period")
    same = mine.get("expression") == suggested["expression"] and mine.get("enabled") is not False
    return "applied" if same else "outdated"


def _covers(rules: list[dict], prefixes: list[str], needle: str | None = None) -> bool:
    for r in rules:
        if r.get("enabled") is False:
            continue
        expr = r.get("expression") or ""
        if needle and needle not in expr:
            continue
        if all(p.rstrip("/") in expr for p in prefixes):
            return True
    return False


def evaluate(raw: dict, hosts: dict[str, list[str]], countries: list[str], geo_hosts: dict[str, list[str]] | None = None,
             allow_ips: list[str] | None = None) -> dict:
    s = raw.get("settings")
    checks: list[dict] = []
    if s is None:
        checks.append(_check("settings", "Configuración de la zona", "unknown",
                             "El token no puede leer la configuración de la zona.",
                             "Agregá el permiso Zone → Zone Settings → Read al token."))
    else:
        ssl = s.get("ssl")
        checks.append(_check("ssl", "SSL/TLS en modo Full (strict)",
                             "ok" if ssl == "strict" else "warn" if ssl == "full" else "fail",
                             f"Modo actual: {ssl or '?'}.",
                             "SSL/TLS → Overview → Full (strict). En 'flexible' el tramo Cloudflare→origen va sin cifrar."))
        tls = str(s.get("min_tls_version") or "1.0")
        checks.append(_check("min_tls", "TLS mínimo 1.2", "ok" if tls >= "1.2" else "fail",
                             f"Mínimo actual: TLS {tls}.", "SSL/TLS → Edge Certificates → Minimum TLS Version: 1.2."))
        checks.append(_check("https", "Siempre HTTPS", "ok" if s.get("always_use_https") == "on" else "fail",
                             "Redirección automática de http a https." if s.get("always_use_https") == "on" else "Se acepta tráfico http sin cifrar.",
                             "SSL/TLS → Edge Certificates → Always Use HTTPS: On."))
        hsts = (s.get("security_header") or {}).get("strict_transport_security") or {}
        checks.append(_check("hsts", "HSTS", "ok" if hsts.get("enabled") else "warn",
                             "Activo." if hsts.get("enabled") else "El navegador no tiene obligado usar https.",
                             "SSL/TLS → Edge Certificates → HTTP Strict Transport Security (HSTS)."))
        level = s.get("security_level")
        checks.append(_check("security_level", "Nivel de seguridad", "fail" if level in ("off", "essentially_off") else "ok",
                             f"Nivel actual: {level or '?'}.", "Security → Settings → Security Level: Medium o más."))
        checks.append(_check("browser_check", "Browser Integrity Check", "ok" if s.get("browser_check") == "on" else "warn",
                             "Bloquea clientes con headers típicos de bots/spam." if s.get("browser_check") == "on" else "Desactivado.",
                             "Security → Settings → Browser Integrity Check: On."))
    bot = raw.get("bot")
    if bot is None:
        checks.append(_check("bot_fight", "Bot Fight Mode", "unknown", "El token no puede leer la configuración de bots.",
                             "Agregá el permiso Zone → Bot Management → Read al token."))
    else:
        on = bool(bot.get("fight_mode"))
        checks.append(_check("bot_fight", "Bot Fight Mode", "ok" if on else "warn",
                             "Desafía bots conocidos." if on else "Desactivado.",
                             "Security → Bots → Bot Fight Mode: On. Ojo: también desafía a integradores que llamen con scripts; probalo antes en endpoints de API."))
    prefixes = sorted({p for ps in hosts.values() for p in ps})
    rl = raw.get("ratelimit_rules")
    if rl is None:
        checks.append(_check("ratelimit", "Rate limiting en los endpoints vigilados", "unknown",
                             "El token no puede leer las reglas del WAF.", "Agregá el permiso Zone → Zone WAF → Read al token."))
    else:
        covered = _covers(rl, prefixes)
        checks.append(_check("ratelimit", "Rate limiting en los endpoints vigilados",
                             "ok" if covered else "warn" if rl else "fail",
                             "Hay una regla que cubre los endpoints vigilados." if covered
                             else f"{len(rl)} regla(s) de rate limiting, ninguna cubre {', '.join(prefixes)}." if rl
                             else "No hay reglas de rate limiting: nada frena la fuerza bruta ni la enumeración.",
                             "Usá la regla sugerida de abajo."))
    custom = raw.get("custom_rules")
    if custom is None:
        checks.append(_check("geo", "Filtro por país", "unknown",
                             "El token no puede leer las reglas del WAF.", "Agregá el permiso Zone → Zone WAF → Read al token."))
    else:
        geo = [r for r in custom if r.get("enabled") is not False
               and any(f in (r.get("expression") or "") for f in ("ip.src.country", "ip.geoip.country"))]
        checks.append(_check("geo", "Filtro por país en endpoints sensibles", "ok" if geo else "warn",
                             f"{len(geo)} regla(s) filtran por país." if geo
                             else f"Ninguna regla limita el acceso desde fuera de {', '.join(countries)}.",
                             "Usá la regla sugerida de abajo (Managed Challenge, no Block, para no cortar a viajeros)."))
    weights = {"ok": 1.0, "warn": 0.5, "fail": 0.0}
    scored = [c for c in checks if c["status"] in weights]
    score = round(100 * sum(weights[c["status"]] for c in scored) / len(scored)) if scored else None
    sugg = suggested_rules(hosts, countries, geo_hosts, allow_ips)
    for r in sugg:
        r["state"] = _rule_state(raw.get("custom_rules" if r["kind"] == "geo" else "ratelimit_rules"), r)
    return {"score": score, "checks": checks, "hosts": hosts, "suggested_rules": sugg, "errors": raw.get("errors") or {}}
