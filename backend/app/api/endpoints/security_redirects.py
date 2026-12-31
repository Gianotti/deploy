"""Security redirects (/security → Redirects), admin only.

Old URLs that still get hit (e.g. `/payments/v1`) are sent somewhere harmless with one Cloudflare
Single Redirect per entry, in the same `http_request_dynamic_redirect` entrypoint as the panic button
(token permission Zone → Single Redirect → Edit). Entries live in IntegrationConfig
`security_redirects`, settings in `security_redirects_config` (default destination), audit trail in
`security_redirects_log`. Every change is announced on the security alerts webhook.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.endpoints.cloudflare import _watched, get_cf_creds
from app.api.endpoints.integrators import monitored_hosts
from app.api.endpoints.panic import _cf_error, _entrypoint, _get, _notify, _set, _who
from app.api.endpoints.security import _as_utc, allow_rules, integrators_brief, load_config, probe_ua
from app.api.endpoints.security_ips import _store as store_ip_hours
from app.db.base import SessionLocal, get_db
from app.models.client import Client
from app.models.security import SecurityEndpointHour as EH
from app.models.user import User
from app.services import cloudflare_service as cf
from app.services import security_anomalies as sa
from app.services import security_ips as si
from app.services import security_redirects as rd
from app.services.google_chat import send_to_webhook

router = APIRouter(prefix="/security/redirects", tags=["security"], dependencies=[Depends(require_admin)])

ITEMS_KEY, CONFIG_KEY, LOG_KEY = "security_redirects", "security_redirects_config", "security_redirects_log"
ALERTED_KEY = "security_redirects_alerted"
KEEP_DAYS = 35
SYNC_EVERY_MIN = 10
ROW_LIMIT = 10000
_lock = threading.Lock()
_sync_lock = threading.Lock()
_sync_state: dict = {"running": False, "synced_at": None, "error": None, "items": {}}

_TRAFFIC_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
 ips: httpRequestsAdaptiveGroups(limit:%d,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientIP clientCountryName clientRequestHTTPHost clientRequestPath edgeResponseStatus originResponseStatus}}
 uas: httpRequestsAdaptiveGroups(limit:5000,orderBy:[count_DESC],filter:$f){count dimensions{datetimeHour clientIP userAgent}}
}}}""" % ROW_LIMIT


def _items(db: Session) -> list[dict]:
    return _get(db, ITEMS_KEY, [])


def _config(db: Session) -> dict:
    cfg = _get(db, CONFIG_KEY, {})
    page = (_get(db, "panic_config", {}).get("page_url") or "").strip()
    return {"default_target": (cfg.get("default_target") or "").strip(), "maintenance_page": page or None,
            "nowhere": rd.NOWHERE}


def _creds(db: Session) -> dict:
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "Cloudflare no está configurado")
    return creds


def _zones_for(host: str, zones: list[dict]) -> list[dict]:
    """Zones that get the rule: the host's zone, or every zone of the account for a `*` host."""
    hint = rd.zone_hint(host)
    if hint is None:
        return list(zones)
    z = cf.resolve_zone(hint, zones)
    return [z] if z else []


def _zones(creds: dict, host: str) -> list[dict]:
    zs = _zones_for(host, cf.list_zones(creds["account_id"], creds["api_token"]))
    if not zs:
        raise RuntimeError(f"{host} no está en ninguna zona de la cuenta de Cloudflare")
    return zs


def _is_syntax_error(d: dict) -> bool:
    text = json.dumps(d.get("errors") or []).lower()
    return "wildcard" in text or "filter parsing" in text or "expression" in text


def _send(token: str, zone_id: str, rs: dict | None, rule: dict | None, body: dict) -> dict:
    base = f"/zones/{zone_id}/rulesets"
    if rs is None:
        return cf._request(token, "PUT", f"{base}/phases/{rd.PHASE}/entrypoint", {"rules": [body]})
    if rule:
        return cf._request(token, "PATCH", f"{base}/{rs['id']}/rules/{rule['id']}", body)
    return cf._request(token, "POST", f"{base}/{rs['id']}/rules", body)     # appended: the panic rule stays first


