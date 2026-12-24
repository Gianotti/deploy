"""/security → Firewall / WAF: Cloudflare's firewall log stored in our DB, plus statistics.

The scheduler job `firewall_sync` (`sync()`, every 10 min) walks every zone of the watched hosts
(zone-wide, every host) from the cursor stored in IntegrationConfig `security_fw_state`:
- mode `firewall`: `firewallEventsAdaptive`, one row per event, pages of FW_PAGE ordered by time;
- when the plan refuses that dataset: what Cloudflare itself stopped (edge 403/429) from
  `httpRequestsAdaptiveGroups`, grouped per 5 minutes, in the same modes as mitigation
  (`securityAction` or edge without origin).
The first run of a zone reaches back as far as the plan allows (FIRST_LOOKBACK, then shorter).
Rows are kept KEEP_DAYS. Lists residential IPs: admin only, never under /public.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import Integer, func, or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.endpoints.cloudflare import _watched, get_cf_creds
from app.api.endpoints.security import _as_utc, _zone_for, allow_rules, integrators_brief
from app.db.base import SessionLocal, get_db
from app.models.integration_config import IntegrationConfig
from app.models.security import SecurityFirewallEvent as FE
from app.services import cloudflare_service as cf
from app.services import endpoint_security as es
from app.services import security_anomalies as sa
from app.services import security_firewall as fw

router = APIRouter(prefix="/security/firewall", tags=["security"], dependencies=[Depends(require_admin)])

STATE_KEY = "security_fw_state"
KEEP_DAYS = 35
FW_PAGE = 10000
MAX_PAGES = 6                      # per zone and run; the rest continues on the next run
REQ_LIMIT = 10000
REQ_CHUNK = timedelta(hours=6)
FIRST_LOOKBACK = (timedelta(days=7), timedelta(days=3), timedelta(hours=24), timedelta(hours=3))
FW_LAG = timedelta(minutes=2)
REQ_LAG = timedelta(minutes=10)

_FW_QUERY = """query($z:String!,$f:ZoneFirewallEventsAdaptiveFilter_InputObject!,$n:uint64!){viewer{zones(filter:{zoneTag:$z}){
 events: firewallEventsAdaptive(limit:$n,orderBy:[datetime_ASC],filter:$f){%s}
}}}"""
_REQ_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!,$n:uint64!){viewer{zones(filter:{zoneTag:$z}){
 rows: httpRequestsAdaptiveGroups(limit:$n,orderBy:[count_DESC],filter:$f){count dimensions{
  datetimeFiveMinutes clientIP clientCountryName clientRequestHTTPHost clientRequestHTTPMethodName clientRequestPath
  userAgent edgeResponseStatus %s}}
}}}"""

_lock = threading.Lock()
_running = {"value": False}


# ── State ─────────────────────────────────────────────────────────────────────

def _get_state(db: Session) -> dict:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == STATE_KEY).first()
    try:
        return json.loads(row.value) if row else {}
    except Exception:
        return {}


def _save_state(db: Session, state: dict) -> None:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == STATE_KEY).first()
    text = json.dumps(state, default=str)
    if row:
        row.value = text
    else:
        db.add(IntegrationConfig(key=STATE_KEY, value=text))
    db.commit()


_RETENTION = ("older than", "time range", "retention", "too far", "lookback")


def _refused(d: dict) -> bool:
    """The plan doesn't expose this dataset/field (permanent), as opposed to a range beyond its
    retention or a transient error (both raise, so the range is retried smaller or later)."""
    text = json.dumps(d.get("errors")).lower()
    return not any(w in text for w in _RETENTION) and any(w in text for w in es._PLAN_REFUSALS + ("access",))


def _store(db: Session, events: list[dict]) -> int:
    events = fw.dedupe([e for e in events if e["ip"]])
    for i in range(0, len(events), 1000):
        chunk = events[i:i + 1000]
        stmt = pg_insert(FE).values(chunk)
        db.execute(stmt.on_conflict_do_update(index_elements=["fingerprint"], set_={"count": stmt.excluded.count}))
    db.commit()
    return len(events)


# ── Sync ──────────────────────────────────────────────────────────────────────

def _sync_firewall(db: Session, token: str, zone: dict, st: dict, start: datetime, end: datetime) -> bool | None:
    """True = range done, False = more pages left, None = plan refuses firewall events."""
    fields = fw.FW_FIELDS_NO_ASN if st.get("no_asn") else fw.FW_FIELDS
    for _ in range(MAX_PAGES):
        f = {"datetime_geq": cf._iso(start), "datetime_lt": cf._iso(end)}
        d = cf._graphql(token, _FW_QUERY % fields, {"z": zone["id"], "f": f, "n": FW_PAGE})
        if d.get("errors") or not d.get("data"):
            text = json.dumps(d.get("errors")).lower()
            if not st.get("no_asn") and "asn" in text and _refused(d):
                st["no_asn"] = True           # Free plans don't expose ASN on firewall events
                fields = fw.FW_FIELDS_NO_ASN
                continue
            if _refused(d):
                return None
            raise RuntimeError(f"Cloudflare GraphQL: {text[:300]}")
        rows = d["data"]["viewer"]["zones"][0]["events"]
        st["stored"] = st.get("stored", 0) + _store(db, fw.from_firewall(rows, zone["name"]))
        start, done = fw.next_cursor(rows, start, end, FW_PAGE)
        st["cursor"] = cf._iso(start)
        if done:
            return True
    return False


