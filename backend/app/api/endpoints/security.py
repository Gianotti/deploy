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
import re

import pytz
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
from app.models.integrator import Integrator
from app.models.security import SecurityAllowRule, SecurityEndpointHour, SecurityIncident
from app.services import cloudflare_service as cf
from app.services import endpoint_security as es
from app.services import security_anomalies as sa
from app.services import security_geo as geo
from app.services import security_posture as posture
from app.services import security_report as srep
from app.services.google_chat import send_to_webhook
from app.services.security_exposure import PROBE_UA

router = APIRouter(prefix="/security", tags=["security"], dependencies=[Depends(require_admin)])

CONFIG_KEY = "security_config"
CHECK_EVERY_MIN = 10
WINDOW = 15                     # minutes analysed per check
HISTORY_KEEP_DAYS = 35
INGEST_LAG = timedelta(minutes=10)   # Cloudflare analytics can arrive a few minutes late

_run_lock = threading.Lock()
_backfilled: set[str] = set()     # endpoint keys whose history was already pulled back this process
_state: dict = {"running": False, "checked_at": None, "endpoints": {}, "scanners": [], "error": None}


# ── Config ────────────────────────────────────────────────────────────────────

class SecurityConfig(BaseModel):
    enabled: bool = True
    countries: list[str] = sa.DEFAULT_COUNTRIES
    webhook_url: str = ""
    min_severity: str = "medium"
    base_url: str = ""
    digest_enabled: bool = False
    digest_weekday: int = 0          # 0 = Monday
    digest_time: str = "12:00"       # HH:MM UTC
    uses_php: bool = False           # False: any .php request is a probe
    # Detailed intraday report ("Resumen diario"): every `report_every` min from start to end, local time
    report_enabled: bool = False
    report_start: str = "09:00"
    report_end: str = "18:00"
    report_every: int = 45
    report_days: list[int] = [0, 1, 2, 3, 4]
    report_tz: str = "America/Argentina/Buenos_Aires"
    report_webhook: str = ""         # empty = the alerts webhook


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
    if not 0 <= payload.digest_weekday <= 6 or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", payload.digest_time):
        raise HTTPException(422, "Día u hora del resumen inválidos (HH:MM UTC)")
    hm = r"([01]\d|2[0-3]):[0-5]\d"
    if not re.fullmatch(hm, payload.report_start) or not re.fullmatch(hm, payload.report_end) \
            or payload.report_end < payload.report_start:
        raise HTTPException(422, "Franja del resumen diario inválida (HH:MM, el fin después del inicio)")
    if not srep.MIN_EVERY <= payload.report_every <= srep.MAX_EVERY:
        raise HTTPException(422, f"El resumen diario va cada {srep.MIN_EVERY} a {srep.MAX_EVERY} minutos")
    payload.report_days = sorted({d for d in payload.report_days if 0 <= d <= 6})
    if payload.report_enabled and not payload.report_days:
        raise HTTPException(422, "Elegí al menos un día para el resumen diario")
    if payload.report_tz not in pytz.all_timezones_set:
        raise HTTPException(422, "Zona horaria inválida")
    payload.webhook_url = payload.webhook_url.strip()
    payload.report_webhook = payload.report_webhook.strip()
    for url in (payload.webhook_url, payload.report_webhook):
        if url and not url.startswith("https://chat.googleapis.com/"):
            raise HTTPException(422, "El webhook tiene que ser de Google Chat (https://chat.googleapis.com/…)")
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == CONFIG_KEY).first()
    if row:
        row.value = payload.model_dump_json()
    else:
        db.add(IntegrationConfig(key=CONFIG_KEY, value=payload.model_dump_json()))
    db.commit()
    from app.scheduler import rebuild_security_digest_job
    rebuild_security_digest_job(payload)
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


# ── Integrators and allowlist ─────────────────────────────────────────────────

def probe_ua(db: Session) -> str:
    """User-Agent of our own daily checks (Exposición). It carries a random per-install token so
    an attacker can't copy a fixed string to hide a scan behind the allowlist."""
    import secrets
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == "security_probe_token").first()
    if not row:
        row = IntegrationConfig(key="security_probe_token", value=secrets.token_hex(8))
        db.add(row)
        db.commit()
    return f"{PROBE_UA} ({row.value})"