def _apply_zone(token: str, z: dict, r: dict) -> dict:
    rs, err = _entrypoint(token, z["id"])
    if err:
        raise RuntimeError(err)
    mine = [x for x in (rs or {}).get("rules") or [] if rd.is_ours(x, r["id"])]
    for extra in mine[1:]:
        cf._request(token, "DELETE", f"/zones/{z['id']}/rulesets/{rs['id']}/rules/{extra['id']}")
    syntax = "wildcard"
    d = _send(token, z["id"], rs, mine[0] if mine else None, rd.rule_body(r, syntax))
    if not d.get("success") and _is_syntax_error(d):
        if rd.needs_wildcard(r):
            raise RuntimeError("esta zona no acepta el operador wildcard, así que no se pueden usar comodines (*): "
                               + _cf_error(d, "al guardar la regla de redirect"))
        syntax = "starts_with"
        d = _send(token, z["id"], rs, mine[0] if mine else None, rd.rule_body(r, syntax))
    if not d.get("success"):
        print(f"[redirects] {r['host']}{r['path']} in {z['name']}: {json.dumps(d)[:800]}", flush=True)
        raise RuntimeError(_cf_error(d, "al guardar la regla de redirect"))
    rid = next((x["id"] for x in d["result"].get("rules") or [] if rd.is_ours(x, r["id"])), "")
    return {"zone_id": z["id"], "zone": z["name"], "rule_id": rid, "syntax": syntax}


def _apply(creds: dict, r: dict) -> dict:
    """Creates or updates this entry's rule in every zone it belongs to (several for a `*` host), and
    removes it from zones it no longer belongs to. Raises when no zone could be applied; a partial
    apply keeps the zones that worked and reports the rest in `error`."""
    token = creds["api_token"]
    zs = _zones(creds, r["host"])
    want = {z["id"] for z in zs}
    for zid in _stored_zone_ids(r) - want:
        _remove_zone(token, zid, r)
    done, errors = [], []
    for z in zs:
        try:
            done.append(_apply_zone(token, z, r))
        except Exception as e:
            errors.append(f"{z['name']}: {e}")
    if not done:
        raise RuntimeError("; ".join(errors)[:400])
    return {"zones": done, "zone_id": done[0]["zone_id"], "zone": ", ".join(d["zone"] for d in done),
            "rule_id": done[0]["rule_id"], "syntax": done[0]["syntax"], "partial_error": "; ".join(errors)[:400] or None}


def _stored_zone_ids(r: dict) -> set[str]:
    ids = {z.get("zone_id") for z in r.get("zones") or []} | {r.get("zone_id")}
    return ids - {None, ""}


def _remove_zone(token: str, zid: str, r: dict) -> int:
    rs, err = _entrypoint(token, zid)
    if err:
        raise RuntimeError(err)
    removed = 0
    for x in (rs or {}).get("rules") or []:
        if rd.is_ours(x, r["id"]):
            d = cf._request(token, "DELETE", f"/zones/{zid}/rulesets/{rs['id']}/rules/{x['id']}")
            if not d.get("success"):
                raise RuntimeError(_cf_error(d, "al borrar la regla (DELETE)"))
            removed += 1
    return removed


def _remove(creds: dict, r: dict) -> int:
    token = creds["api_token"]
    zone_ids = _stored_zone_ids(r)
    try:
        zone_ids |= {z["id"] for z in _zones(creds, r["host"])}
    except RuntimeError:
        pass
    return sum(_remove_zone(token, zid, r) for zid in zone_ids)


def _log(db: Session, action: str, r: dict, user: User, error: str = "") -> None:
    _set(db, LOG_KEY, rd.append_log(_get(db, LOG_KEY, []), {
        "at": cf._iso(sa.now_utc()), "action": action, "by": _who(user), "id": r["id"],
        "source": rd.source_url(r), "target": r["target"], "error": error or None}))
    _notify(db, rd.chat_text(action, r, _who(user), sa.now_utc(), error))


def _host_options(db: Session) -> list[str]:
    hosts = {w["host"] for w in _watched(db)}
    for c in db.query(Client).all():
        hosts.update(monitored_hosts(c))
    return sorted(hosts)


# ── Admin ─────────────────────────────────────────────────────────────────────