def _sync_requests(db: Session, token: str, zone: dict, st: dict, start: datetime, end: datetime) -> bool | None:
    bad = es._mit_unsupported.setdefault(zone["id"], set())
    a = start
    while a < end:
        b = min(end, a + REQ_CHUNK)
        f = {"datetime_geq": cf._iso(a), "datetime_lt": cf._iso(b), "edgeResponseStatus_in": sorted(es.EDGE_STOP_STATUSES)}
        for mode, dims in fw.REQ_DIMS.items():
            if mode in bad:
                continue
            d = cf._graphql(token, _REQ_QUERY % dims, {"z": zone["id"], "f": f, "n": REQ_LIMIT})
            if d.get("errors") or not d.get("data"):
                if _refused(d):
                    bad.add(mode)
                    continue
                raise RuntimeError(f"Cloudflare GraphQL: {json.dumps(d.get('errors'))[:300]}")
            st["mode"] = mode
            rows = d["data"]["viewer"]["zones"][0]["rows"]
            st["stored"] = st.get("stored", 0) + _store(db, fw.from_requests(rows, zone["name"], mode))
            st["truncated"] = len(rows) >= REQ_LIMIT
            break
        else:
            return None
        a = b
        st["cursor"] = cf._iso(a)
    return True


def _sync_zone(db: Session, token: str, zone: dict, st: dict, now: datetime) -> None:
    for attempt, back in enumerate(FIRST_LOOKBACK if not st.get("cursor") else (None,)):
        if st.get("fw_refused"):
            end = now.replace(second=0, microsecond=0) - REQ_LAG
            end = end.replace(minute=end.minute - end.minute % 5)
            fn = _sync_requests
        else:
            end, fn = now.replace(microsecond=0) - FW_LAG, _sync_firewall
        start = _parse(st["cursor"]) if st.get("cursor") else end - back
        if start >= end:
            return
        try:
            res = fn(db, token, zone, st, start, end)
        except RuntimeError:
            if back is not None and attempt < len(FIRST_LOOKBACK) - 1:
                continue            # first run: the plan's retention may be shorter, try a smaller range
            raise
        if res is None:
            if fn is _sync_firewall:
                st["fw_refused"] = True
                st["mode"] = None
                return _sync_zone(db, token, zone, st, now)
            st["mode"] = None
            st["error"] = "El plan no permite saber qué frenó Cloudflare"
            return
        if fn is _sync_firewall:
            st["mode"] = "firewall"
        if res is True:
            st["cursor"] = cf._iso(end)
        return


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _zones(db: Session, creds: dict) -> list[dict]:
    seen: dict[str, dict] = {}
    for w in _watched(db):
        try:
            z = _zone_for(creds, w["host"])
            seen[z["id"]] = z
        except Exception as e:
            print(f"[firewall] zone for {w['host']}: {e}")
    return list(seen.values())


def sync() -> dict:
    if not _lock.acquire(blocking=False):
        return {"running": True}
    _running["value"] = True
    db = SessionLocal()
    try:
        creds = get_cf_creds(db)
        state = _get_state(db)
        if not creds:
            return state
        now = sa.now_utc()
        zones = state.setdefault("zones", {})
        for z in _zones(db, creds):
            st = zones.setdefault(z["id"], {})
            st["name"] = z["name"]
            st.pop("error", None)
            try:
                _sync_zone(db, creds["api_token"], z, st, now)
            except Exception as e:
                db.rollback()
                st["error"] = str(e)[:300]
                print(f"[firewall] {z['name']}: {e}")
            st["synced_at"] = cf._iso(now)
            _save_state(db, state)
        db.query(FE).filter(FE.occurred_at < now - timedelta(days=KEEP_DAYS)).delete()
        db.commit()
        state["synced_at"] = cf._iso(now)
        _save_state(db, state)
        return state
    finally:
        _running["value"] = False
        db.close()
        _lock.release()


def sync_job() -> None:
    try:
        sync()
    except Exception as e:
        print(f"[firewall] sync failed: {e}")


# ── Queries ───────────────────────────────────────────────────────────────────

