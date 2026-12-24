"""Cloudflare firewall / WAF log and its statistics ("Firewall / WAF" in /security). Pure: no DB, no network.

Rows come from `firewallEventsAdaptive` (one per event, with rule, source and Ray ID) or, when the
plan doesn't expose firewall events, from `httpRequestsAdaptiveGroups` 403/429 that Cloudflare
produced itself (grouped per 5 minutes, no rule name). Both become the same event dict
(`from_firewall()` / `from_requests()`), stored in `security_firewall_events`.

Statistics (`summarize()`) take rows already grouped by SQL:
- `ip_hours`: {ip, hour, events, stopped} — activity per IP and UTC hour;
- `dims`: {ip, action, source, rule, country, asn_name, host, events, stopped}.
An IP is *recurrent* when it shows up on ≥ RECURRENT_DAYS distinct days or in ≥ RECURRENT_HOURS
distinct hours spread over ≥ RECURRENT_SPAN_HOURS; *persistent* when it is recurrent and was still
seen in the last 24 h (it keeps trying although Cloudflare stops it); *top recurrent* when it is in
the TOP_RECURRENT_SHARE (10%) of recurrent IPs with the most distinct hours (then days, then events),
at least one when there is any recurrent IP.
"""
from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone

from app.services.endpoint_security import is_mitigated

MAX_PATH = 300
MAX_UA = 400
RECURRENT_DAYS = 2
RECURRENT_HOURS = 3
RECURRENT_SPAN_HOURS = 6
TOP_RECURRENT_SHARE = 0.10
TOP_IPS = 300
EXPR_MAX = 4000            # Cloudflare custom rule expressions are limited to 4096 characters

# Actions that let the request through (logged, skipped, allowed or a challenge solved by a person)
PASSED_ACTIONS = {"log", "skip", "allow", "bypass", "challengesolved", "jschallengesolved", "challengebypassed",
                  "managedchallengenoninteractivesolved", "managedchallengeinteractivesolved", "managedchallengebypassed"}

ACTION_LABELS = {
    "block": "Bloqueo", "challenge": "Desafío", "jschallenge": "Desafío JS", "managedchallenge": "Managed Challenge",
    "challengefailed": "Desafío fallido", "jschallengefailed": "Desafío JS fallido",
    "managedchallengefailed": "Managed Challenge fallido", "connectionclose": "Conexión cortada",
    "forceconnectionclose": "Conexión cortada", "log": "Solo registro", "skip": "Omitido", "allow": "Permitido",
    "bypass": "Bypass", "challengesolved": "Desafío resuelto", "jschallengesolved": "Desafío JS resuelto",
    "managedchallengenoninteractivesolved": "Managed Challenge resuelto",
    "managedchallengeinteractivesolved": "Managed Challenge resuelto",
    "403": "403 en el borde", "429": "429 en el borde (rate limit)",
}
SOURCE_LABELS = {
    "waf": "WAF administrado", "firewallmanaged": "WAF administrado", "firewallcustom": "Reglas personalizadas",
    "firewallrules": "Reglas de firewall (legacy)", "ratelimit": "Rate limiting", "bic": "Browser Integrity Check",
    "hot": "Hotlink protection", "securitylevel": "Security level", "uablock": "Bloqueo por User-Agent",
    "zonelockdown": "Zone lockdown", "ip": "IP Access Rules", "iprange": "IP Access Rules", "country": "IP Access Rules (país)",
    "asn": "IP Access Rules (ASN)", "botfight": "Bot Fight Mode", "botmanagement": "Bot Management",
    "l7ddos": "Protección DDoS", "dlp": "DLP", "validation": "Validación", "apishield": "API Shield",
    "apishieldschemavalidation": "API Shield", "sanitycheck": "Sanity check", "linkmaze": "AI Labyrinth",
    "edge": "Borde de Cloudflare",
}

