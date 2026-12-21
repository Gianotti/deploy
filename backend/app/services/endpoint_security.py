"""Métricas de seguridad para un endpoint puntual (ej. /payments/intentions/:publicId).

Pensado para investigar un ataque: a diferencia de `cloudflare_service.get_bot_traffic`,
acá se devuelven TODAS las IPs con más tráfico al endpoint (también residenciales),
porque el atacante puede venir de cualquier red. Por eso solo se expone por la API
autenticada de admin y nunca por /public/*.

`parse_endpoint` y `analyze` son puras (sin red) para poder testearlas;
`get_endpoint_security` hace las consultas a la GraphQL Analytics API.
"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from app.services import cloudflare_service as cf

WINDOWS = (15, 60, 360, 1440)       # minutos permitidos
# Límites de grupos por consulta (el máximo de la API es 10000). Se devuelven todas las IPs
# hasta MAX_IPS; el detalle por IP (status, UA, ids, pico) sale de grupos (ip, x) ordenados
# por volumen, así que en IPs de muy poco tráfico puede quedar incompleto.
MAX_IPS = 5000
DETAIL_GROUPS = 10000
MAX_UAS = 300
UAS_PER_IP = 5
_TTL = 60
_cache: dict[tuple, tuple[float, dict]] = {}

# Umbrales de la heurística por IP
ENUM_STRONG, ENUM_WEAK = 20, 5      # publicIds distintos
RATE_STRONG, RATE_WEAK = 30, 5      # requests por minuto (pico)
ERR_MIN_REQUESTS = 10
LIKELY, POSSIBLE = 4, 2


def parse_endpoint(url: str) -> tuple[str, str]:
    """'https://api.x.io/payments/intentions/:publicId' → ('api.x.io', '/payments/intentions/').

    Lo que viene desde el primer segmento parametrizado (`:id`, `{id}`, `*`) se descarta;
    el prefijo siempre termina en '/'.
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("URL vacía")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if not host or "." not in host:
        raise ValueError("La URL no tiene un host válido")
    segments = []
    for seg in parts.path.split("/"):
        if not seg:
            continue
        if seg.startswith((":", "{", "<", "*")):
            break
        segments.append(seg)
    if not segments:
        raise ValueError("Indicá el path del endpoint (ej. /payments/intentions/:publicId)")
    return host, "/" + "/".join(segments) + "/"


def endpoint_key(host: str, prefix: str) -> str:
    return f"{host}{prefix}"


def bucket_for(minutes: int) -> tuple[str, int]:
    """Dimensión de tiempo de la serie y su tamaño en minutos."""
    if minutes <= 60:
        return "datetimeMinute", 1
    if minutes <= 360:
        return "datetimeFiveMinutes", 5
    return "datetimeFifteenMinutes", 15


def public_id(path: str, prefix: str) -> str | None:
    if not path.startswith(prefix):
        return None
    rest = path[len(prefix):].split("?", 1)[0]
    seg = rest.split("/", 1)[0]
    return seg or None


def _status_bucket(code: int) -> str:
    return f"{code // 100}xx" if 100 <= code < 600 else "otro"


def _score_ip(ip: dict, bucket_minutes: int) -> tuple[int, list[str]]:
    score, reasons = 0, []
    ids = ip["distinct_ids"]
    if ids >= ENUM_STRONG:
        score += 3
        reasons.append(f"{ids} publicIds distintos (posible enumeración)")
    elif ids >= ENUM_WEAK:
        score += 1
        reasons.append(f"{ids} publicIds distintos")
    rpm = ip["peak_rpm"]
    if rpm >= RATE_STRONG:
        score += 2
        reasons.append(f"pico de {rpm} req/min")
    elif rpm >= RATE_WEAK:
        score += 1
        reasons.append(f"pico de {rpm} req/min")
    if ip["requests"] >= ERR_MIN_REQUESTS and ip["error_share"] >= 0.5:
        score += 2
        reasons.append(f"{round(ip['error_share'] * 100)}% respuestas 4xx")
    if ip["kind"] in ("script", "bot"):
        score += 2
        reasons.append(f"cliente automatizado ({ip['label']})")
    elif ip["kind"] == "datacenter":
        score += 1
        reasons.append(ip["label"])
    elif ip["kind"] == "ai_crawler" or ip["kind"] == "search":
        score += 1
        reasons.append(ip["label"])
    return score, reasons


