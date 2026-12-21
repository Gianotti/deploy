"""/security — anomalies on the watched endpoints, incidents and Cloudflare posture (admin only:
the payloads list end users' IPs, residential included, so they must never reach /public/*).

Every CHECK_EVERY_MIN minutes the scheduler job `security_checks` (`run_checks()`):
1. stores each watched endpoint's traffic per UTC hour in `security_endpoint_hours` (the baseline;
   Cloudflare keeps only a few days), asking only for the hours still missing;
2. analyses the last WINDOW minutes with `endpoint_security.get_endpoint_security()`;
3. looks for vulnerability scans (.env, .git, wp-admin…) on every watched host;
4. runs the pure detectors (services/security_anomalies.py), turns anomalies into incidents
   (deduplicated per endpoint + kind) and posts new / escalated ones to Google Chat.

Config: IntegrationConfig "security_config" (enabled, countries, webhook_url, min_severity,
base_url). The watched URLs are the same list as Admin → Cloudflare ("cloudflare_watched_endpoints"),
now with `kind` (login|payments|api|public) and optional per-URL `countries`.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.api.endpoints.cloudflare import _save_watched, _watched, get_cf_creds
from app.db.base import SessionLocal, get_db
from app.models.integration_config import IntegrationConfig
from app.models.security import SecurityEndpointHour, SecurityIncident
from app.services import cloudflare_service as cf
from app.services import endpoint_security as es
from app.services import security_anomalies as sa
from app.services import security_posture as posture
from app.services.google_chat import send_to_webhook

router = APIRouter(prefix="/security", tags=["security"], dependencies=[Depends(require_admin)])

CONFIG_KEY = "security_config"
CHECK_EVERY_MIN = 10
WINDOW = 15                     # minutes analysed per check
HISTORY_KEEP_DAYS = 35
INGEST_LAG = timedelta(minutes=10)   # Cloudflare analytics can arrive a few minutes late

_run_lock = threading.Lock()
_state: dict = {"running": False, "checked_at": None, "endpoints": {}, "scanners": [], "error": None}


# ── Config ────────────────────────────────────────────────────────────────────

class SecurityConfig(BaseModel):
    enabled: bool = True
    countries: list[str] = sa.DEFAULT_COUNTRIES
    webhook_url: str = ""
    min_severity: str = "medium"
    base_url: str = ""


def load_config(db: Session) -> SecurityConfig:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == CONFIG_KEY).first()
    try:
        return SecurityConfig(**json.loads(row.value)) if row else SecurityConfig()
    except Exception:
        return SecurityConfig()


@router.get("/config")
def get_config(db: Session = Depends(get_db)):
    return load_config(db)


@router.post("/config")
def save_config(payload: SecurityConfig, db: Session = Depends(get_db)):
    try:
        payload.countries = sa.normalize_countries(payload.countries)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not payload.countries:
        raise HTTPException(422, "Indicá al menos un país")
    if payload.min_severity not in sa.SEVERITIES:
        raise HTTPException(422, "Severidad inválida")
    payload.webhook_url = payload.webhook_url.strip()
    if payload.webhook_url and not payload.webhook_url.startswith("https://chat.googleapis.com/"):
        raise HTTPException(422, "El webhook tiene que ser de Google Chat (https://chat.googleapis.com/…)")
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == CONFIG_KEY).first()
    if row:
        row.value = payload.model_dump_json()
    else:
        db.add(IntegrationConfig(key=CONFIG_KEY, value=payload.model_dump_json()))
    db.commit()
    return payload


@router.post("/config/test")
def test_notify(db: Session = Depends(get_db)):
    cfg = load_config(db)
    if not cfg.webhook_url:
        raise HTTPException(400, "Configurá primero el webhook de Google Chat")
    ok = send_to_webhook(cfg.webhook_url, "🛡️ *Seguridad*: mensaje de prueba. Acá van a llegar las anomalías detectadas.")
    if not ok:
        raise HTTPException(502, "Google Chat rechazó el mensaje")
    return {"ok": True}


class WatchedUpdate(BaseModel):
    key: str
    label: str | None = None
    kind: str = "public"
    countries: list[str] | None = None


@router.put("/watched")
def update_watched(payload: WatchedUpdate, db: Session = Depends(get_db)):
    if payload.kind not in sa.KINDS:
        raise HTTPException(422, "Tipo inválido")
    try:
        countries = sa.normalize_countries(payload.countries) if payload.countries else None
    except ValueError as e:
        raise HTTPException(422, str(e))
    items = _watched(db)
    item = next((i for i in items if i["key"] == payload.key), None)
    if not item:
        raise HTTPException(404, "Endpoint no encontrado")
    item.update(label=(payload.label or "").strip() or None, kind=payload.kind, countries=countries)
    _save_watched(db, items)
    return _watched(db)


# ── Cloudflare fetches (no DB) ────────────────────────────────────────────────

_HOURS_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
 total: httpRequestsAdaptiveGroups(limit:100,filter:$f){count dimensions{datetimeHour}}
 countries: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientCountryName}}
 status: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour edgeResponseStatus}}
 uas: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour userAgent}}
}}}"""