def integrators_brief(db: Session) -> list[dict]:
    rows = db.query(Integrator).filter(Integrator.active.is_(True)).all()
    return [{"id": i.id, "name": i.name, "ips": [x.ip for x in i.ips], "patterns": [u.pattern for u in i.user_agents]}
            for i in rows]


def _allow_out(r: SecurityAllowRule) -> dict:
    return {"id": r.id, "type": r.type, "value": r.value, "endpoint_key": r.endpoint_key, "note": r.note,
            "expires_at": cf._iso(_as_utc(r.expires_at)) if r.expires_at else None, "created_by": r.created_by,
            "created_at": cf._iso(_as_utc(r.created_at))}


def allow_rules(db: Session) -> list[dict]:
    return [{"type": r.type, "value": r.value, "endpoint_key": r.endpoint_key,
             "expires_at": _as_utc(r.expires_at) if r.expires_at else None}
            for r in db.query(SecurityAllowRule).all()]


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


def backfill(db: Session, creds: dict, w: dict, history: dict[datetime, dict], now: datetime) -> int:
    """Pulls up to BACKFILL_HOURS of past hours that aren't stored, one day per query, newest
    first, stopping at the first day the plan refuses (that is where its retention ends).
    Runs once per endpoint and process. Returns the hours stored."""
    if w["key"] in _backfilled:
        return 0
    _backfilled.add(w["key"])
    top = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    stored = 0
    end = top
    zone = _zone_for(creds, w["host"])
    while end > top - timedelta(hours=sa.BACKFILL_HOURS - 24):
        start = end - timedelta(hours=24)
        if all(history.get(start + timedelta(hours=i), {}).get("complete") for i in range(24)):
            end = start
            continue
        d = cf._graphql(creds["api_token"], _HOURS_QUERY,
                        {"z": zone["id"], "f": es._filter(w["host"], w["path_prefix"] + "%", start, end)})
        if d.get("errors") or not d.get("data"):
            break
        _store_hours(db, w["key"], sa.compact_hours(d["data"]["viewer"]["zones"][0]), start, now, end)
        stored += 24
        end = start
    return stored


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


def fetch_scan(creds: dict, host: str, end: datetime, uses_php: bool = False) -> dict:
    zone = _zone_for(creds, host)
    f = {"datetime_geq": cf._iso(end - timedelta(minutes=WINDOW)), "datetime_lt": cf._iso(end),
         "clientRequestHTTPHost": host, "OR": [{"clientRequestPath_like": p} for p in sa.scanner_patterns(uses_php)]}
    d = cf._graphql(creds["api_token"], _SCAN_QUERY, {"z": zone["id"], "f": f})
    if d.get("errors") or not d.get("data"):
        raise RuntimeError(f"Cloudflare GraphQL: {json.dumps(d.get('errors'))[:300]}")
    rows = d["data"]["viewer"]["zones"][0]["rows"]
    mit = es.fetch_mitigation(creds["api_token"], zone["id"], f, 2000) if rows else None
    return sa.scanner_findings(rows, host, uses_php, mit)


# ── Blocked countries (whole host, what Cloudflare stopped) ──────────────────

