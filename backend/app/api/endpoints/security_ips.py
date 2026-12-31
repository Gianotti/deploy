"""/security → IPs: every IP seen on the watched hosts, per UTC hour, with our verdict.

The scheduler job `ip_sync` (`sync()`, every 10 min) asks Cloudflare, per watched host, for the
current and the previous UTC hour grouped by IP (requests, 4xx/5xx, paths, User-Agents, peak
req/min, scanner paths, what Cloudflare stopped), scores each (hour, IP) with the pure
services/security_ips.py and upserts the top IPs by requests plus every IP with a signal into
`security_ip_hours` (kept KEEP_DAYS). New high-severity attackers that Cloudflare isn't stopping
go to the security_config Chat webhook, once per IP every NOTIFY_AGAIN (state in IntegrationConfig
`security_ip_notified`). Lists residential IPs: admin only, never under /public.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.endpoints.cloudflare import _watched, get_cf_creds
from app.api.endpoints.security import _as_utc, _zone_for, allow_rules, integrators_brief, load_config, probe_ua
from app.db.base import SessionLocal, get_db
from app.models.integration_config import IntegrationConfig
from app.models.security import SecurityIpHour as IH
from app.services import cloudflare_service as cf
from app.services import endpoint_security as es
from app.services import security_anomalies as sa
from app.services import security_firewall as fw
from app.services import security_ips as si
from app.services.google_chat import send_to_webhook

router = APIRouter(prefix="/security/ips", tags=["security"], dependencies=[Depends(require_admin)])

KEEP_DAYS = 35
NOTIFIED_KEY = "security_ip_notified"
HOURS = (1, 6, 24, 72, 168)
MAX_ROWS = 1000

_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!,$fe:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!,$fs:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
 ips: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientIP clientCountryName}}
 status: httpRequestsAdaptiveGroups(limit:10000,orderBy:[count_DESC],filter:$fe){count dimensions{datetimeHour clientIP edgeResponseStatus}}
 paths: httpRequestsAdaptiveGroups(limit:10000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientIP clientRequestPath}}
 uas: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientIP userAgent}}
 minutes: httpRequestsAdaptiveGroups(limit:10000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeMinute clientIP}}
 scan: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$fs){count dimensions{datetimeHour clientIP clientRequestPath clientCountryName}}
}}}"""
_MIT_DIMS = {"action": "datetimeHour clientIP edgeResponseStatus securityAction",
             "origin": "datetimeHour clientIP edgeResponseStatus originResponseStatus"}