_SCAN_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
 rows: httpRequestsAdaptiveGroups(limit:2000,orderBy:[count_DESC],filter:$f){count dimensions{clientIP clientRequestPath clientCountryName userAgent}}
}}}"""


def _zone_for(creds: dict, host: str) -> dict:
    zone = cf.resolve_zone(host, cf.list_zones(creds["account_id"], creds["api_token"]))
    if not zone:
        raise ValueError(f"Ninguna zona de Cloudflare contiene '{host}'")
    return zone


def fetch_hours(creds: dict, w: dict, start: datetime, end: datetime) -> dict[str, dict]:
    """Hourly compact stats of one endpoint for [start, end). If the plan refuses the range, the
    last 3 hours are tried instead."""
    zone = _zone_for(creds, w["host"])
    for a in (start, max(start, end - timedelta(hours=3))):
        d = cf._graphql(creds["api_token"], _HOURS_QUERY,
                        {"z": zone["id"], "f": es._filter(w["host"], w["path_prefix"] + "%", a, end)})
        if not d.get("errors") and d.get("data"):
            return sa.compact_hours(d["data"]["viewer"]["zones"][0])
    raise RuntimeError(f"Cloudflare GraphQL: {json.dumps(d.get('errors'))[:300]}")


def fetch_scan(creds: dict, host: str, end: datetime) -> dict:
    zone = _zone_for(creds, host)
    f = {"datetime_geq": cf._iso(end - timedelta(minutes=WINDOW)), "datetime_lt": cf._iso(end),
         "clientRequestHTTPHost": host, "OR": [{"clientRequestPath_like": p} for p in sa.SCANNER_PATTERNS]}
    d = cf._graphql(creds["api_token"], _SCAN_QUERY, {"z": zone["id"], "f": f})
    if d.get("errors") or not d.get("data"):
        raise RuntimeError(f"Cloudflare GraphQL: {json.dumps(d.get('errors'))[:300]}")
    return sa.scanner_findings(d["data"]["viewer"]["zones"][0]["rows"])


# ── Checks ────────────────────────────────────────────────────────────────────

def _as_utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _history(db: Session, key: str, since: datetime) -> dict[datetime, dict]:
    rows = (db.query(SecurityEndpointHour)
            .filter(SecurityEndpointHour.endpoint_key == key, SecurityEndpointHour.hour >= since).all())
    return {_as_utc(r.hour): {**json.loads(r.data), "complete": r.complete} for r in rows}


def _store_hours(db: Session, key: str, hours: dict[str, dict], start: datetime, now: datetime) -> None:
    existing = {_as_utc(r.hour): r for r in db.query(SecurityEndpointHour)
                .filter(SecurityEndpointHour.endpoint_key == key, SecurityEndpointHour.hour >= start).all()}
    h = start
    top = now.replace(minute=0, second=0, microsecond=0)
    while h <= top:
        data = hours.get(cf._iso(h)) or {"requests": 0, "countries": {}, "status": {}, "scripted": 0}
        complete = h + timedelta(hours=1) <= now - INGEST_LAG
        row = existing.get(h)
        if row is None:
            db.add(SecurityEndpointHour(endpoint_key=key, hour=h, complete=complete, data=json.dumps(data), updated_at=now))
        elif not row.complete:
            row.data, row.complete, row.updated_at = json.dumps(data), complete, now
        h += timedelta(hours=1)
    db.commit()


def _record(db: Session, cfg: SecurityConfig, key: str, label: str, anomaly: dict, now: datetime) -> None:
    fp = sa.fingerprint(key, anomaly["kind"])
    last = (db.query(SecurityIncident).filter(SecurityIncident.fingerprint == fp)
            .order_by(SecurityIncident.id.desc()).first())
    existing = {"status": last.status, "severity": last.severity, "last_seen": _as_utc(last.last_seen)} if last else None
    decision = sa.merge_decision(existing, anomaly, now)
    if decision == "new":
        if last and last.status != "resolved":     # stale: the new occurrence replaces it
            last.status, last.resolved_at, last.resolved_by = "resolved", now, "auto"
        db.add(SecurityIncident(fingerprint=fp, endpoint_key=key, kind=anomaly["kind"], severity=anomaly["severity"],
                                title=anomaly["title"], detail=anomaly["detail"], evidence=json.dumps(anomaly["evidence"]),
                                status="open", hits=1, first_seen=now, last_seen=now))
    else:
        last.hits += 1
        last.last_seen = now
        last.title, last.detail, last.evidence = anomaly["title"], anomaly["detail"], json.dumps(anomaly["evidence"])
        if decision == "escalate":
            last.severity = anomaly["severity"]
            if last.status == "ack":
                last.status = "open"
    db.commit()
    if decision in ("new", "escalate") and cfg.webhook_url and sa.should_notify(anomaly["severity"], cfg.min_severity):
        send_to_webhook(cfg.webhook_url, sa.chat_text(label, anomaly, decision == "escalate", cfg.base_url))


def _live_summary(live: dict, expected: list[str]) -> dict:
    total = live.get("requests") or 0
    exp = set(expected)
    scripted = sum(u["requests"] for u in live.get("user_agents") or [] if u.get("kind") in ("script", "bot"))
    countries = [{**c, "expected": c["country"] in exp} for c in live.get("countries") or []]
    outside = sum(c["requests"] for c in countries if not c["expected"] and c["country"] not in sa.UNKNOWN_COUNTRIES)
    return {
        "requests": total, "rpm": round(total / WINDOW, 1), "rpm_peak": live.get("rpm_peak"),
        "unique_ips": live.get("unique_ips"), "suspicious_ips": live.get("suspicious_ips"),
        "status": live.get("status"), "error_4xx_share": live.get("error_4xx_share"),
        "error_5xx_share": live.get("error_5xx_share"),
        "scripted_share": round(scripted / total, 3) if total else 0.0,
        "outside_share": round(outside / total, 3) if total else 0.0,
        "countries": countries[:15], "plan": live.get("plan"), "zone": live.get("zone"),
        "waf_expression": live.get("waf_expression"),
    }


def run_checks() -> dict:
    """One full pass (see module doc). Safe to call from the scheduler or a request thread."""
    if not _run_lock.acquire(blocking=False):
        return _state
    _state["running"] = True
    db = SessionLocal()
    try:
        creds = get_cf_creds(db)
        cfg = load_config(db)
        watched = _watched(db)
        if not creds or not watched:
            _state.update(error=None if creds else "Cloudflare no está configurado", endpoints={}, scanners=[])
            return _state
        now = sa.now_utc().replace(second=0, microsecond=0)
        since = now - timedelta(days=sa.BASELINE_DAYS + 1)
        histories = {w["key"]: _history(db, w["key"], since) for w in watched}
        starts = {w["key"]: sa.hours_to_fetch({h: d["complete"] for h, d in histories[w["key"]].items()}, now) for w in watched}

        def fetch(w: dict) -> dict:
            out: dict = {}
            if starts[w["key"]]:
                try:
                    out["hours"] = fetch_hours(creds, w, starts[w["key"]], now)
                except Exception as e:
                    out["hours_error"] = str(e)[:300]
            try:
                out["live"] = es.get_endpoint_security(creds["account_id"], creds["api_token"], w["url"], WINDOW)
            except Exception as e:
                out["error"] = str(e)[:300]
            return out

        hosts = sorted({w["host"] for w in watched})

        def scan(host: str) -> dict:
            try:
                return {"host": host, **fetch_scan(creds, host, now)}
            except Exception as e:
                return {"host": host, "error": str(e)[:300], "requests": 0, "ips": [], "anomaly": None}

        with ThreadPoolExecutor(max_workers=3) as pool:
            fetched = dict(zip([w["key"] for w in watched], pool.map(fetch, watched)))
            scans = list(pool.map(scan, hosts))

        endpoints = {}
        for w in watched:
            r = fetched[w["key"]]
            if "hours" in r:
                _store_hours(db, w["key"], r["hours"], starts[w["key"]], now)
                histories[w["key"]] = _history(db, w["key"], since)
            expected = w.get("countries") or cfg.countries
            entry = {"checked_at": cf._iso(now), "error": r.get("error"), "hours_error": r.get("hours_error"),
                     "countries": expected, "anomalies": []}
            if "live" in r:
                base = sa.baseline({h: d for h, d in histories[w["key"]].items() if d["complete"]}, now)
                anomalies = sa.detect(r["live"], expected, base, w.get("kind") or "public", WINDOW)
                entry.update(live=_live_summary(r["live"], expected), baseline=base, anomalies=anomalies)
                if cfg.enabled:
                    for a in anomalies:
                        _record(db, cfg, w["key"], w.get("label") or w["url"], a, now)
            endpoints[w["key"]] = entry
        for s in scans:
            if s.get("anomaly") and cfg.enabled:
                _record(db, cfg, s["host"], f"{s['host']} (todo el sitio)", s["anomaly"], now)

        # Incidents nobody saw again in a while close themselves
        stale = now - sa.INCIDENT_AUTO_RESOLVE
        for inc in db.query(SecurityIncident).filter(SecurityIncident.status != "resolved").all():
            if _as_utc(inc.last_seen) < stale:
                inc.status, inc.resolved_at, inc.resolved_by = "resolved", now, "auto"
        db.query(SecurityEndpointHour).filter(
            SecurityEndpointHour.hour < now - timedelta(days=HISTORY_KEEP_DAYS)).delete()
        db.commit()
        _state.update(checked_at=cf._iso(now), endpoints=endpoints, scanners=scans, error=None)
        return _state
    except Exception as e:
        _state["error"] = str(e)[:300]
        print(f"[security] check failed: {e}")
        return _state
    finally:
        _state["running"] = False
        db.close()
        _run_lock.release()


def check_job() -> None:
    db = SessionLocal()
    try:
        enabled = load_config(db).enabled
    finally:
        db.close()
    if enabled:
        run_checks()


# ── Read endpoints ────────────────────────────────────────────────────────────

def _incident_out(i: SecurityIncident) -> dict:
    return {"id": i.id, "endpoint_key": i.endpoint_key, "kind": i.kind, "severity": i.severity, "title": i.title,
            "detail": i.detail, "evidence": json.loads(i.evidence or "{}"), "status": i.status, "hits": i.hits,
            "first_seen": cf._iso(_as_utc(i.first_seen)), "last_seen": cf._iso(_as_utc(i.last_seen)),
            "resolved_at": cf._iso(_as_utc(i.resolved_at)) if i.resolved_at else None, "resolved_by": i.resolved_by}


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    creds = get_cf_creds(db)
    cfg = load_config(db)
    watched = _watched(db)
    if creds and watched and not _state["checked_at"] and not _state["running"]:
        threading.Thread(target=run_checks, daemon=True).start()
        _state["running"] = True
    now = sa.now_utc()
    open_rows = db.query(SecurityIncident).filter(SecurityIncident.status != "resolved").all()
    open_by_key: dict[str, list] = {}
    for i in open_rows:
        open_by_key.setdefault(i.endpoint_key, []).append(i)
    since = now - timedelta(hours=48)
    endpoints = []
    for w in watched:
        hist = _history(db, w["key"], since)
        expected = set(w.get("countries") or cfg.countries)
        series = [{"hour": cf._iso(h), "requests": d.get("requests", 0),
                   "outside": sum(n for c, n in (d.get("countries") or {}).items()
                                  if c not in expected and c not in sa.UNKNOWN_COUNTRIES)}
                  for h, d in sorted(hist.items())]
        incs = open_by_key.get(w["key"], [])
        worst = max((sa.SEVERITIES.index(i.severity) for i in incs if i.status == "open"), default=-1)
        endpoints.append({**w, "custom_countries": bool(w.get("countries")),
                          **(_state["endpoints"].get(w["key"]) or {}), "countries": sorted(expected),
                          "open_incidents": len(incs), "worst": sa.SEVERITIES[worst] if worst >= 0 else None,
                          "history": series})
    return {
        "configured": bool(creds), "enabled": cfg.enabled, "running": _state["running"],
        "checked_at": _state["checked_at"], "error": _state["error"], "every_minutes": CHECK_EVERY_MIN,
        "window_minutes": WINDOW, "countries": cfg.countries, "notifications": bool(cfg.webhook_url),
        "endpoints": endpoints, "scanners": _state["scanners"],
        "open_incidents": sum(1 for i in open_rows if i.status == "open"),
        "ack_incidents": sum(1 for i in open_rows if i.status == "ack"),
    }


@router.post("/check", status_code=202)
def check_now(db: Session = Depends(get_db)):
    if not get_cf_creds(db):
        raise HTTPException(400, "Cloudflare no está configurado")
    if not _state["running"]:
        _state["running"] = True
        threading.Thread(target=run_checks, daemon=True).start()
    return {"running": True}


@router.get("/incidents")
def incidents(status: str = "active", limit: int = 200, db: Session = Depends(get_db)):
    q = db.query(SecurityIncident)
    if status == "active":
        q = q.filter(SecurityIncident.status != "resolved")
    elif status in ("open", "ack", "resolved"):
        q = q.filter(SecurityIncident.status == status)
    rows = q.order_by(SecurityIncident.last_seen.desc()).limit(max(1, min(limit, 1000))).all()
    labels = {w["key"]: w.get("label") or w["url"] for w in _watched(db)}
    return [{**_incident_out(i), "endpoint_label": labels.get(i.endpoint_key) or f"{i.endpoint_key} (todo el sitio)"}
            for i in rows]


class IncidentUpdate(BaseModel):
    status: str


@router.patch("/incidents/{incident_id}")
def update_incident(incident_id: int, payload: IncidentUpdate, db: Session = Depends(get_db),
                    user=Depends(get_current_user)):
    if payload.status not in ("open", "ack", "resolved"):
        raise HTTPException(422, "Estado inválido")
    inc = db.get(SecurityIncident, incident_id)
    if not inc:
        raise HTTPException(404, "Incidente no encontrado")
    inc.status = payload.status
    if payload.status == "resolved":
        inc.resolved_at, inc.resolved_by = sa.now_utc(), getattr(user, "email", None) or "api-key"
    else:
        inc.resolved_at = inc.resolved_by = None
    db.commit()
    return _incident_out(inc)


@router.get("/posture")
def get_posture(refresh: bool = False, db: Session = Depends(get_db)):
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "Cloudflare no está configurado")
    cfg = load_config(db)
    hosts: dict[str, list[str]] = {}
    for w in _watched(db):
        hosts.setdefault(w["host"], []).append(w["path_prefix"])
    try:
        return posture.get_posture(creds["account_id"], creds["api_token"], hosts, cfg.countries, refresh)
    except Exception as e:
        raise HTTPException(502, f"Cloudflare: {str(e)[:200]}")
