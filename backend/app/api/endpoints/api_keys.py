"""Admin → API Keys: create (the plain key is returned once), list, revoke and delete."""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.deps import require_admin_session
from app.db.base import get_db
from app.models.api_key import ApiKey
from app.models.user import User
from app.services import api_keys

router = APIRouter(prefix="/api-keys", tags=["api-keys"], dependencies=[Depends(require_admin_session)])


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: str = "reader"
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)   # None = never

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("El nombre es obligatorio")
        return v

    @field_validator("role")
    @classmethod
    def _role(cls, v: str) -> str:
        if v not in api_keys.ROLES:
            raise ValueError(f"role debe ser uno de {', '.join(api_keys.ROLES)}")
        return v


def _out(k: ApiKey) -> dict:
    iso = lambda t: t.isoformat() + "Z" if t else None   # noqa: E731 — naive UTC in the DB
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "role": k.role, "created_by": k.created_by,
            "created_at": iso(k.created_at), "expires_at": iso(k.expires_at),
            "last_used_at": iso(k.last_used_at), "revoked_at": iso(k.revoked_at),
            "state": api_keys.key_state(k.revoked_at, k.expires_at, datetime.utcnow())}


@router.get("/")
def list_keys(db: Session = Depends(get_db)):
    return [_out(k) for k in db.query(ApiKey).order_by(ApiKey.created_at.desc()).all()]


@router.post("/", status_code=201)
def create_key(payload: ApiKeyIn, db: Session = Depends(get_db), user: User = Depends(require_admin_session)):
    plain = api_keys.generate_key()
    now = datetime.utcnow()
    k = ApiKey(name=payload.name, prefix=api_keys.key_prefix(plain), key_hash=api_keys.hash_key(plain),
               role=payload.role, created_by=user.email, created_at=now,
               expires_at=now + timedelta(days=payload.expires_in_days) if payload.expires_in_days else None)
    db.add(k)
    db.commit()
    db.refresh(k)
    return {**_out(k), "key": plain}


@router.post("/{key_id}/revoke")
def revoke_key(key_id: int, db: Session = Depends(get_db)):
    k = db.get(ApiKey, key_id)
    if not k:
        raise HTTPException(404, "API key no encontrada")
    if not k.revoked_at:
        k.revoked_at = datetime.utcnow()
        db.commit()
    return _out(k)


@router.delete("/{key_id}", status_code=204)
def delete_key(key_id: int, db: Session = Depends(get_db)):
    k = db.get(ApiKey, key_id)
    if not k:
        raise HTTPException(404, "API key no encontrada")
    db.delete(k)
    db.commit()