_MIT_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
 rows: httpRequestsAdaptiveGroups(limit:10000,orderBy:[count_DESC],filter:$f){count dimensions{%s}}
}}}"""

_lock = threading.Lock()
_state: dict = {"running": False, "synced_at": None, "hosts": {}, "error": None}


# ── Cloudflare (no DB) ────────────────────────────────────────────────────────

def _mitigation(token: str, zone_id: str, f: dict) -> tuple[list[dict], str | None]:
    bad = es._mit_unsupported.setdefault(zone_id, set())
    fm = {**f, "edgeResponseStatus_in": sorted(es.EDGE_STOP_STATUSES)}
    for mode, dims in _MIT_DIMS.items():
        if mode in bad:
            continue
        try:
            d = cf._graphql(token, _MIT_QUERY % dims, {"z": zone_id, "f": fm})
        except Exception:
            return [], None
        if d.get("errors") or not d.get("data"):
            if any(w in json.dumps(d.get("errors")).lower() for w in es._PLAN_REFUSALS):
                bad.add(mode)
                continue
            return [], None
        return d["data"]["viewer"]["zones"][0]["rows"], mode
    return [], None


def fetch_host(creds: dict, host: str, start: datetime, end: datetime, uses_php: bool) -> dict:
    zone = _zone_for(creds, host)
    f = {"datetime_geq": cf._iso(start), "datetime_lt": cf._iso(end), "clientRequestHTTPHost": host}
    fe = {**f, "edgeResponseStatus_geq": 400}
    fs = {**f, "OR": [{"clientRequestPath_like": p} for p in sa.scanner_patterns(uses_php)]}
    d = cf._graphql(creds["api_token"], _QUERY, {"z": zone["id"], "f": f, "fe": fe, "fs": fs})
    if d.get("errors") or not d.get("data"):
        raise RuntimeError(f"Cloudflare GraphQL: {json.dumps(d.get('errors'))[:300]}")
    z = d["data"]["viewer"]["zones"][0]
    mit, mode = _mitigation(creds["api_token"], zone["id"], f)
    return {"aggs": si.collect(z, mit, mode, uses_php), "mode": mode,
            "truncated": any(len(z.get(k) or []) >= 5000 for k in ("ips", "uas"))}


# ── Sync ──────────────────────────────────────────────────────────────────────

def _get_json(db: Session, key: str) -> dict:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
    try:
        return json.loads(row.value) if row else {}
    except ValueError:
        return {}


def _set_json(db: Session, key: str, value: dict) -> None:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
    if row:
        row.value = json.dumps(value)
    else:
        db.add(IntegrationConfig(key=key, value=json.dumps(value)))
    db.commit()


def _store(db: Session, host: str, rows: list[dict], now: datetime) -> None:
    for r in rows:
        vals = {"ip": r["ip"], "host": host, "hour": datetime.fromisoformat(r["hour"].replace("Z", "+00:00")),
                "country": (r["country"] or "")[:8], "requests": r["requests"], "e4xx": r["e4xx"], "e5xx": r["e5xx"],
                "mitigated": r["mitigated"], "peak_rpm": r["peak_rpm"], "ua": r["ua"], "paths": json.dumps(r["paths"]),
                "score": r["score"], "verdict": r["verdict"], "severity": r["severity"], "types": json.dumps(r["types"]),
                "signals": json.dumps(r["signals"], ensure_ascii=False), "updated_at": now}
        stmt = pg_insert(IH).values(**vals)
        db.execute(stmt.on_conflict_do_update(constraint="uq_security_ip_hours_ip_host_hour",
                                              set_={k: v for k, v in vals.items() if k not in ("ip", "host", "hour")}))
    db.commit()


def dead_urls(db: Session) -> dict[str, list[dict]]:
    """Old URLs of /security → Redirects (paused ones too: nobody legit should call them), by host."""
    out: dict[str, list[dict]] = {}
    for r in _get_json(db, "security_redirects") or []:
        out.setdefault(r["host"], []).append({"id": r["id"], "path": r["path"], "match": r["match"]})
    return out


def sync() -> dict:
    if not _lock.acquire(blocking=False):
        return _state
    _state["running"] = True
    db = SessionLocal()
    try:
        creds = get_cf_creds(db)
        cfg = load_config(db)
        watched = _watched(db)
        if not creds or not watched:
            _state.update(error=None if creds else "Cloudflare no está configurado", hosts={})
            return _state
        now = sa.now_utc().replace(second=0, microsecond=0)
        start = now.replace(minute=0) - timedelta(hours=1)
        integ = integrators_brief(db)
        allow = allow_rules(db)
        probe = probe_ua(db)
        dead = dead_urls(db)
        by_host: dict[str, list[dict]] = {}
        for w in watched:
            by_host.setdefault(w["host"], []).append(w)
        fresh: list[dict] = []
        for host, ws in sorted(by_host.items()):
            st = _state["hosts"].setdefault(host, {})
            try:
                res = fetch_host(creds, host, start, now, cfg.uses_php)
            except Exception as e:
                st.update(error=str(e)[:300], synced_at=cf._iso(now))
                print(f"[ips] {host}: {e}")
                continue
            countries = sorted({c for w in ws for c in (w.get("countries") or cfg.countries)})
            ctx = {"endpoints": [{"path_prefix": w["path_prefix"], "kind": w.get("kind") or "public"} for w in ws],
                   "countries": countries, "integrators": integ,
                   "allow": [r for r in sa.active_allow(allow, now, host) if r["type"] in ("ip", "ua")]
                   + [r for w in ws for r in sa.active_allow(allow, now, w["key"]) if r["type"] in ("ip", "ua") and r.get("endpoint_key")],
                   "probe_ua": probe, "dead": dead.get(host, [])}
            rows = si.keep([si.assess(a, ctx) for a in res["aggs"].values()])
            try:
                _store(db, host, rows, now)
            except Exception as e:
                db.rollback()
                st.update(error=str(e)[:300], synced_at=cf._iso(now))
                print(f"[ips] store {host}: {e}")
                continue
            fresh += [{**r, "host": host} for r in rows]
            st.update(error=None, synced_at=cf._iso(now), ips=len(rows), mode=res["mode"], truncated=res["truncated"])
        db.query(IH).filter(IH.hour < now - timedelta(days=KEEP_DAYS)).delete()
        db.commit()
        if cfg.enabled and cfg.webhook_url:
            notified = si.prune_notified(_get_json(db, NOTIFIED_KEY), now)
            new = si.to_notify(fresh, notified, now)
            if new:
                for r in new:
                    notified[r["ip"]] = cf._iso(now)
                _set_json(db, NOTIFIED_KEY, notified)      # marked before sending: a failed send never repeats
                try:
                    send_to_webhook(cfg.webhook_url, si.chat_text(new, cfg.base_url))
                except Exception as e:
                    print(f"[ips] chat: {e}")
            else:
                _set_json(db, NOTIFIED_KEY, notified)
        _state.update(synced_at=cf._iso(now), error=None)
        return _state
    except Exception as e:
        db.rollback()
        _state["error"] = str(e)[:300]
        print(f"[ips] sync failed: {e}")
        return _state
    finally:
        _state["running"] = False
        db.close()
        _lock.release()


def sync_job() -> None:
    db = SessionLocal()
    try:
        enabled = load_config(db).enabled
    finally:
        db.close()
    if enabled:
        sync()


# ── Read ──────────────────────────────────────────────────────────────────────

def _out(r: IH) -> dict:
    return {"ip": r.ip, "host": r.host, "hour": cf._iso(_as_utc(r.hour)), "country": r.country, "requests": r.requests,
            "e4xx": r.e4xx, "e5xx": r.e5xx, "mitigated": r.mitigated, "peak_rpm": r.peak_rpm, "ua": r.ua,
            "paths": json.loads(r.paths or "[]"), "score": r.score, "verdict": r.verdict, "severity": r.severity,
            "types": json.loads(r.types or "[]"), "signals": json.loads(r.signals or "[]"),
            "stopped": bool(r.requests) and r.mitigated / r.requests >= si.MITIGATED_SHARE}


@router.get("")
def list_ips(hours: int = 24, host: str = "", verdict: str = "ataque,sospechoso", q: str = "", view: str = "ip",
             db: Session = Depends(get_db)):
    hours = hours if hours in HOURS else 24
    since = sa.now_utc() - timedelta(hours=hours)
    verdicts = [v for v in verdict.split(",") if v in si.VERDICTS]
    base = db.query(IH).filter(IH.hour >= since)
    if host:
        base = base.filter(IH.host == host)
    if q.strip():
        like = f"%{q.strip()}%"
        base = base.filter(IH.ip.ilike(like) | IH.ua.ilike(like))
    counts = {v: base.filter(IH.verdict == v).with_entities(func.count(func.distinct(IH.ip))).scalar() or 0
              for v in si.VERDICTS}
    hosts = sorted(h for (h,) in db.query(IH.host).filter(IH.hour >= since).distinct().all())

    if view == "hour":
        qh = base.filter(IH.verdict.in_(verdicts)) if verdicts else base
        rows = [_out(r) for r in qh.order_by(IH.hour.desc(), IH.score.desc(), IH.requests.desc()).limit(MAX_ROWS).all()]
        return {"hours": hours, "view": "hour", "counts": counts, "hosts": hosts, "rows": rows,
                "truncated": len(rows) >= MAX_ROWS, "state": _state}

    if verdicts:
        cand = [ip for (ip,) in base.filter(IH.verdict.in_(verdicts)).with_entities(IH.ip).distinct().all()]
        rows = []
        for i in range(0, len(cand), 500):
            rows += base.filter(IH.ip.in_(cand[i:i + 500])).all()
    else:
        rows = base.order_by(IH.score.desc()).limit(50000).all()
    ips = si.rollup([_out(r) for r in rows])
    if verdicts:
        ips = [e for e in ips if e["verdict"] in verdicts]
    attackers = [e["ip"] for e in ips if e["verdict"] == "ataque" and not e["stopped"]]
    return {"hours": hours, "view": "ip", "counts": counts, "hosts": hosts, "ips": ips[:MAX_ROWS],
            "truncated": len(ips) > MAX_ROWS, "block": fw.block_expression(attackers), "state": _state}


@router.post("/sync", status_code=202)
def sync_now():
    if not _state["running"]:
        threading.Thread(target=sync, daemon=True).start()
    return {"running": True}