def analyze(z: dict, prefix: str, minutes: int, has_asn: bool) -> dict:
    """Arma las métricas a partir de las respuestas de `_CORE_QUERY` + `_DETAIL_QUERY` (sin red)."""
    total = z["total"][0]["count"] if z["total"] else 0
    _, bucket_min = bucket_for(minutes)

    status = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
    codes: dict[int, int] = {}
    for g in z["status"]:
        code = g["dimensions"]["edgeResponseStatus"] or 0
        codes[code] = codes.get(code, 0) + g["count"]
        b = _status_bucket(code)
        if b in status:
            status[b] += g["count"]

    series_key = next(iter(z["series"][0]["dimensions"])) if z["series"] else None
    series = [{"t": g["dimensions"][series_key], "requests": g["count"]} for g in z["series"]]

    ips: dict[str, dict] = {}
    for g in z["ips"]:
        d = g["dimensions"]
        ips[d["clientIP"]] = {
            "ip": d["clientIP"],
            "country": d.get("clientCountryName") or "",
            "asn": d.get("clientASNDescription"),
            "requests": g["count"],
            "errors_4xx": 0,
            "status": {},
            "user_agent": None,
            "user_agents": [],
            "methods": {},
            "ids": set(),
            "peak_rpm": 0,
        }

    for g in z["ipStatus"]:
        ip = ips.get(g["dimensions"]["clientIP"])
        if ip is None:
            continue
        code = g["dimensions"]["edgeResponseStatus"] or 0
        ip["status"][str(code)] = ip["status"].get(str(code), 0) + g["count"]
        if 400 <= code < 500:
            ip["errors_4xx"] += g["count"]

    ua_ips: dict[str, set[str]] = {}
    for g in z["ipUA"]:   # ordenado por count DESC: el primero es el UA principal
        ua = g["dimensions"]["userAgent"] or ""
        ua_ips.setdefault(ua, set()).add(g["dimensions"]["clientIP"])
        ip = ips.get(g["dimensions"]["clientIP"])
        if ip is None:
            continue
        if ip["user_agent"] is None:
            ip["user_agent"] = ua
        if len(ip["user_agents"]) < UAS_PER_IP:
            ip["user_agents"].append({"user_agent": ua, "requests": g["count"]})

    for g in z["ipMethod"]:
        ip = ips.get(g["dimensions"]["clientIP"])
        if ip is not None:
            m = g["dimensions"]["clientRequestHTTPMethodName"]
            ip["methods"][m] = ip["methods"].get(m, 0) + g["count"]

    all_ids: set[str] = set()
    for g in z["ipPaths"]:
        pid = public_id(g["dimensions"]["clientRequestPath"], prefix)
        if pid is None:
            continue
        all_ids.add(pid)
        ip = ips.get(g["dimensions"]["clientIP"])
        if ip is not None:
            ip["ids"].add(pid)

    for g in z["ipSeries"]:
        ip = ips.get(g["dimensions"]["clientIP"])
        if ip is not None:
            rpm = -(-g["count"] // bucket_min)   # ceil
            ip["peak_rpm"] = max(ip["peak_rpm"], rpm)

    top: list[dict] = []
    for ip in ips.values():
        hit = cf.classify(ip["user_agent"] or "", ip["asn"]) if ip["user_agent"] is not None else None
        ip["kind"], ip["label"] = hit if hit else ("browser", "Navegador")
        ip["distinct_ids"] = len(ip.pop("ids"))
        ip["error_share"] = round(ip["errors_4xx"] / ip["requests"], 3) if ip["requests"] else 0.0
        ip["score"], ip["reasons"] = _score_ip(ip, bucket_min)
        ip["suspicion"] = "likely" if ip["score"] >= LIKELY else "possible" if ip["score"] >= POSSIBLE else "none"
        ip["share"] = round(ip["requests"] / total, 3) if total else 0.0
        top.append(ip)
    top.sort(key=lambda e: (-e["score"], -e["requests"]))

    user_agents = []
    for g in z["uas"]:
        ua = g["dimensions"]["userAgent"] or ""
        hit = cf.classify(ua, None)
        kind, label = hit if hit else ("browser", "Navegador")
        user_agents.append({"user_agent": ua, "requests": g["count"], "ips": len(ua_ips.get(ua, ())),
                            "share": round(g["count"] / total, 3) if total else 0.0, "kind": kind, "label": label})

    peak = max((p["requests"] for p in series), default=0)
    likely = [ip["ip"] for ip in top if ip["suspicion"] == "likely"]
    return {
        "requests": total,
        "rpm_avg": round(total / minutes, 1) if minutes else 0.0,
        "rpm_peak": -(-peak // bucket_min),
        "bucket_minutes": bucket_min,
        "unique_ips": len(z["ips"]),
        "unique_ips_capped": len(z["ips"]) >= MAX_IPS,
        "distinct_ids": len(all_ids),
        "distinct_ids_capped": len(z["ipPaths"]) >= DETAIL_GROUPS,
        "detail_partial": any(len(z[k]) >= DETAIL_GROUPS for k in ("ipStatus", "ipUA", "ipPaths", "ipSeries")),
        "status": status,
        "status_codes": dict(sorted(codes.items(), key=lambda kv: -kv[1])[:10]),
        "error_4xx_share": round(status["4xx"] / total, 3) if total else 0.0,
        "error_5xx_share": round(status["5xx"] / total, 3) if total else 0.0,
        "likely_wrong_path": likely_wrong_path(codes, total),
        "methods": {g["dimensions"]["clientRequestHTTPMethodName"]: g["count"] for g in z["methods"]},
        "countries": [{"country": g["dimensions"]["clientCountryName"] or "?", "requests": g["count"]} for g in z["countries"]],
        "series": series,
        "top_ips": top,
        "user_agents": user_agents,
        "unique_user_agents": len(z["uas"]),
        "unique_user_agents_capped": len(z["uas"]) >= MAX_UAS,
        "suspicious_ips": sum(1 for ip in top if ip["suspicion"] != "none"),
        "has_asn": has_asn,
        "waf_expression": waf_expression(prefix, likely),
    }


WRONG_PATH_404_SHARE = 0.9


def likely_wrong_path(codes: dict[int, int], total: int) -> bool:
    """Casi todo 404: el prefijo probablemente no es una ruta real del API (ej. un typo)."""
    return total > 0 and codes.get(404, 0) / total >= WRONG_PATH_404_SHARE


def waf_expression(prefix: str, ips: list[str]) -> str | None:
    """Expresión para una regla WAF personalizada de Cloudflare que bloquea esas IPs en el endpoint."""
    if not ips:
        return None
    return f'(starts_with(http.request.uri.path, "{prefix}") and ip.src in {{{" ".join(ips)}}})'


def analyze_firewall(rows: list[dict]) -> dict:
    by_action: dict[str, int] = {}
    by_rule: dict[str, dict] = {}
    by_ip: dict[str, dict] = {}
    total = 0
    for g in rows:
        d = g["dimensions"]
        total += g["count"]
        by_action[d["action"]] = by_action.get(d["action"], 0) + g["count"]
        rule = d.get("description") or d.get("source") or "?"
        r = by_rule.setdefault(rule, {"rule": rule, "source": d.get("source") or "", "requests": 0})
        r["requests"] += g["count"]
        e = by_ip.setdefault(d["clientIP"], {"ip": d["clientIP"], "requests": 0, "actions": {}})
        e["requests"] += g["count"]
        e["actions"][d["action"]] = e["actions"].get(d["action"], 0) + g["count"]
    mitigated = sum(v for k, v in by_action.items() if k not in ("log", "skip", "allow"))
    return {
        "events": total,
        "mitigated": mitigated,
        "by_action": dict(sorted(by_action.items(), key=lambda kv: -kv[1])),
        "top_rules": sorted(by_rule.values(), key=lambda r: -r["requests"])[:10],
        "top_ips": sorted(by_ip.values(), key=lambda e: -e["requests"])[:10],
    }


# ── Consultas ────────────────────────────────────────────────────────────────

# Los números principales van en una consulta liviana, separada del detalle por IP:
# Cloudflare muestrea cada consulta según su costo, y si van juntas una consulta pesada
# hace perder países/IPs de poco volumen en el total.
_CORE_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){
 viewer{zones(filter:{zoneTag:$z}){
  total: httpRequestsAdaptiveGroups(limit:1,filter:$f){count}
  series: httpRequestsAdaptiveGroups(limit:1500,orderBy:[%(bucket)s_ASC],filter:$f){count dimensions{%(bucket)s}}
  status: httpRequestsAdaptiveGroups(limit:100,filter:$f){count dimensions{edgeResponseStatus}}
  methods: httpRequestsAdaptiveGroups(limit:20,filter:$f){count dimensions{clientRequestHTTPMethodName}}
  countries: httpRequestsAdaptiveGroups(limit:250,orderBy:[count_DESC],filter:$f){count dimensions{clientCountryName}}
 }}}"""

_DETAIL_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!,$nd:uint64!,$ni:uint64!,$nu:uint64!){
 viewer{zones(filter:{zoneTag:$z}){
  uas: httpRequestsAdaptiveGroups(limit:$nu,orderBy:[count_DESC],filter:$f){count dimensions{userAgent}}
  ips: httpRequestsAdaptiveGroups(limit:$ni,orderBy:[count_DESC],filter:$f){
   count dimensions{clientIP clientCountryName%(asn)s}
  }
  ipStatus: httpRequestsAdaptiveGroups(limit:$nd,orderBy:[count_DESC],filter:$f){count dimensions{clientIP edgeResponseStatus}}
  ipUA: httpRequestsAdaptiveGroups(limit:$nd,orderBy:[count_DESC],filter:$f){count dimensions{clientIP userAgent}}
  ipMethod: httpRequestsAdaptiveGroups(limit:$nd,orderBy:[count_DESC],filter:$f){count dimensions{clientIP clientRequestHTTPMethodName}}
  ipPaths: httpRequestsAdaptiveGroups(limit:$nd,orderBy:[count_DESC],filter:$f){count dimensions{clientIP clientRequestPath}}
  ipSeries: httpRequestsAdaptiveGroups(limit:$nd,orderBy:[count_DESC],filter:$f){count dimensions{clientIP %(bucket)s}}
 }}}"""

# Intervalo de muestreo que usó Cloudflare (1 = sin muestreo). Opcional: si falla se omite.
_SAMPLE_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){
 viewer{zones(filter:{zoneTag:$z}){
  s: httpRequestsAdaptiveGroups(limit:1,filter:$f){avg{sampleInterval}}
 }}}"""

DETAIL_KEYS = ("uas", "ips", "ipStatus", "ipUA", "ipMethod", "ipPaths", "ipSeries")
# Si la consulta de detalle es rechazada (costo/tamaño), se reintenta con estos límites.
FALLBACK_LIMITS = (2000, 2000, 100)   # (nd, ni, nu)

_FIREWALL_QUERY = """query($z:String!,$f:ZoneFirewallEventsAdaptiveGroupsFilter_InputObject!){
 viewer{zones(filter:{zoneTag:$z}){
  events: firewallEventsAdaptiveGroups(limit:500,orderBy:[count_DESC],filter:$f){
   count dimensions{action source description clientIP}
  }
 }}}"""

# Si el prefijo no matchea nada (ej. un typo en la URL) se muestran los paths
# reales bajo el primer segmento, para corregirlo.
_SIBLINGS_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){
 viewer{zones(filter:{zoneTag:$z}){
  paths: httpRequestsAdaptiveGroups(limit:200,orderBy:[count_DESC],filter:$f){count dimensions{clientRequestPath}}
 }}}"""


