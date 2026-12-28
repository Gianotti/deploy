"""Panic button (/security → Antipánico), admin only.

Creates/removes one Cloudflare Single Redirect per zone of the client's monitored hosts (store + API
hosts), sending everything to the static maintenance page hosted on Cloudflare Pages (repo folder
`cloudflare/maintenance/`), so the page never depends on this app. Needs the token permission
Zone → Single Redirect → Edit. State in IntegrationConfig `panic_state` ({client_id: {...}}), audit
trail in `panic_log`, settings in `panic_config` (page_url, message). Every activation/deactivation
is announced on the security alerts webhook (security_config).
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.endpoints.cloudflare import get_cf_creds
from app.api.endpoints.integrators import monitored_hosts
from app.db.base import get_db
from app.models.client import Client
from app.models.integration_config import IntegrationConfig
from app.models.user import User
from app.services import cloudflare_service as cf
from app.services import panic as pn
from app.services import security_anomalies as sa
from app.services.google_chat import send_to_webhook

router = APIRouter(prefix="/panic", tags=["panic"], dependencies=[Depends(require_admin)])

STATE_KEY, LOG_KEY, CONFIG_KEY = "panic_state", "panic_log", "panic_config"
PERMISSION_HINT = "el token de Cloudflare necesita el permiso Zone → Single Redirect → Edit"
_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _get(db: Session, key: str, default):
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
    try:
        return json.loads(row.value) if row else default
    except Exception:
        return default


def _set(db: Session, key: str, value) -> None:
    row = db.query(IntegrationConfig).filter(IntegrationConfig.key == key).first()
    text = json.dumps(value, default=str)
    if row:
        row.value = text
    else:
        db.add(IntegrationConfig(key=key, value=text))
    db.commit()


def _config(db: Session) -> dict:
    cfg = _get(db, CONFIG_KEY, {})
    sec = _get(db, "security_config", {})
    return {"page_url": (cfg.get("page_url") or "").strip(),
            "message": cfg.get("message") or "",
            "app_url": (sec.get("base_url") or "").strip().rstrip("/"),
            "webhook": bool(sec.get("webhook_url"))}


def _lock(cid: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(cid, threading.Lock())


def _cf_error(d: dict, step: str = "") -> str:
    errs = d.get("errors") or []
    msg = "; ".join(f"{e.get('message')} (código {e.get('code')})" for e in errs) or json.dumps(d)[:200]
    if step:
        msg = f"{step}: {msg}"
    if any(e.get("code") in (10000, 9109) for e in errs) or "auth" in msg.lower() or "permission" in msg.lower():
        msg += f" — {PERMISSION_HINT}"
    return msg[:400]


def _entrypoint(token: str, zone_id: str) -> tuple[dict | None, str | None]:
    """(ruleset or None when the zone has no redirect rules yet, error)."""
    d = cf._request(token, "GET", f"/zones/{zone_id}/rulesets/phases/{pn.PHASE}/entrypoint")
    if d.get("success"):
        return d["result"], None
    codes = {e.get("code") for e in d.get("errors") or []}
    text = json.dumps(d.get("errors")).lower()
    if 10003 in codes or "not found" in text or "could not find" in text:
        return None, None
    return None, _cf_error(d, "al leer las reglas de redirect")


def _zones_of(creds: dict, hosts: list[str]) -> tuple[dict[str, dict], list[str]]:
    """{zone_id: {zone, hosts}}, plus errors for hosts that aren't in any zone of the account."""
    zones = cf.list_zones(creds["account_id"], creds["api_token"])
    out: dict[str, dict] = {}
    errors = []
    for h in hosts:
        z = cf.resolve_zone(h, zones)
        if not z:
            errors.append(f"{h}: no está en ninguna zona de la cuenta de Cloudflare")
            continue
        out.setdefault(z["id"], {"zone": z, "hosts": []})["hosts"].append(h)
    return out, errors


def _apply_zone(token: str, zone_id: str, body: dict, client_id: int) -> str:
    """Creates or updates our redirect as the zone's first rule. Returns the rule id."""
    rs, err = _entrypoint(token, zone_id)
    if err:
        raise RuntimeError(err)
    if rs is None:
        step = "al crear el entrypoint de redirects (PUT)"
        d = cf._request(token, "PUT", f"/zones/{zone_id}/rulesets/phases/{pn.PHASE}/entrypoint", {"rules": [body]})
    else:
        mine = [r for r in rs.get("rules") or [] if pn.is_ours(r, client_id)]
        for extra in mine[1:]:
            cf._request(token, "DELETE", f"/zones/{zone_id}/rulesets/{rs['id']}/rules/{extra['id']}")
        if mine:
            step = "al actualizar la regla (PATCH)"
            d = cf._request(token, "PATCH", f"/zones/{zone_id}/rulesets/{rs['id']}/rules/{mine[0]['id']}",
                            {**body, "position": {"index": 1}})
        else:
            step = "al agregar la regla (POST)"
            d = cf._request(token, "POST", f"/zones/{zone_id}/rulesets/{rs['id']}/rules", {**body, "position": {"index": 1}})
    if not d.get("success"):
        print(f"[panic] zone {zone_id} {step}: {json.dumps(d)[:800]}", flush=True)
        raise RuntimeError(_cf_error(d, step))
    rules = d["result"].get("rules") or []
    return next((r["id"] for r in rules if pn.is_ours(r, client_id)), "")


