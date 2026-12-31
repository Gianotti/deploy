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
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.endpoints.cloudflare import _watched, get_cf_creds
from app.api.endpoints.integrators import monitored_hosts
from app.api.endpoints.panic import _cf_error, _entrypoint, _get, _notify, _set, _who
from app.db.base import get_db
from app.models.client import Client
from app.models.user import User
from app.services import cloudflare_service as cf
from app.services import security_anomalies as sa
from app.services import security_redirects as rd

router = APIRouter(prefix="/security/redirects", tags=["security"], dependencies=[Depends(require_admin)])

ITEMS_KEY, CONFIG_KEY, LOG_KEY = "security_redirects", "security_redirects_config", "security_redirects_log"
HITS_TTL = 300
_lock = threading.Lock()
_hits_cache: dict[tuple, tuple[float, dict]] = {}

_HITS_QUERY = """query($z:String!,$f:ZoneHttpRequestsAdaptiveGroupsFilter_InputObject!){viewer{zones(filter:{zoneTag:$z}){
httpRequestsAdaptiveGroups(limit:5000,filter:$f){count dimensions{edgeResponseStatus clientIP}}}}}"""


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


def _zone(creds: dict, host: str) -> dict:
    z = cf.resolve_zone(host, cf.list_zones(creds["account_id"], creds["api_token"]))
    if not z:
        raise RuntimeError(f"{host} no está en ninguna zona de la cuenta de Cloudflare")
    return z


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


def _apply(creds: dict, r: dict) -> dict:
    """Creates or updates this entry's rule. Returns {zone_id, zone, rule_id, syntax}."""
    token = creds["api_token"]
    z = _zone(creds, r["host"])
    rs, err = _entrypoint(token, z["id"])
    if err:
        raise RuntimeError(err)
    mine = [x for x in (rs or {}).get("rules") or [] if rd.is_ours(x, r["id"])]
    for extra in mine[1:]:
        cf._request(token, "DELETE", f"/zones/{z['id']}/rulesets/{rs['id']}/rules/{extra['id']}")
    syntax = "wildcard"
    d = _send(token, z["id"], rs, mine[0] if mine else None, rd.rule_body(r, syntax))
    if not d.get("success") and _is_syntax_error(d):
        syntax = "starts_with"
        d = _send(token, z["id"], rs, mine[0] if mine else None, rd.rule_body(r, syntax))
    if not d.get("success"):
        print(f"[redirects] {r['host']}{r['path']}: {json.dumps(d)[:800]}", flush=True)
        raise RuntimeError(_cf_error(d, "al guardar la regla de redirect"))
    rid = next((x["id"] for x in d["result"].get("rules") or [] if rd.is_ours(x, r["id"])), "")
    return {"zone_id": z["id"], "zone": z["name"], "rule_id": rid, "syntax": syntax}


def _remove(creds: dict, r: dict) -> int:
    token = creds["api_token"]
    zone_ids = {r.get("zone_id")} - {None, ""}
    try:
        zone_ids.add(_zone(creds, r["host"])["id"])
    except RuntimeError:
        pass
    removed = 0
    for zid in zone_ids:
        rs, err = _entrypoint(token, zid)
        if err:
            raise RuntimeError(err)
        for x in (rs or {}).get("rules") or []:
            if rd.is_ours(x, r["id"]):
                d = cf._request(token, "DELETE", f"/zones/{zid}/rulesets/{rs['id']}/rules/{x['id']}")
                if not d.get("success"):
                    raise RuntimeError(_cf_error(d, "al borrar la regla (DELETE)"))
                removed += 1
    return removed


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
            zmap = {r["id"]: cf.resolve_zone(r["host"], zones) for r in items}
            ids = {z["id"] for z in zmap.values() if z}
            with ThreadPoolExecutor(max_workers=6) as ex:
                eps = dict(zip(ids, ex.map(lambda z: _entrypoint(creds["api_token"], z), ids)))
            for r in items:
                z = zmap.get(r["id"])
                if not z:
                    r["state"], r["live_error"] = None, "El host no está en ninguna zona de Cloudflare"
                    continue
                rs, err = eps.get(z["id"], (None, None))
                rule = next((x for x in (rs or {}).get("rules") or [] if rd.is_ours(x, r["id"])), None)
                r["zone"] = z["name"]
                r["state"], r["live_error"] = (None, err) if err else (rd.rule_state(rule, r), None)
                r["position"] = next((i + 1 for i, x in enumerate((rs or {}).get("rules") or []) if x is rule), None)
                r["zone_rules"] = len((rs or {}).get("rules") or [])
        except Exception as e:
            live_error = str(e)[:300]
    return {"configured": bool(creds), "config": _config(db), "items": items, "hosts": _host_options(db),
            "log": _get(db, LOG_KEY, [])[:50], "live_error": live_error}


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
            r.update(_apply(creds, r), applied_at=cf._iso(sa.now_utc()), error=None)
        else:
            _remove(creds, r)
            r.update(rule_id=None, error=None)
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
        if moved and r.get("zone_id"):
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
    _log(db, "delete", r, user)
    return {"ok": True, "removed": removed}


@router.get("/{rid}/hits")
def hits(rid: int, hours: int = 24, db: Session = Depends(get_db)):
    """Who still hits the old URL (requests, distinct IPs, edge status: 301/302 = already redirected)."""
    r = next((i for i in _items(db) if i["id"] == rid), None)
    if not r:
        raise HTTPException(404, "Redirect no encontrado")
    creds = _creds(db)
    hours = max(1, min(hours, 24))
    key = (rid, r["host"], r["path"], r["match"], hours)
    hit = _hits_cache.get(key)
    if hit and time.time() - hit[0] < HITS_TTL:
        return hit[1]
    try:
        z = _zone(creds, r["host"])
    except RuntimeError as e:
        return {"error": str(e)}
    now = sa.now_utc()
    last_err = None
    for h in sorted({hours, 6, 1}, reverse=True):       # the plan may keep less than 24 h
        if h > hours:
            continue
        f = {"datetime_geq": cf._iso(now - timedelta(hours=h)), "datetime_lt": cf._iso(now),
             "clientRequestHTTPHost_in": rd.host_variants([r["host"]])}
        if r["match"] == "exact":
            f["clientRequestPath"] = r["path"]
        else:
            f["OR"] = [{"clientRequestPath": r["path"]}, {"clientRequestPath_like": f"{r['path']}/%"}]
        d = cf._graphql(creds["api_token"], _HITS_QUERY, {"z": z["id"], "f": f})
        if d.get("errors"):
            last_err = "; ".join(e.get("message", "") for e in d["errors"])[:300]
            continue
        groups = ((d.get("data") or {}).get("viewer") or {}).get("zones") or [{}]
        out = {"hours": h, **rd.summarize_hits(groups[0].get("httpRequestsAdaptiveGroups") or [])}
        _hits_cache[key] = (time.time(), out)
        return out
    return {"error": f"Cloudflare no devolvió el tráfico: {last_err}"}


class ConfigIn(BaseModel):
    default_target: str = ""


@router.post("/config")
def save_config(payload: ConfigIn, db: Session = Depends(get_db)):
    t = payload.default_target.strip()
    if t and not (t.startswith("https://") or t.startswith("http://")):
        raise HTTPException(422, "El destino tiene que empezar con https:// (o http://)")
    _set(db, CONFIG_KEY, {"default_target": t})
    return _config(db)