FW_FIELDS = ("datetime rayName action source ruleId description clientIP clientCountryName clientAsn "
             "clientASNDescription clientRequestHTTPHost clientRequestHTTPMethodName clientRequestPath userAgent")
FW_FIELDS_NO_ASN = ("datetime rayName action source ruleId description clientIP clientCountryName "
                    "clientRequestHTTPHost clientRequestHTTPMethodName clientRequestPath userAgent")
REQ_DIMS = {"action": "securityAction securitySource", "origin": "originResponseStatus"}


def norm(v: str | None) -> str:
    return (v or "").replace("_", "").replace(" ", "").lower()


def is_stopped(action: str | None) -> bool:
    return norm(action) not in PASSED_ACTIONS


def action_label(a: str) -> str:
    return ACTION_LABELS.get(norm(a), a or "?")


def source_label(s: str) -> str:
    return SOURCE_LABELS.get(norm(s), s or "?")


def _when(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def from_firewall(rows: list[dict], zone: str) -> list[dict]:
    """firewallEventsAdaptive rows → event dicts."""
    out = []
    for r in rows:
        ray = r.get("rayName") or hashlib.sha1(repr(sorted(r.items())).encode()).hexdigest()[:16]
        action = r.get("action") or "?"
        out.append({
            "fingerprint": f"{zone}|{ray}|{r.get('ruleId') or ''}|{action}", "zone": zone, "occurred_at": _when(r["datetime"]),
            "ip": r.get("clientIP") or "", "country": r.get("clientCountryName") or "",
            "asn": int(r["clientAsn"]) if str(r.get("clientAsn") or "").isdigit() else None,
            "asn_name": r.get("clientASNDescription") or None, "action": action, "source": r.get("source") or "",
            "rule_id": r.get("ruleId") or None, "rule": (r.get("description") or None),
            "host": r.get("clientRequestHTTPHost") or "", "method": r.get("clientRequestHTTPMethodName") or "",
            "path": (r.get("clientRequestPath") or "")[:MAX_PATH], "ua": (r.get("userAgent") or "")[:MAX_UA],
            "count": 1, "stopped": is_stopped(action), "origin": "firewall",
        })
    return out


def from_requests(rows: list[dict], zone: str, mode: str) -> list[dict]:
    """httpRequestsAdaptiveGroups rows (datetimeFiveMinutes + request dims + mode dims) → event
    dicts for what Cloudflare itself stopped. One row per 5-minute group."""
    out = []
    for g in rows:
        d = g["dimensions"]
        if not is_mitigated(d, mode):
            continue
        action = (d.get("securityAction") or str(d.get("edgeResponseStatus"))) if mode == "action" else str(d.get("edgeResponseStatus"))
        source = (d.get("securitySource") or "edge") if mode == "action" else "edge"
        path, ua = (d.get("clientRequestPath") or "")[:MAX_PATH], (d.get("userAgent") or "")[:MAX_UA]
        key = "|".join([d["datetimeFiveMinutes"], d.get("clientIP") or "", action, source, d.get("clientRequestHTTPHost") or "",
                        d.get("clientRequestHTTPMethodName") or "", path, ua, str(d.get("edgeResponseStatus"))])
        out.append({
            "fingerprint": f"{zone}|g|{hashlib.sha1(key.encode()).hexdigest()}", "zone": zone,
            "occurred_at": _when(d["datetimeFiveMinutes"]), "ip": d.get("clientIP") or "",
            "country": d.get("clientCountryName") or "", "asn": None, "asn_name": None, "action": action, "source": source,
            "rule_id": None, "rule": None, "host": d.get("clientRequestHTTPHost") or "",
            "method": d.get("clientRequestHTTPMethodName") or "", "path": path, "ua": ua,
            "count": g["count"], "stopped": True, "origin": mode,
        })
    return out


def dedupe(events: list[dict]) -> list[dict]:
    """Same fingerprint twice in one batch (overlapping pages): keep the last one."""
    return list({e["fingerprint"]: e for e in events}.values())


def next_cursor(rows: list[dict], start: datetime, end: datetime, limit: int) -> tuple[datetime, bool]:
    """After a firewall page: (where the next page starts, whether the range is done). A full page
    continues from its last event (overlap is deduplicated by fingerprint); a page stuck on one
    second moves on by one second."""
    if len(rows) < limit:
        return end, True
    last = max(_when(r["datetime"]) for r in rows)
    return (last if last > start else start + timedelta(seconds=1)), False


def _top(d: dict[str, dict], n: int, key: str = "events") -> list[dict]:
    return sorted(d.values(), key=lambda r: -r[key])[:n]


def block_expression(ips: list[str]) -> dict:
    """Copyable custom rule expression for these IPs, cut so it stays under Cloudflare's limit."""
    used: list[str] = []
    for ip in ips:
        if len("(ip.src in {" + " ".join(used + [ip]) + "})") > EXPR_MAX:
            break
        used.append(ip)
    return {"expression": f"(ip.src in {{{' '.join(used)}}})" if used else None, "included": len(used),
            "left_out": len(ips) - len(used), "list": "\n".join(ips)}


def summarize(ip_hours: list[dict], dims: list[dict], now: datetime, days: int,
              integrators: dict[str, str] | None = None, allowed: set[str] | None = None) -> dict:
    integrators, allowed = integrators or {}, allowed or set()
    bucket = (lambda h: h.strftime("%Y-%m-%dT%H:00:00Z")) if days <= 1 else (lambda h: h.strftime("%Y-%m-%d"))
    series: dict[str, dict] = {}
    ips: dict[str, dict] = {}
    for r in ip_hours:
        h = r["hour"]
        s = series.setdefault(bucket(h), {"t": bucket(h), "events": 0, "stopped": 0})
        s["events"] += r["events"]
        s["stopped"] += r["stopped"]
        e = ips.setdefault(r["ip"], {"ip": r["ip"], "events": 0, "stopped": 0, "hours": set(), "days": set(),
                                     "first": h, "last": h})
        e["events"] += r["events"]
        e["stopped"] += r["stopped"]
        e["hours"].add(h)
        e["days"].add(h.date())
        e["first"], e["last"] = min(e["first"], h), max(e["last"], h)

    by_action: dict[str, dict] = {}
    by_source: dict[str, dict] = {}
    rules: dict[str, dict] = {}
    countries: dict[str, dict] = {}
    asns: dict[str, dict] = {}
    hosts: dict[str, dict] = {}
    ip_dims: dict[str, dict] = {}
    for r in dims:
        n, st = r["events"], r["stopped"]
        a = by_action.setdefault(r["action"], {"action": r["action"], "label": action_label(r["action"]), "events": 0,
                                                "stopped": is_stopped(r["action"])})
        a["events"] += n
        s = by_source.setdefault(r["source"], {"source": r["source"], "label": source_label(r["source"]), "events": 0, "ips": set()})
        s["events"] += n
        s["ips"].add(r["ip"])
        rk = f"{r['source']}|{r.get('rule') or ''}"
        ru = rules.setdefault(rk, {"rule": r.get("rule") or source_label(r["source"]), "source": source_label(r["source"]),
                                   "events": 0, "stopped": 0, "ips": set()})
        ru["events"] += n
        ru["stopped"] += st
        ru["ips"].add(r["ip"])
        for agg, k in ((countries, r.get("country") or ""), (asns, r.get("asn_name") or ""), (hosts, r.get("host") or "")):
            if k or agg is countries:
                x = agg.setdefault(k, {"key": k, "events": 0, "ips": set()})
                x["events"] += n
                x["ips"].add(r["ip"])
        d = ip_dims.setdefault(r["ip"], {"actions": {}, "sources": {}, "rules": {}, "country": "", "asn_name": "", "hosts": {}})
        d["actions"][r["action"]] = d["actions"].get(r["action"], 0) + n
        d["sources"][source_label(r["source"])] = d["sources"].get(source_label(r["source"]), 0) + n
        if r.get("rule"):
            d["rules"][r["rule"]] = d["rules"].get(r["rule"], 0) + n
        if r.get("host"):
            d["hosts"][r["host"]] = d["hosts"].get(r["host"], 0) + n
        d["country"] = d["country"] or r.get("country") or ""
        d["asn_name"] = d["asn_name"] or r.get("asn_name") or ""

    day_ago = now - timedelta(hours=24)
    rows = []
    for ip, e in ips.items():
        span = (e["last"] - e["first"]).total_seconds() / 3600
        recurrent = len(e["days"]) >= RECURRENT_DAYS or (len(e["hours"]) >= RECURRENT_HOURS and span >= RECURRENT_SPAN_HOURS)
        d = ip_dims.get(ip, {})
        rows.append({
            "ip": ip, "events": e["events"], "stopped": e["stopped"], "days_active": len(e["days"]),
            "hours_active": len(e["hours"]), "first_seen": e["first"].strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_seen": (e["last"] + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "recurrent": recurrent, "persistent": recurrent and e["last"] >= day_ago - timedelta(hours=1),
            "country": d.get("country", ""), "asn_name": d.get("asn_name", ""),
            "actions": dict(sorted(d.get("actions", {}).items(), key=lambda kv: -kv[1])),
            "sources": dict(sorted(d.get("sources", {}).items(), key=lambda kv: -kv[1])),
            "rules": [k for k, _ in sorted(d.get("rules", {}).items(), key=lambda kv: -kv[1])[:3]],
            "hosts": [k for k, _ in sorted(d.get("hosts", {}).items(), key=lambda kv: -kv[1])[:3]],
            "integrator": integrators.get(ip), "allowed": ip in allowed,
        })
    rows.sort(key=lambda r: (-r["events"], r["ip"]))
    recurrent = [r for r in rows if r["recurrent"]]
    ranked = sorted(recurrent, key=lambda r: (-r["hours_active"], -r["days_active"], -r["events"], r["ip"]))
    top = ranked[:math.ceil(len(ranked) * TOP_RECURRENT_SHARE)]
    top_ips = {r["ip"] for r in top}
    for r in rows:
        r["top_recurrent"] = r["ip"] in top_ips

    def blockable(items: list[dict]) -> list[str]:
        return [r["ip"] for r in items if r["stopped"] and not r["integrator"] and not r["allowed"]]

    candidates = blockable(recurrent)
    listed = rows[:TOP_IPS]
    listed += [r for r in top if r not in listed]       # the top recurrent always reach the table

    def sets_to_counts(items: list[dict]) -> list[dict]:
        return [{**x, "ips": len(x["ips"])} for x in items]

    total = sum(r["events"] for r in rows)
    return {
        "days": days,
        "totals": {"events": total, "stopped": sum(r["stopped"] for r in rows), "ips": len(rows),
                   "recurrent": len(recurrent), "persistent": sum(1 for r in recurrent if r["persistent"]),
                   "recurrent_events": sum(r["events"] for r in recurrent),
                   "top_recurrent": len(top), "top_recurrent_events": sum(r["events"] for r in top),
                   "top_recurrent_min_hours": top[-1]["hours_active"] if top else 0,
                   "integrators_hit": sum(1 for r in rows if r["integrator"])},
        "series": sorted(series.values(), key=lambda s: s["t"]),
        "by_action": _top(by_action, 20),
        "by_source": sets_to_counts(_top(by_source, 20)),
        "rules": sets_to_counts(_top(rules, 25)),
        "countries": sets_to_counts(_top(countries, 25)),
        "asns": sets_to_counts(_top(asns, 25)),
        "hosts": sets_to_counts(_top(hosts, 25)),
        "ips": listed,
        "integrator_ips": [r for r in rows if r["integrator"]][:50],
        "block": block_expression(candidates),
        "block_top": block_expression(blockable(top)),
    }