def _remove_zone(token: str, zone_id: str, client_id: int) -> int:
    rs, err = _entrypoint(token, zone_id)
    if err:
        raise RuntimeError(err)
    removed = 0
    for r in (rs or {}).get("rules") or []:
        if pn.is_ours(r, client_id):
            d = cf._request(token, "DELETE", f"/zones/{zone_id}/rulesets/{rs['id']}/rules/{r['id']}")
            if not d.get("success"):
                raise RuntimeError(_cf_error(d, "al borrar la regla (DELETE)"))
            removed += 1
    return removed


def _who(u: User) -> str:
    return u.email if not u.full_name or u.full_name == u.email else f"{u.full_name} ({u.email})"


def _notify(db: Session, text: str) -> None:
    url = _get(db, "security_config", {}).get("webhook_url")
    if url:
        try:
            send_to_webhook(url, text)
        except Exception as e:
            print(f"[panic] chat: {e}")


def _client(db: Session, client_id: int) -> Client:
    c = db.get(Client, client_id)
    if not c:
        raise HTTPException(404, "Cliente no encontrado")
    return c


def _creds(db: Session) -> dict:
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "Cloudflare no está configurado")
    return creds


# ── Admin ─────────────────────────────────────────────────────────────────────

@router.get("")
def overview(live: bool = True, db: Session = Depends(get_db)):
    cfg = _config(db)
    state = _get(db, STATE_KEY, {})
    creds = get_cf_creds(db)
    clients = db.query(Client).order_by(Client.name).all()
    rows = []
    zone_ids: set[str] = set()
    for c in clients:
        hosts = monitored_hosts(c)
        st = state.get(str(c.id)) or {}
        row = {"id": c.id, "name": c.name, "hosts": hosts, "active": bool(st.get("active")),
               "activated_at": st.get("activated_at"), "activated_by": st.get("activated_by"), "reason": st.get("reason"),
               "message": st.get("message"), "zones": [], "errors": list(st.get("errors") or []),
               # while active, the URL it was applied with (it may carry that activation's own message)
               "target": st.get("target") or (pn.target_url(cfg["page_url"], c.name, cfg["message"]) if cfg["page_url"] else None),
               "blocker": pn.check_target(cfg["page_url"], hosts) if hosts else "El cliente no tiene site_host ni Hosts de API"}
        rows.append(row)
    if live and creds:
        try:
            all_hosts = sorted({h for r in rows for h in r["hosts"]})
            zmap, _ = _zones_of(creds, all_hosts)
            zone_ids = set(zmap)
            with ThreadPoolExecutor(max_workers=6) as ex:
                eps = dict(zip(zone_ids, ex.map(lambda z: _entrypoint(creds["api_token"], z), zone_ids)))
            for r in rows:
                if not r["hosts"]:
                    continue
                mine, _ = _zones_of(creds, r["hosts"])
                for zid, z in mine.items():
                    rs, err = eps.get(zid, (None, None))
                    rule = next((x for x in (rs or {}).get("rules") or [] if pn.is_ours(x, r["id"])), None)
                    body = pn.rule_body(r["id"], r["name"], z["hosts"], r["target"] or "")
                    r["zones"].append({"zone": z["zone"]["name"], "hosts": z["hosts"], "error": err,
                                       "state": None if err else pn.rule_state(rule, body)})
                r["live"] = any(z["state"] in ("active", "outdated") for z in r["zones"])
        except Exception as e:
            cfg["live_error"] = str(e)[:300]
    return {"config": cfg, "configured": bool(creds), "clients": rows, "log": _get(db, LOG_KEY, [])[:50],
            "active": sum(1 for r in rows if r["active"] or r.get("live"))}


class ActivateIn(BaseModel):
    confirm: str
    reason: str = ""
    message: str = ""


class DeactivateIn(BaseModel):
    reason: str = ""


