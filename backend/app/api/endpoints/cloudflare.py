import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.db.base import get_db
from app.models.client import Client
from app.models.integration_config import IntegrationConfig
from app.services import cloudflare_service as cf
from app.services import endpoint_security as es

router = APIRouter(prefix="/cloudflare", tags=["cloudflare"])

CF_CREDS_KEY = "cloudflare"
WATCHED_KEY = "cloudflare_watched_endpoints"
# Endpoint bajo ataque al momento de crear la feature; se precarga si no hay lista guardada.
DEFAULT_WATCHED = [{"url": "https://api.secure.avenidamas.io/payments/intentioins/:publicId", "label": "Payments — intención de pago", "kind": "payments"}]


class CloudflareCredsIn(BaseModel):
    account_id: str
    api_token: str


def get_cf_creds(db: Session) -> dict | None:
    cfg = db.query(IntegrationConfig).filter(IntegrationConfig.key == CF_CREDS_KEY).first()
    return json.loads(cfg.value) if cfg else None


@router.post("/credentials", dependencies=[Depends(require_admin)])
def save_credentials(payload: CloudflareCredsIn, db: Session = Depends(get_db)):
    account_id, token = payload.account_id.strip(), payload.api_token.strip()
    try:
        ok = cf.verify_token(account_id, token)
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(400, "Cloudflare rechazó el token — revisá el Account ID y que el token esté activo")

    value = json.dumps({"account_id": account_id, "api_token": token})
    cfg = db.query(IntegrationConfig).filter(IntegrationConfig.key == CF_CREDS_KEY).first()
    if cfg:
        cfg.value = value
    else:
        db.add(IntegrationConfig(key=CF_CREDS_KEY, value=value))
    db.commit()
    return {"saved": True}


@router.get("/credentials/status")
def credentials_status(db: Session = Depends(get_db), _=Depends(get_current_user)):
    creds = get_cf_creds(db)
    if not creds:
        return {"configured": False}
    # Nunca devolvemos el token
    return {"configured": True, "account_id": creds["account_id"]}


@router.delete("/credentials", dependencies=[Depends(require_admin)])
def delete_credentials(db: Session = Depends(get_db)):
    cfg = db.query(IntegrationConfig).filter(IntegrationConfig.key == CF_CREDS_KEY).first()
    if cfg:
        db.delete(cfg)
        db.commit()
    return {"deleted": True}


@router.get("/zones")
def zones(db: Session = Depends(get_db), _=Depends(get_current_user)):
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "No hay credenciales de Cloudflare configuradas")
    try:
        return cf.list_zones(creds["account_id"], creds["api_token"])
    except Exception as e:
        raise HTTPException(502, f"Error de Cloudflare: {str(e)[:120]}")


@router.get("/traffic/{client_id}")
def client_traffic(client_id: int, db: Session = Depends(get_db), _=Depends(get_current_user)):
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "No hay credenciales de Cloudflare configuradas")
    client = db.get(Client, client_id)
    if not client:
        raise HTTPException(404, "Cliente no encontrado")
    if not client.site_host:
        raise HTTPException(400, f"El cliente '{client.name}' no tiene dominio configurado")
    try:
        data = cf.get_bot_traffic(creds["account_id"], creds["api_token"], client.site_host)
    except Exception as e:
        raise HTTPException(502, f"Error de Cloudflare: {str(e)[:120]}")
    if data is None:
        raise HTTPException(404, f"Ninguna zona de Cloudflare contiene '{client.site_host}'")
    return data


# ── Seguridad por endpoint (solo admin: incluye IPs de usuarios reales) ──────

class WatchedEndpointIn(BaseModel):
    url: str
    label: str | None = None
    kind: str | None = None                 # login | payments | api | public
    countries: list[str] | None = None      # None = the global default of /security


def _watched(db: Session) -> list[dict]:
    cfg = db.query(IntegrationConfig).filter(IntegrationConfig.key == WATCHED_KEY).first()
    items = json.loads(cfg.value) if cfg else DEFAULT_WATCHED
    out = []
    for it in items:
        try:
            host, prefix = es.parse_endpoint(it["url"])
        except ValueError:
            continue
        out.append({"key": es.endpoint_key(host, prefix), "url": it["url"], "label": it.get("label"), "host": host, "path_prefix": prefix,
                    # /security: sensitivity (login|payments|api|public) and expected countries (None = global default)
                    "kind": it.get("kind") or "public", "countries": it.get("countries")})
    return out


def _save_watched(db: Session, items: list[dict]) -> None:
    value = json.dumps([{"url": i["url"], "label": i.get("label"), "kind": i.get("kind") or "public", "countries": i.get("countries")}
                        for i in items])
    cfg = db.query(IntegrationConfig).filter(IntegrationConfig.key == WATCHED_KEY).first()
    if cfg:
        cfg.value = value
    else:
        db.add(IntegrationConfig(key=WATCHED_KEY, value=value))
    db.commit()


@router.get("/watched", dependencies=[Depends(require_admin)])
def list_watched(db: Session = Depends(get_db)):
    return _watched(db)


@router.post("/watched", dependencies=[Depends(require_admin)])
def add_watched(payload: WatchedEndpointIn, db: Session = Depends(get_db)):
    try:
        host, prefix = es.parse_endpoint(payload.url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    items = _watched(db)
    key = es.endpoint_key(host, prefix)
    if any(i["key"] == key for i in items):
        raise HTTPException(400, "Ese endpoint ya está en la lista")
    items.append({"url": payload.url.strip(), "label": (payload.label or "").strip() or None,
                  "kind": payload.kind if payload.kind in ("login", "payments", "api", "public") else "public",
                  "countries": payload.countries})
    _save_watched(db, items)
    return _watched(db)


@router.delete("/watched", dependencies=[Depends(require_admin)])
def delete_watched(key: str, db: Session = Depends(get_db)):
    items = [i for i in _watched(db) if i["key"] != key]
    _save_watched(db, items)
    return items


@router.get("/endpoint-security", dependencies=[Depends(require_admin)])
def endpoint_security(url: str, minutes: int = 60, db: Session = Depends(get_db)):
    creds = get_cf_creds(db)
    if not creds:
        raise HTTPException(400, "No hay credenciales de Cloudflare configuradas")
    try:
        return es.get_endpoint_security(creds["account_id"], creds["api_token"], url, minutes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Error de Cloudflare: {str(e)[:300]}")