_BLOCKED_DIMS = {"action": "edgeResponseStatus securityAction", "origin": "edgeResponseStatus originResponseStatus"}
_BLOCKED_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
 c: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientCountryName %(d)s}}
 u: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientCountryName userAgent %(d)s}}
 i: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientCountryName clientIP %(d)s}}
}}}"""
_BLOCKED_EMPTY = {"total": 0, "countries": {}, "actions": {}, "uas": {}, "ips": {}}
_blocked_backfilled: set[str] = set()
_blocked_mode: dict[str, str] = {}          # host → mode last used
_blocked_errors: dict[str, str] = {}        # host → last sync error


def fetch_blocked(creds: dict, host: str, start: datetime, end: datetime) -> dict[str, dict] | None:
    """What Cloudflare stopped on the whole host in [start, end), per hour. Only 403/429 at the edge
    are asked for (a block, a challenge or a rate limit answer with them), then `is_mitigated()` keeps
    the ones Cloudflare itself produced. None when the plan can't tell (same modes as mitigation)."""
    zone = _zone_for(creds, host)
    bad = es._mit_unsupported.setdefault(zone["id"], set())
    f = {"datetime_geq": cf._iso(start), "datetime_lt": cf._iso(end), "clientRequestHTTPHost": host,
         "edgeResponseStatus_in": sorted(es.EDGE_STOP_STATUSES)}
    for mode, dims in _BLOCKED_DIMS.items():
        if mode in bad:
            continue
        d = cf._graphql(creds["api_token"], _BLOCKED_QUERY % {"d": dims}, {"z": zone["id"], "f": f})
        if d.get("errors") or not d.get("data"):
            text = json.dumps(d.get("errors")).lower()
            if not any(w in text for w in es._PLAN_REFUSALS):
                raise RuntimeError(f"Cloudflare GraphQL: {text[:300]}")
            bad.add(mode)
            continue
        _blocked_mode[host] = mode
        return geo.compact_blocked(d["data"]["viewer"]["zones"][0], mode)
    return None