# ── Lo que Cloudflare ya frenó (bloqueo, desafío, rate limit) ─────────────────
# `securityAction` dice qué hizo Cloudflare con cada request. Si el plan no lo expone, se usa
# una aproximación: 403/429 en el borde sin respuesta del origen (el request nunca llegó al server).
STOP_ACTIONS = {"block", "challenge", "jschallenge", "managedchallenge", "connectionclose", "forceconnectionclose",
                "challengefailed", "jschallengefailed", "managedchallengefailed"}
EDGE_STOP_STATUSES = {403, 429}
ACTION_NAMES = {"block": "bloqueo", "challenge": "desafío", "jschallenge": "desafío JS", "managedchallenge": "desafío",
                "connectionclose": "conexión cortada", "forceconnectionclose": "conexión cortada",
                "challengefailed": "desafío fallido", "jschallengefailed": "desafío fallido",
                "managedchallengefailed": "desafío fallido"}
_MIT_DIMS = {
    "action": "clientIP clientCountryName edgeResponseStatus securityAction securitySource",
    "origin": "clientIP clientCountryName edgeResponseStatus originResponseStatus",
}
_MIT_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!,$n:uint64!){
 viewer{zones(filter:{zoneTag:$z}){
  rows: httpRequestsAdaptiveGroups(limit:$n,orderBy:[count_DESC],filter:$f){count dimensions{%s}}
 }}}"""
_PLAN_REFUSALS = ("securityaction", "securitysource", "originresponsestatus", "unknown field", "cannot query",
                  "does not have access", "not authorized", "not allowed")
_mit_unsupported: dict[str, set[str]] = {}   # zona → modos que el plan rechazó


def _norm_action(a: str | None) -> str:
    return (a or "").replace("_", "").replace(" ", "").lower()


def is_mitigated(d: dict, mode: str) -> bool:
    """¿Cloudflare frenó este grupo de requests? `d` = dimensions de una fila de `_MIT_QUERY`."""
    if mode == "action":
        return _norm_action(d.get("securityAction")) in STOP_ACTIONS
    return (d.get("edgeResponseStatus") or 0) in EDGE_STOP_STATUSES and not d.get("originResponseStatus")


def summarize_mitigation(rows: list[dict], mode: str) -> dict:
    """Filas agrupadas por IP/país/status/(acción|status de origen) → cuánto frenó Cloudflare, por IP y país."""
    out = {"mode": mode, "requests": 0, "mitigated": 0, "mitigated_4xx": 0, "share": 0.0,
           "by_ip": {}, "by_country": {}, "actions": {}, "sources": {}}
    for g in rows:
        d, n = g["dimensions"], g["count"]
        out["requests"] += n
        if not is_mitigated(d, mode):
            continue
        out["mitigated"] += n
        if 400 <= (d.get("edgeResponseStatus") or 0) < 500:
            out["mitigated_4xx"] += n
        ip, c = d.get("clientIP") or "", d.get("clientCountryName") or ""
        out["by_ip"][ip] = out["by_ip"].get(ip, 0) + n
        out["by_country"][c] = out["by_country"].get(c, 0) + n
        act = ACTION_NAMES.get(_norm_action(d.get("securityAction")), "bloqueo/desafío") if mode == "action" \
            else ("rate limit" if d.get("edgeResponseStatus") == 429 else "bloqueo/desafío")
        out["actions"][act] = out["actions"].get(act, 0) + n
        if d.get("securitySource"):
            out["sources"][d["securitySource"]] = out["sources"].get(d["securitySource"], 0) + n
    out["share"] = round(out["mitigated"] / out["requests"], 3) if out["requests"] else 0.0
    return out


def fetch_mitigation(token: str, zone_id: str, f: dict, limit: int = DETAIL_GROUPS) -> dict | None:
    """Lo frenado por Cloudflare para el filtro `f`, o None si el plan no permite saberlo."""
    bad = _mit_unsupported.setdefault(zone_id, set())
    for mode, dims in _MIT_DIMS.items():
        if mode in bad:
            continue
        try:
            d = cf._graphql(token, _MIT_QUERY % dims, {"z": zone_id, "f": f, "n": limit})
        except Exception:
            return None            # error de red: se reintenta en la próxima revisión
        if d.get("errors") or not d.get("data"):
            text = json.dumps(d.get("errors")).lower()
            if not any(w in text for w in _PLAN_REFUSALS):
                return None        # transitorio (límite de consultas, timeout): no se descarta el modo
            bad.add(mode)
            continue
        return summarize_mitigation(d["data"]["viewer"]["zones"][0]["rows"], mode)
    return None


def attach_mitigation(result: dict, mit: dict | None) -> dict:
    """Agrega a cada IP de `top_ips` cuántos de sus requests frenó Cloudflare, y el resumen (sin el detalle por IP)."""
    if mit is None:
        result["mitigation"] = None
        return result
    for ip in result.get("top_ips") or []:
        ip["mitigated"] = mit["by_ip"].get(ip["ip"], 0)
    result["mitigation"] = {k: v for k, v in mit.items() if k != "by_ip"}
    return result


def _filter(host: str, like: str, start: datetime, end: datetime) -> dict:
    return {
        "datetime_geq": cf._iso(start),
        "datetime_lt": cf._iso(end),
        "clientRequestHTTPHost": host,
        "clientRequestPath_like": like,
    }


def _siblings(token: str, zone_id: str, host: str, prefix: str, start: datetime, end: datetime) -> list[dict]:
    first = "/" + prefix.strip("/").split("/", 1)[0] + "/"
    try:
        d = cf._graphql(token, _SIBLINGS_QUERY, {"z": zone_id, "f": _filter(host, first + "%", start, end)})
        rows = d["data"]["viewer"]["zones"][0]["paths"] if not d.get("errors") else []
    except Exception:
        return []
    # Se agrupa hasta el segmento siguiente al primero (los ids no aportan)
    depth = 2
    agg: dict[str, int] = {}
    for r in rows:
        segs = [s for s in r["dimensions"]["clientRequestPath"].split("/") if s][:depth]
        p = "/" + "/".join(segs) + "/"
        agg[p] = agg.get(p, 0) + r["count"]
    return [{"path": k, "requests": v} for k, v in sorted(agg.items(), key=lambda kv: -kv[1])[:8]]


def _firewall(token: str, zone_id: str, host: str, prefix: str, start: datetime, end: datetime) -> dict | None:
    if zone_id in cf._no_fw_zones:
        return None
    try:
        d = cf._graphql(token, _FIREWALL_QUERY, {"z": zone_id, "f": _filter(host, prefix + "%", start, end)})
    except Exception:
        return None
    if d.get("errors"):
        if "access" in json.dumps(d["errors"]).lower():
            cf._no_fw_zones.add(zone_id)
        return None
    return analyze_firewall(d["data"]["viewer"]["zones"][0]["events"])


def get_endpoint_security(account_id: str, token: str, url: str, minutes: int) -> dict:
    """Métricas del endpoint en los últimos `minutes`. ValueError si la URL o la zona no sirven."""
    if minutes not in WINDOWS:
        raise ValueError(f"Ventana inválida; usar una de {WINDOWS}")
    host, prefix = parse_endpoint(url)
    zone = cf.resolve_zone(host, cf.list_zones(account_id, token))
    if not zone:
        raise ValueError(f"Ninguna zona de Cloudflare contiene '{host}'")

    key = (zone["id"], host, prefix, minutes)
    cached = _cache.get(key)
    if cached and time.time() - cached[0] < _TTL:
        return cached[1]

    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=minutes)
    like = prefix + "%"
    f = _filter(host, like, start, end)
    bucket, _ = bucket_for(minutes)

    def gql(query: str, variables: dict) -> dict:
        return cf._graphql(token, query, {"z": zone["id"], "f": f, **variables})

    def detail(with_asn: bool, limits: tuple[int, int, int]) -> dict:
        q = _DETAIL_QUERY % {"bucket": bucket, "asn": " clientASNDescription" if with_asn else ""}
        return gql(q, {"nd": limits[0], "ni": limits[1], "nu": limits[2]})

    def run_detail() -> tuple[dict | None, bool, str | None]:
        with_asn = zone["id"] not in cf._no_asn_zones
        error = None
        for limits in ((DETAIL_GROUPS, MAX_IPS, MAX_UAS), FALLBACK_LIMITS):
            try:
                d = detail(with_asn, limits)
                if with_asn and d.get("errors") and "clientasn" in json.dumps(d["errors"]).lower():
                    cf._no_asn_zones.add(zone["id"])
                    with_asn = False
                    d = detail(False, limits)
                if not d.get("errors") and d.get("data"):
                    return d["data"]["viewer"]["zones"][0], with_asn, None
                error = json.dumps(d.get("errors"))[:300]
            except Exception as e:
                error = str(e)[:300]
        return None, with_asn, error

    def run_sample() -> float | None:
        try:
            d = gql(_SAMPLE_QUERY, {})
            rows = d["data"]["viewer"]["zones"][0]["s"] if not d.get("errors") else []
            return rows[0]["avg"]["sampleInterval"] if rows else None
        except Exception:
            return None

    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            core_f = pool.submit(gql, _CORE_QUERY % {"bucket": bucket}, {})
            detail_f = pool.submit(run_detail)
            sample_f = pool.submit(run_sample)
            fw_f = pool.submit(_firewall, token, zone["id"], host, prefix, start, end)
            mit_f = pool.submit(fetch_mitigation, token, zone["id"], f)
            d = core_f.result()
            if d.get("errors") or not d.get("data"):
                raise RuntimeError(f"Cloudflare GraphQL: {json.dumps(d.get('errors'))[:300]}")
            z = dict(d["data"]["viewer"]["zones"][0])
            dz, with_asn, detail_error = detail_f.result()
            for k in DETAIL_KEYS:
                z[k] = (dz or {}).get(k, [])
            sample = sample_f.result()
            firewall = fw_f.result()
            mitigation = mit_f.result()

        # ipStatus/ipUA/… se piden sobre todo el tráfico y se cruzan con las IPs en `analyze`
        result = attach_mitigation(analyze(z, prefix, minutes, with_asn), mitigation)
        result.update({
            "zone": zone["name"],
            "plan": zone.get("plan"),
            "host": host,
            "path_prefix": prefix,
            "window_minutes": minutes,
            "from": cf._iso(start),
            "to": cf._iso(end),
            "firewall": firewall,
            "sample_interval": sample,
            "detail_error": detail_error,
            "suggested_paths": _siblings(token, zone["id"], host, prefix, start, end)
            if result["requests"] == 0 or result["likely_wrong_path"] else [],
        })
        _cache[key] = (time.time(), result)
        return result
    except Exception:
        if cached:
            return cached[1]
        raise