@router.post("/{client_id}/activate")
def activate(client_id: int, payload: ActivateIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _client(db, client_id)
    if not pn.validate_confirm(payload.confirm, c.name):
        raise HTTPException(422, f"Para confirmar escribí el nombre del cliente: {c.name}")
    hosts = monitored_hosts(c)
    if not hosts:
        raise HTTPException(400, "El cliente no tiene site_host ni Hosts de API configurados")
    cfg = _config(db)
    blocker = pn.check_target(cfg["page_url"], hosts)
    if blocker:
        raise HTTPException(400, blocker)
    creds = _creds(db)
    message = pn.clean_message(payload.message) or cfg["message"]
    target = pn.target_url(cfg["page_url"], c.name, message)
    with _lock(client_id):
        zmap, errors = _zones_of(creds, hosts)
        applied = []
        for zid, z in zmap.items():
            try:
                rid = _apply_zone(creds["api_token"], zid, pn.rule_body(c.id, c.name, z["hosts"], target), c.id)
                applied.append({"zone_id": zid, "zone": z["zone"]["name"], "hosts": z["hosts"], "rule_id": rid})
            except Exception as e:
                errors.append(f"{z['zone']['name']}: {e}")
        now = sa.now_utc()
        if not applied:
            # 400, not 5xx: Cloudflare replaces an origin's 502 with its own error page and the reason is lost
            print(f"[panic] activate client {c.id} failed: {errors}", flush=True)
            _set(db, LOG_KEY, pn.append_log(_get(db, LOG_KEY, []), {
                "at": cf._iso(now), "client_id": c.id, "client": c.name, "action": "activate_failed", "by": _who(user),
                "reason": payload.reason.strip()[:300], "hosts": hosts, "errors": errors}))
            raise HTTPException(400, "No se pudo activar en ninguna zona: " + " · ".join(errors))
        if errors:
            print(f"[panic] activate client {c.id} partial: {errors}", flush=True)
        state = _get(db, STATE_KEY, {})
        state[str(c.id)] = {"active": True, "activated_at": cf._iso(now), "activated_by": _who(user),
                            "reason": payload.reason.strip()[:300], "message": message or None,
                            "target": target, "zones": applied, "errors": errors}
        _set(db, STATE_KEY, state)
        cut = [h for z in applied for h in z["hosts"]]
        _set(db, LOG_KEY, pn.append_log(_get(db, LOG_KEY, []), {
            "at": cf._iso(now), "client_id": c.id, "client": c.name, "action": "activate", "by": _who(user),
            "reason": payload.reason.strip()[:300], "hosts": cut, "errors": errors}))
    link = f"Para volver atrás: {cfg['app_url']}/security" if cfg["app_url"] else ""
    _notify(db, pn.chat_text(True, c.name, cut, _who(user), payload.reason.strip(), now, errors, link))
    return {"ok": True, "zones": applied, "errors": errors, "target": target}


@router.post("/{client_id}/deactivate")
def deactivate(client_id: int, payload: DeactivateIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = _client(db, client_id)
    creds = _creds(db)
    with _lock(client_id):
        state = _get(db, STATE_KEY, {})
        st = state.get(str(c.id)) or {}
        zmap, errors = _zones_of(creds, monitored_hosts(c))
        zone_ids = {**{z["zone_id"]: z["zone"] for z in st.get("zones") or []},   # also zones it was applied on
                    **{zid: z["zone"]["name"] for zid, z in zmap.items()}}
        hosts = sorted({h for z in st.get("zones") or [] for h in z["hosts"]} | {h for z in zmap.values() for h in z["hosts"]})
        removed, failed = 0, []
        for zid, name in zone_ids.items():
            try:
                removed += _remove_zone(creds["api_token"], zid, c.id)
            except Exception as e:
                failed.append(f"{name}: {e}")
        now = sa.now_utc()
        if failed:
            st["errors"] = failed          # still (partly) active: keep it marked so it can be retried
            state[str(c.id)] = st
        else:
            state.pop(str(c.id), None)
        _set(db, STATE_KEY, state)
        _set(db, LOG_KEY, pn.append_log(_get(db, LOG_KEY, []), {
            "at": cf._iso(now), "client_id": c.id, "client": c.name, "action": "deactivate", "by": _who(user),
            "reason": payload.reason.strip()[:300], "hosts": hosts, "errors": failed, "removed": removed}))
    _notify(db, pn.chat_text(False, c.name, hosts, _who(user), payload.reason.strip(), now, failed))
    if failed:
        print(f"[panic] deactivate client {c.id} failed: {failed}", flush=True)
        raise HTTPException(400, "No se pudo quitar el redirect en: " + " · ".join(failed))
    return {"ok": True, "removed": removed}


class ConfigIn(BaseModel):
    page_url: str = ""
    message: str = ""


@router.post("/config")
def save_config(payload: ConfigIn, db: Session = Depends(get_db)):
    page = payload.page_url.strip()
    if page and not page.startswith("https://"):
        raise HTTPException(422, "La URL de la placa tiene que empezar con https://")
    _set(db, CONFIG_KEY, {"page_url": page, "message": pn.clean_message(payload.message)})
    return _config(db)