def sync_blocked(db: Session, creds: dict, host: str, now: datetime) -> None:
    """Stores the missing hours of the last day; once per process also pulls back up to 7 days, one
    day per query, stopping where the plan's retention ends."""
    key = geo.KEY_PREFIX + host
    hist = _history(db, key, now - timedelta(days=sa.BACKFILL_HOURS // 24 + 1))
    start = sa.hours_to_fetch({h: d["complete"] for h, d in hist.items()}, now)
    if start:
        try:
            hours = fetch_blocked(creds, host, start, now)
        except RuntimeError:
            hours = fetch_blocked(creds, host, max(start, now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)), now)
        if hours is None:
            return
        _store_hours(db, key, hours, start, now, empty=_BLOCKED_EMPTY)
    if host in _blocked_backfilled:
        return
    _blocked_backfilled.add(host)
    end = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    while end > now - timedelta(hours=sa.BACKFILL_HOURS):
        a = end - timedelta(hours=24)
        if all(hist.get(a + timedelta(hours=i), {}).get("complete") for i in range(24)):
            end = a
            continue
        try:
            hours = fetch_blocked(creds, host, a, end)
        except RuntimeError:
            break
        if hours is None:
            break
        _store_hours(db, key, hours, a, now, end, empty=_BLOCKED_EMPTY)
        end = a


# ── Checks ────────────────────────────────────────────────────────────────────

def _as_utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _history(db: Session, key: str, since: datetime) -> dict[datetime, dict]:
    rows = (db.query(SecurityEndpointHour)
            .filter(SecurityEndpointHour.endpoint_key == key, SecurityEndpointHour.hour >= since).all())
    return {_as_utc(r.hour): {**json.loads(r.data), "complete": r.complete} for r in rows}


def _store_hours(db: Session, key: str, hours: dict[str, dict], start: datetime, now: datetime,
                 end: datetime | None = None, empty: dict | None = None) -> None:
    """Upserts [start, end) (default: up to the current hour); hours with no rows are stored as 0."""
    existing = {_as_utc(r.hour): r for r in db.query(SecurityEndpointHour)
                .filter(SecurityEndpointHour.endpoint_key == key, SecurityEndpointHour.hour >= start).all()}
    h = start
    top = now.replace(minute=0, second=0, microsecond=0) if end is None else end - timedelta(hours=1)
    while h <= top:
        data = hours.get(cf._iso(h)) or empty or {"requests": 0, "countries": {}, "status": {}, "scripted": 0}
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
    was = json.loads(last.evidence or "{}") if last and last.status != "resolved" else {}
    anomaly = sa.keep_mitigated(anomaly, bool(was.get("mitigated")))
    decision = sa.merge_decision(existing, anomaly, now)
    # Was it alerted before and is Cloudflare stopping it only now? → one short "now stopped" message
    newly_stopped = (decision != "new" and anomaly.get("mitigated") and not was.get("mitigated")
                     and sa.should_notify(last.severity, cfg.min_severity))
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
        elif anomaly.get("mitigated"):        # Cloudflare is stopping it now: no longer an alarm
            last.severity = anomaly["severity"]
    db.commit()
    if (decision in ("new", "escalate") and cfg.webhook_url and not anomaly.get("mitigated")
            and sa.should_notify(anomaly["severity"], cfg.min_severity)):
        send_to_webhook(cfg.webhook_url, sa.chat_text(label, anomaly, decision == "escalate", cfg.base_url))
    elif newly_stopped and cfg.webhook_url:
        send_to_webhook(cfg.webhook_url, sa.stopped_text(label, anomaly, cfg.base_url))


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
        "mitigated": (live.get("mitigation") or {}).get("mitigated"),
        "mitigated_share": (live.get("mitigation") or {}).get("share"),
        "mitigated_actions": (live.get("mitigation") or {}).get("actions"),
        "mitigation_mode": (live.get("mitigation") or {}).get("mode"),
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
        integ = integrators_brief(db)
        allow = allow_rules(db) + [{"type": "ua", "value": probe_ua(db), "endpoint_key": None, "expires_at": None}]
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
                return {"host": host, **fetch_scan(creds, host, now, cfg.uses_php)}
            except Exception as e:
                return {"host": host, "error": str(e)[:300], "requests": 0, "ips": [], "anomaly": None}

        with ThreadPoolExecutor(max_workers=3) as pool:
            fetched = dict(zip([w["key"] for w in watched], pool.map(fetch, watched)))
            scans = list(pool.map(scan, hosts))

        for host in hosts:      # sequential: each one writes to the DB session
            try:
                sync_blocked(db, creds, host, now)
                _blocked_errors.pop(host, None)
            except Exception as e:
                _blocked_errors[host] = str(e)[:300]
                print(f"[security] blocked countries {host} failed: {e}")

        endpoints = {}
        for w in watched:
            r = fetched[w["key"]]
            if "hours" in r:
                _store_hours(db, w["key"], r["hours"], starts[w["key"]], now)
            if w["key"] not in _backfilled:
                try:
                    backfill(db, creds, w, histories[w["key"]], now)
                except Exception as e:
                    print(f"[security] backfill {w['key']} failed: {e}")
            histories[w["key"]] = _history(db, w["key"], since)
            expected = w.get("countries") or cfg.countries
            entry = {"checked_at": cf._iso(now), "error": r.get("error"), "hours_error": r.get("hours_error"),
                     "countries": expected, "anomalies": []}
            if "live" in r:
                rules = sa.active_allow(allow, now, w["key"])
                live = sa.apply_allow_to_live(r["live"], rules)
                base = sa.baseline({h: d for h, d in histories[w["key"]].items() if d["complete"]}, now)
                anomalies = sa.apply_allow_to_anomalies(
                    sa.detect(live, expected, base, w.get("kind") or "public", WINDOW, integ), rules)
                entry.update(live={**_live_summary(live, expected), "allowed_requests": live.get("allowed_requests", 0)},
                             baseline={k: v for k, v in base.items() if k != "uas_seen"}, anomalies=anomalies)
                if cfg.enabled:
                    for a in anomalies:
                        _record(db, cfg, w["key"], w.get("label") or w["url"], a, now)
            endpoints[w["key"]] = entry
        for s in scans:
            if s.get("anomaly"):
                kept = sa.apply_allow_to_anomalies([s["anomaly"]], sa.active_allow(allow, now, s["host"]))
                s["anomaly"] = kept[0] if kept else None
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
    all_open = db.query(SecurityIncident).filter(SecurityIncident.status != "resolved").all()
    shielded = [i for i in all_open if json.loads(i.evidence or "{}").get("mitigated")]
    open_rows = [i for i in all_open if i not in shielded]     # Cloudflare is already stopping the rest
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
        "shielded_incidents": len(shielded),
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
    return [{**_incident_out(i), "endpoint_label": sa.incident_label(i.endpoint_key, labels)}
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
    try:
        return posture.get_posture(creds["account_id"], creds["api_token"], _watched(db), cfg.countries,
                                   _integrator_ips(db), refresh)
    except Exception as e:
        raise HTTPException(502, f"Cloudflare: {str(e)[:200]}")


def _integrator_ips(db: Session) -> list[str]:
    return sorted({ip for i in integrators_brief(db) for ip in i["ips"]})


class ApplyRule(BaseModel):
    zone_id: str
    kind: str                 # geo | ratelimit
    threshold: int = 30       # rate limit: requests per 10 s per IP


@router.post("/posture/apply")
def apply_posture_rule(payload: ApplyRule, db: Session = Depends(get_db)):
    """Writes OUR rule into the zone (only rules described "[Deploy WM] …" are touched)."""
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "Cloudflare no está configurado")
    if payload.kind not in posture.PHASES:
        raise HTTPException(422, "Tipo de regla inválido")
    if not 2 <= payload.threshold <= 10000:
        raise HTTPException(422, "Umbral inválido")
    try:
        return posture.apply_rule(creds["account_id"], creds["api_token"], _watched(db), load_config(db).countries,
                                  _integrator_ips(db), payload.zone_id, payload.kind, payload.threshold)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Cloudflare: {str(e)[:400]}")


# ── Allowlist ─────────────────────────────────────────────────────────────────

class AllowIn(BaseModel):
    type: str
    value: str
    endpoint_key: str | None = None
    note: str | None = None
    days: int | None = None          # None = forever


@router.get("/allow")
def list_allow(db: Session = Depends(get_db)):
    return [_allow_out(r) for r in db.query(SecurityAllowRule).order_by(SecurityAllowRule.id.desc()).all()]


@router.post("/allow")
def add_allow(payload: AllowIn, db: Session = Depends(get_db), user=Depends(get_current_user)):
    if payload.type not in sa.ALLOW_TYPES:
        raise HTTPException(422, "Tipo inválido")
    value = payload.value.strip()
    if payload.type == "ip":
        from app.services.integrators import normalize_ip
        try:
            value = normalize_ip(value)
        except ValueError as e:
            raise HTTPException(422, str(e))
    elif payload.type == "ua" and len(value) < 4:
        raise HTTPException(422, "El fragmento de User-Agent tiene que tener al menos 4 caracteres")
    elif payload.type == "kind" and value not in sa.KIND_NAMES:
        raise HTTPException(422, "Tipo de anomalía inválido")
    if payload.days is not None and not 1 <= payload.days <= 365:
        raise HTTPException(422, "Duración inválida (1 a 365 días)")
    now = sa.now_utc()
    r = SecurityAllowRule(type=payload.type, value=value, endpoint_key=payload.endpoint_key or None,
                          note=(payload.note or "").strip() or None, created_at=now,
                          expires_at=now + timedelta(days=payload.days) if payload.days else None,
                          created_by=getattr(user, "email", None) or "api-key")
    db.add(r)
    db.commit()
    return _allow_out(r)


@router.delete("/allow/{rule_id}")
def delete_allow(rule_id: int, db: Session = Depends(get_db)):
    r = db.get(SecurityAllowRule, rule_id)
    if not r:
        raise HTTPException(404, "Regla no encontrada")
    db.delete(r)
    db.commit()
    return {"ok": True}


# ── Repeat offenders and weekly digest ────────────────────────────────────────

def _incident_dicts(db: Session, since: datetime) -> list[dict]:
    labels = {w["key"]: w.get("label") or w["url"] for w in _watched(db)}
    rows = db.query(SecurityIncident).filter(SecurityIncident.last_seen >= since).all()
    return [{**_incident_out(i), "last_seen": _as_utc(i.last_seen),
             "endpoint_label": sa.incident_label(i.endpoint_key, labels)} for i in rows]


@router.get("/geo")
def blocked_countries(days: int = 7, db: Session = Depends(get_db)):
    """Top countries Cloudflare blocked on the watched hosts, new ones, risers and country hops."""
    days = max(1, min(days, 30))
    now = sa.now_utc()
    hosts = sorted({w["host"] for w in _watched(db)})
    since = now - timedelta(days=max(2 * days, 8))
    per_host = {h: {k: d for k, d in _history(db, geo.KEY_PREFIX + h, since).items()} for h in hosts}
    out = geo.summary(geo.merge_hosts(per_host), now, days)
    stored = [min(v) for v in per_host.values() if v]
    out["hosts"] = [{"host": h, "blocked": sum(d.get("total") or 0 for k, d in per_host[h].items() if k >= now - timedelta(days=days)),
                     "mode": _blocked_mode.get(h), "error": _blocked_errors.get(h)} for h in hosts]
    out["since"] = cf._iso(min(stored)) if stored else None
    out["days"] = days
    return out


@router.get("/offenders")
def offenders(days: int = 30, db: Session = Depends(get_db)):
    days = max(1, min(days, 90))
    out = sa.repeat_offenders(_incident_dicts(db, sa.now_utc() - timedelta(days=days)))
    allowed = {r["value"] for r in allow_rules(db) if r["type"] == "ip"}
    integ = {ip: i["name"] for i in integrators_brief(db) for ip in i["ips"]}
    return [{**o, "first_seen": cf._iso(o["first_seen"]), "last_seen": cf._iso(o["last_seen"]),
             "allowed": o["ip"] in allowed, "integrator": integ.get(o["ip"])} for o in out[:200]]


def build_digest(db: Session) -> str:
    cfg = load_config(db)
    week = _incident_dicts(db, sa.now_utc() - timedelta(days=7))
    offenders_ = sa.repeat_offenders(week)
    open_now = db.query(SecurityIncident).filter(SecurityIncident.status == "open").count()
    zones: list[dict] = []
    creds = get_cf_creds(db)
    if creds:
        try:
            zones = posture.get_posture(creds["account_id"], creds["api_token"], _watched(db), cfg.countries, _integrator_ips(db))
        except Exception as e:
            print(f"[security] digest posture failed: {e}")
    return sa.digest_text(week, offenders_, zones, open_now, cfg.base_url)


def digest_job() -> None:
    db = SessionLocal()
    try:
        cfg = load_config(db)
        if cfg.digest_enabled and cfg.webhook_url:
            send_to_webhook(cfg.webhook_url, build_digest(db))
    except Exception as e:
        print(f"[security] digest failed: {e}")
    finally:
        db.close()


@router.get("/digest/preview")
def digest_preview(db: Session = Depends(get_db)):
    return {"text": build_digest(db)}


@router.post("/digest/test")
def digest_test(db: Session = Depends(get_db)):
    cfg = load_config(db)
    if not cfg.webhook_url:
        raise HTTPException(400, "Configurá primero el webhook de Google Chat")
    if not send_to_webhook(cfg.webhook_url, build_digest(db)):
        raise HTTPException(502, "Google Chat rechazó el mensaje")
    return {"ok": True}


# ── Detailed intraday report ("Resumen diario") ───────────────────────────────

REPORT_STATE_KEY = "security_report_state"


def build_report(db: Session, slot_local: datetime | None = None) -> str:
    cfg = load_config(db)
    tz = pytz.timezone(cfg.report_tz)
    now_local = slot_local or datetime.now(timezone.utc).astimezone(tz)
    since_local = srep.period_start(now_local.replace(second=0, microsecond=0), cfg.report_start, cfg.report_end,
                                    cfg.report_every, cfg.report_days or list(range(7)))
    since = since_local.astimezone(timezone.utc)
    day_start = tz.localize(datetime(now_local.year, now_local.month, now_local.day)).astimezone(timezone.utc)
    now = sa.now_utc()

    watched = _watched(db)
    labels = {w["key"]: w.get("label") or w["url"] for w in watched}
    rows = db.query(SecurityIncident).filter(
        (SecurityIncident.last_seen >= since) | (SecurityIncident.status != "resolved")).all()
    incidents = [{"id": i.id, "endpoint_key": i.endpoint_key, "endpoint_label": sa.incident_label(i.endpoint_key, labels),
                  "kind": i.kind, "severity": i.severity, "title": i.title, "status": i.status, "hits": i.hits,
                  "first_seen": _as_utc(i.first_seen), "last_seen": _as_utc(i.last_seen),
                  "resolved_at": _as_utc(i.resolved_at) if i.resolved_at else None,
                  "evidence": json.loads(i.evidence or "{}")} for i in rows]
    offenders_ = sa.repeat_offenders([i for i in incidents if i["last_seen"] >= day_start])

    endpoints = []
    for w in watched:
        st = _state["endpoints"].get(w["key"]) or {}
        expected = w.get("countries") or cfg.countries
        hist = _history(db, w["key"], day_start - timedelta(days=8))
        endpoints.append({"label": labels[w["key"]], "error": st.get("error"), "live": st.get("live"),
                          "anomalies": st.get("anomalies") or [],
                          "today": srep.day_so_far(hist, day_start, now, expected) if hist else None})

    def kv(key: str, default):
        row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
        try:
            return json.loads(row.value) if row else default
        except Exception:
            return default
    exposure = kv("security_exposure_state", {})
    exposure["dns_recent"] = [l for l in kv("security_dns_log", []) if str(l.get("at", "")) >= since.isoformat()]

    checked = _state.get("checked_at")
    checked_local = datetime.fromisoformat(checked.replace("Z", "+00:00")).astimezone(tz) if checked else None
    return srep.report_text(now_local=now_local, since_local=since_local, every=cfg.report_every, incidents=incidents,
                            endpoints=endpoints, scanners=_state.get("scanners") or [], exposure=exposure,
                            offenders=offenders_, checked_at_local=checked_local, check_error=_state.get("error"),
                            base_url=cfg.base_url)


def report_job() -> None:
    """Ticks every minute; sends when a slot of the configured window comes up."""
    db = SessionLocal()
    try:
        cfg = load_config(db)
        url = cfg.report_webhook or cfg.webhook_url
        if not cfg.report_enabled or not url:
            return
        now_local = datetime.now(timezone.utc).astimezone(pytz.timezone(cfg.report_tz))
        row = db.query(IntegrationConfig).filter(IntegrationConfig.key == REPORT_STATE_KEY).first()
        state = json.loads(row.value) if row else {}
        slot = srep.due_slot(now_local, cfg.report_start, cfg.report_end, cfg.report_every, cfg.report_days, state.get("last_slot"))
        if not slot:
            return
        # Mark it first: a slow or failing send must not repeat every minute
        state.update(last_slot=slot, sent_at=sa.now_utc().isoformat())
        if row:
            row.value = json.dumps(state)
        else:
            db.add(IntegrationConfig(key=REPORT_STATE_KEY, value=json.dumps(state)))
        db.commit()
        slot_local = pytz.timezone(cfg.report_tz).localize(datetime.strptime(slot, "%Y-%m-%d %H:%M"))
        ok = send_to_webhook(url, build_report(db, slot_local))
        state["ok"] = bool(ok)
        row = db.query(IntegrationConfig).filter(IntegrationConfig.key == REPORT_STATE_KEY).first()
        row.value = json.dumps(state)
        db.commit()
    except Exception as e:
        print(f"[security] daily report failed: {e}")
    finally:
        db.close()


@router.get("/report/preview")
def report_preview(db: Session = Depends(get_db)):
    cfg = load_config(db)
    tz = pytz.timezone(cfg.report_tz)
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == REPORT_STATE_KEY).first()
    return {"text": build_report(db), "slots": srep.report_slots(cfg.report_start, cfg.report_end, cfg.report_every),
            "now_local": datetime.now(timezone.utc).astimezone(tz).strftime("%H:%M"),
            "last": json.loads(row.value) if row else None}


@router.post("/report/test")
def report_test(db: Session = Depends(get_db)):
    cfg = load_config(db)
    url = cfg.report_webhook or cfg.webhook_url
    if not url:
        raise HTTPException(400, "Configurá primero un webhook de Google Chat")
    if not send_to_webhook(url, build_report(db)):
        raise HTTPException(502, "Google Chat rechazó el mensaje")
    return {"ok": True}