@router.get("")
def overview(live: bool = True, db: Session = Depends(get_db)):
    items = _items(db)
    creds = get_cf_creds(db)
    live_error = None
    if live and creds and items:
        try:
            zones = cf.list_zones(creds["account_id"], creds["api_token"])
            zmap = {r["id"]: _zones_for(r["host"], zones) for r in items}
            ids = {z["id"] for zs in zmap.values() for z in zs}
            with ThreadPoolExecutor(max_workers=6) as ex:
                eps = dict(zip(ids, ex.map(lambda z: _entrypoint(creds["api_token"], z), ids)))
            rank = {"active": 0, "outdated": 1, "disabled": 2, "missing": 3}
            for r in items:
                zs = zmap.get(r["id"]) or []
                if not zs:
                    r["state"], r["live_error"] = None, "El host no está en ninguna zona de Cloudflare"
                    continue
                states, errs, per_zone = [], [], []
                for z in zs:
                    rs, err = eps.get(z["id"], (None, None))
                    if err:
                        errs.append(f"{z['name']}: {err}")
                        continue
                    rules = (rs or {}).get("rules") or []
                    rule = next((x for x in rules if rd.is_ours(x, r["id"])), None)
                    st = rd.rule_state(rule, r)
                    states.append(st)
                    per_zone.append({"zone": z["name"], "state": st, "zone_rules": len(rules),
                                     "position": next((i + 1 for i, x in enumerate(rules) if x is rule), None)})
                r["zone"] = zs[0]["name"] if len(zs) == 1 else f"{len(zs)} zonas"
                r["zone_states"] = per_zone
                r["state"] = max(states, key=rank.get) if states else None
                r["live_error"] = "; ".join(errs)[:300] or None
                if len(per_zone) == 1:
                    r["position"], r["zone_rules"] = per_zone[0]["position"], per_zone[0]["zone_rules"]
        except Exception as e:
            live_error = str(e)[:300]
    since = sa.now_utc() - timedelta(hours=24)
    for r in items:
        t = rd.summarize(_stored(db, r, since), 1)["totals"]
        r["last_24h"] = t
    return {"configured": bool(creds), "config": _config(db), "items": items, "hosts": _host_options(db),
            "log": _get(db, LOG_KEY, [])[:50], "live_error": live_error, "sync": _sync_state}


class RedirectIn(BaseModel):
    source: str
    match: str = "prefix"
    target: str = ""
    status_code: int = 301
    preserve_query: bool = False
    enabled: bool = True
    note: str = ""


def _clean(db: Session, payload: RedirectIn) -> dict:
    try:
        return rd.clean(payload.model_dump(), _config(db)["default_target"])
    except ValueError as e:
        raise HTTPException(422, str(e))


def _save(db: Session, items: list[dict]) -> None:
    _set(db, ITEMS_KEY, items)


def _sync(db: Session, creds: dict, r: dict) -> str:
    """Puts Cloudflare in line with the entry (enabled → rule, paused → no rule). Returns an error text or ''."""
    try:
        if r["enabled"]:
            res = _apply(creds, r)
            partial = res.pop("partial_error", None)
            r.update(res, applied_at=cf._iso(sa.now_utc()), error=partial)
        else:
            _remove(creds, r)
            r.update(rule_id=None, zones=[], error=None)
        return ""
    except Exception as e:
        r["error"] = str(e)[:400]
        return r["error"]