def _filters(q, since: datetime, ip: str = "", action: str = "", source: str = "", host: str = "",
             rule: str = "", country: str = "", text: str = "", stopped: bool | None = None):
    q = q.filter(FE.occurred_at >= since)
    if ip:
        q = q.filter(FE.ip == ip.strip())
    if action:
        q = q.filter(FE.action == action)
    if source:
        q = q.filter(FE.source == source)
    if host:
        q = q.filter(FE.host == host)
    if rule:
        q = q.filter(FE.rule == rule)
    if country:
        q = q.filter(FE.country == country.upper())
    if stopped is not None:
        q = q.filter(FE.stopped.is_(stopped))
    if text:
        like = f"%{text.strip()}%"
        q = q.filter(or_(FE.path.ilike(like), FE.ua.ilike(like), FE.rule.ilike(like), FE.asn_name.ilike(like)))
    return q


@router.get("")
def stats(days: int = 7, host: str = "", db: Session = Depends(get_db)):
    days = max(1, min(days, KEEP_DAYS))
    now = sa.now_utc()
    since = now - timedelta(days=days)
    hour = func.date_trunc("hour", FE.occurred_at)
    stopped_sum = func.sum(func.cast(FE.stopped, Integer) * FE.count)
    ip_hours = [{"ip": ip, "hour": _as_utc(h), "events": int(n), "stopped": int(s or 0)} for ip, h, n, s in
                _filters(db.query(FE.ip, hour, func.sum(FE.count), stopped_sum), since, host=host).group_by(FE.ip, hour).all()]
    dims = [{"ip": ip, "action": a, "source": s, "rule": r, "country": c, "asn_name": an, "host": h, "events": int(n), "stopped": int(st or 0)}
            for ip, a, s, r, c, an, h, n, st in
            _filters(db.query(FE.ip, FE.action, FE.source, FE.rule, FE.country, FE.asn_name, FE.host, func.sum(FE.count), stopped_sum),
                     since, host=host).group_by(FE.ip, FE.action, FE.source, FE.rule, FE.country, FE.asn_name, FE.host).all()]
    integ = {ip: i["name"] for i in integrators_brief(db) for ip in i["ips"]}
    allowed = {r["value"] for r in allow_rules(db) if r["type"] == "ip"}
    out = fw.summarize(ip_hours, dims, now, days, integ, allowed)

    def top(col, n=15):
        return [{"key": k, "events": int(c)} for k, c in
                _filters(db.query(col, func.sum(FE.count)), since, host=host, stopped=True)
                .group_by(col).order_by(func.sum(FE.count).desc()).limit(n).all() if k]
    out["paths"], out["uas"] = top(FE.path), top(FE.ua)
    state = _get_state(db)
    first = db.query(func.min(FE.occurred_at)).scalar()
    out["since"] = cf._iso(_as_utc(first)) if first else None
    out["zones"] = [{"id": k, **v} for k, v in (state.get("zones") or {}).items()]
    out["synced_at"] = state.get("synced_at")
    out["running"] = _running["value"]
    out["configured"] = bool(get_cf_creds(db))
    out["host_options"] = [h for (h,) in db.query(FE.host).filter(FE.occurred_at >= since).distinct().limit(100).all() if h]
    return out


@router.get("/events")
def events(days: int = 7, ip: str = "", action: str = "", source: str = "", host: str = "", rule: str = "",
           country: str = "", q: str = "", only_stopped: bool = False, limit: int = 100, offset: int = 0,
           db: Session = Depends(get_db)):
    days = max(1, min(days, KEEP_DAYS))
    limit = max(1, min(limit, 1000))
    base = _filters(db.query(FE), sa.now_utc() - timedelta(days=days), ip, action, source, host, rule, country, q,
                    True if only_stopped else None)
    total = base.with_entities(func.coalesce(func.sum(FE.count), 0)).scalar()
    rows = base.order_by(FE.occurred_at.desc(), FE.id.desc()).offset(max(0, offset)).limit(limit).all()
    integ = {ip_: i["name"] for i in integrators_brief(db) for ip_ in i["ips"]}
    return {"total": int(total or 0), "rows": [{
        "at": cf._iso(_as_utc(r.occurred_at)), "ip": r.ip, "country": r.country, "asn": r.asn, "asn_name": r.asn_name,
        "action": r.action, "action_label": fw.action_label(r.action), "source": r.source,
        "source_label": fw.source_label(r.source), "rule": r.rule, "rule_id": r.rule_id, "host": r.host,
        "method": r.method, "path": r.path, "ua": r.ua, "count": r.count, "stopped": r.stopped, "origin": r.origin,
        "ray": r.fingerprint.split("|")[1] if r.origin == "firewall" else None, "integrator": integ.get(r.ip),
    } for r in rows]}


@router.post("/sync", status_code=202)
def sync_now():
    if not _running["value"]:
        threading.Thread(target=sync_job, daemon=True).start()
    return {"running": True}