@router.post("")
def create(payload: RedirectIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    data = _clean(db, payload)
    creds = _creds(db)
    with _lock:
        items = _items(db)
        dup = rd.duplicate(items, data["host"], data["path"])
        if dup:
            raise HTTPException(409, f"Ya hay un redirect para {rd.source_url(dup)}")
        r = {"id": rd.next_id(items), **data, "created_at": cf._iso(sa.now_utc()), "created_by": _who(user)}
        err = _sync(db, creds, r)
        if err and r["enabled"]:
            # nothing was created in Cloudflare: don't keep an entry that looks applied
            print(f"[redirects] create failed: {err}", flush=True)
            raise HTTPException(400, f"No se pudo crear en Cloudflare: {err}")
        items.append(r)
        _save(db, items)
    _log(db, "create", r, user)
    threading.Thread(target=sync, daemon=True).start()       # first count (up to 24 h back) right away
    return r


@router.put("/{rid}")
def update(rid: int, payload: RedirectIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    data = _clean(db, payload)
    creds = _creds(db)
    with _lock:
        items = _items(db)
        r = next((i for i in items if i["id"] == rid), None)
        if not r:
            raise HTTPException(404, "Redirect no encontrado")
        dup = rd.duplicate(items, data["host"], data["path"], skip_id=rid)
        if dup:
            raise HTTPException(409, f"Ya hay un redirect para {rd.source_url(dup)}")
        was = r["enabled"]
        moved = r["host"] != data["host"]
        if moved and _stored_zone_ids(r):
            try:
                _remove(creds, r)            # the old host may be in another zone
            except Exception as e:
                raise HTTPException(400, f"No se pudo quitar la regla anterior: {e}")
        r.update(data, updated_at=cf._iso(sa.now_utc()), updated_by=_who(user))
        err = _sync(db, creds, r)
        _save(db, items)
    action = "update" if was == r["enabled"] else ("enable" if r["enabled"] else "disable")
    _log(db, action, r, user, err)
    if err:
        raise HTTPException(400, f"Guardado, pero Cloudflare respondió: {err}")
    return r


@router.delete("/{rid}")
def delete(rid: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    creds = _creds(db)
    with _lock:
        items = _items(db)
        r = next((i for i in items if i["id"] == rid), None)
        if not r:
            raise HTTPException(404, "Redirect no encontrado")
        try:
            removed = _remove(creds, r)
        except Exception as e:
            raise HTTPException(400, f"No se pudo borrar la regla en Cloudflare: {e}")
        _save(db, [i for i in items if i["id"] != rid])
        db.query(EH).filter(EH.endpoint_key == rd.hour_key(r)).delete()
        db.commit()
    _log(db, "delete", r, user)
    return {"ok": True, "removed": removed}


class ConfigIn(BaseModel):
    default_target: str = ""


@router.post("/config")
def save_config(payload: ConfigIn, db: Session = Depends(get_db)):
    t = payload.default_target.strip()
    if t and not (t.startswith("https://") or t.startswith("http://")):
        raise HTTPException(422, "El destino tiene que empezar con https:// (o http://)")
    _set(db, CONFIG_KEY, {"default_target": t})
    return _config(db)


# ── Traffic: who still hits each old URL, stored per UTC hour ─────────────────────────────────────

class CloudflareRefused(Exception):
    pass


def fetch(creds: dict, zone_id: str, r: dict, start: datetime, end: datetime) -> tuple[dict, bool]:
    d = cf._graphql(creds["api_token"], _TRAFFIC_QUERY, {"z": zone_id, "f": rd.hits_filter(r, cf._iso(start), cf._iso(end))})
    if d.get("errors"):
        raise CloudflareRefused("; ".join(e.get("message", "") for e in d["errors"])[:300])
    z = (((d.get("data") or {}).get("viewer") or {}).get("zones") or [{}])[0]
    return rd.collect_hits(z, r), len(z.get("ips") or []) >= ROW_LIMIT


def _stored(db: Session, r: dict, since: datetime) -> list[tuple[str, dict]]:
    rows = db.query(EH).filter(EH.endpoint_key == rd.hour_key(r), EH.hour >= since).all()
    out = []
    for x in rows:
        try:
            out.append((cf._iso(_as_utc(x.hour)), json.loads(x.data)))
        except ValueError:
            continue
    return out


def _store_hours(db: Session, r: dict, hours: dict[str, dict], now: datetime) -> None:
    key = rd.hour_key(r)
    if not hours:
        return
    parsed = {datetime.fromisoformat(h.replace("Z", "+00:00")): d for h, d in hours.items()}
    existing = {_as_utc(x.hour): x for x in db.query(EH).filter(EH.endpoint_key == key, EH.hour >= min(parsed)).all()}
    for h, d in parsed.items():
        complete = h + timedelta(hours=1) <= now
        row = existing.get(h)
        if row:
            row.data, row.complete, row.updated_at = json.dumps(d), complete, now
        else:
            db.add(EH(endpoint_key=key, hour=h, complete=complete, data=json.dumps(d), updated_at=now))
    db.commit()


def _fetch_redirect(db: Session, creds: dict, zones: list[dict], r: dict, now: datetime) -> dict:
    """Current + previous hour in each of the redirect's zones; the first time, up to 24 h back (the
    plan may keep less)."""
    cur = now.replace(minute=0, second=0, microsecond=0)
    seen = db.query(EH.id).filter(EH.endpoint_key == rd.hour_key(r)).first() is not None
    parts, truncated, errors = [], False, []
    for z in zones:
        err = None
        for back in ([1] if seen else [24, 6, 1]):
            try:
                hours, trunc = fetch(creds, z["id"], r, cur - timedelta(hours=back), now)
                parts.append(hours)
                truncated = truncated or trunc
                err = None
                break
            except CloudflareRefused as e:
                err = str(e)
        if err:
            errors.append(f"{z['name']}: {err}" if len(zones) > 1 else err)
    if not parts:
        raise CloudflareRefused("; ".join(errors)[:300] or "Cloudflare no devolvió el tráfico")
    hours = rd.merge_hours(parts)
    _store_hours(db, r, hours, now)
    return {"hours": hours, "truncated": truncated, "error": "; ".join(errors)[:300] or None}


def sync() -> dict:
    if not _sync_lock.acquire(blocking=False):
        return _sync_state
    _sync_state["running"] = True
    db = SessionLocal()
    try:
        creds = get_cf_creds(db)
        items = _items(db)
        if not creds or not items:
            _sync_state.update(error=None if creds else "Cloudflare no está configurado")
            return _sync_state
        now = sa.now_utc().replace(second=0, microsecond=0)
        zones = cf.list_zones(creds["account_id"], creds["api_token"])
        fetched: dict[int, dict] = {}
        for r in items:
            st = _sync_state["items"].setdefault(r["id"], {})
            zs = _zones_for(r["host"], zones)
            if not zs:
                st.update(error="El host no está en ninguna zona de Cloudflare", synced_at=cf._iso(now))
                continue
            try:
                res = _fetch_redirect(db, creds, zs, r, now)
                fetched[r["id"]] = res["hours"]
                st.update(error=res["error"], synced_at=cf._iso(now), truncated=res["truncated"])
            except Exception as e:
                db.rollback()
                st.update(error=str(e)[:300], synced_at=cf._iso(now))
                print(f"[redirects] traffic {r['host']}{r['path']}: {e}", flush=True)
        _sync_state["items"] = {k: v for k, v in _sync_state["items"].items() if any(i["id"] == k for i in items)}
        _feed_ips(db, items, fetched, now)
        db.query(EH).filter(EH.endpoint_key.like("redirect|%"), EH.hour < now - timedelta(days=KEEP_DAYS)).delete(
            synchronize_session=False)
        db.commit()
        _alert(db, items, now)
        _sync_state.update(synced_at=cf._iso(now), error=None)
        return _sync_state
    except Exception as e:
        db.rollback()
        _sync_state["error"] = str(e)[:300]
        print(f"[redirects] sync failed: {e}", flush=True)
        return _sync_state
    finally:
        _sync_state["running"] = False
        db.close()
        _sync_lock.release()


def _feed_ips(db: Session, items: list[dict], fetched: dict[int, dict], now: datetime) -> None:
    """IPs that hit an old URL go to /security → IPs with the `dead_url` signal. Watched hosts already
    get it from the `ip_sync` job (it sees the whole host); the others are written from here."""
    watched = {w["host"] for w in _watched(db)}
    rs = [r for r in items if r["id"] in fetched]
    by_host: dict[str, list[dict]] = {}
    for a in rd.ip_aggs(rs, fetched).values():
        if a["host"] not in watched:
            by_host.setdefault(a["host"], []).append(a)
    if not by_host:
        return
    cfg = load_config(db)
    integ, allow, probe = integrators_brief(db), allow_rules(db), probe_ua(db)
    for host, aggs in by_host.items():
        ctx = {"endpoints": [], "countries": cfg.countries, "integrators": integ, "probe_ua": probe,
               "dead": [r for r in items if rd.host_matches(host, r)],
               "allow": [a for a in sa.active_allow(allow, now, host) if a["type"] in ("ip", "ua")]}
        rows = [si.assess(a, ctx) for a in aggs]
        try:
            store_ip_hours(db, host, rows, now)
        except Exception as e:
            db.rollback()
            print(f"[redirects] ips {host}: {e}", flush=True)


def _alert(db: Session, items: list[dict], now: datetime) -> None:
    cfg = load_config(db)
    if not (cfg.enabled and cfg.webhook_url):
        return
    alerted = rd.prune_alerted(_get(db, ALERTED_KEY, {}), now)
    texts = []
    for r in items:
        rows = dict(_stored(db, r, now - timedelta(days=7, hours=2)))
        for a in rd.to_alert(r, rd.alerts(r, rows, now), alerted, now):
            alerted[f"{r['id']}|{a['kind']}"] = cf._iso(now)
            texts.append(rd.alert_text(r, a, cfg.base_url))
    _set(db, ALERTED_KEY, alerted)               # marked before sending: a failed send never repeats
    for t in texts:
        try:
            send_to_webhook(cfg.webhook_url, t)
        except Exception as e:
            print(f"[redirects] chat: {e}", flush=True)


def sync_job() -> None:
    sync()


@router.get("/{rid}/traffic")
def traffic(rid: int, days: int = 1, db: Session = Depends(get_db)):
    """Stored traffic of one old URL: totals, series, countries, paths, status codes and every IP seen."""
    r = next((i for i in _items(db) if i["id"] == rid), None)
    if not r:
        raise HTTPException(404, "Redirect no encontrado")
    days = days if days in (1, 7, 30) else 1
    since = sa.now_utc() - timedelta(days=days)
    rows = _stored(db, r, since)
    first = db.query(EH.hour).filter(EH.endpoint_key == rd.hour_key(r)).order_by(EH.hour).first()
    return {"days": days, **rd.summarize(rows, days), "since": cf._iso(_as_utc(first[0])) if first else None,
            "state": _sync_state["items"].get(rid) or {}, "running": _sync_state["running"]}


@router.post("/sync", status_code=202)
def sync_now():
    threading.Thread(target=sync, daemon=True).start()
    return {"started": True}
