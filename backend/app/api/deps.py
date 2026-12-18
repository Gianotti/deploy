from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.security import decode_token
from app.db.base import get_db
from app.models.api_key import ApiKey
from app.models.user import User, UserRole
from app.services import api_keys

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False,
                              description="API key creada en /admin → API Keys (dwm_…)")


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail,
                         headers={"WWW-Authenticate": "Bearer"})


def _user_from_api_key(key: str, db: Session, method: str) -> User:
    row = db.query(ApiKey).filter(ApiKey.key_hash == api_keys.hash_key(key)).first()
    now = datetime.utcnow()
    if not row:
        raise _unauthorized("Invalid API key")
    state = api_keys.key_state(row.revoked_at, row.expires_at, now)
    if state != "active":
        raise _unauthorized(f"API key {'revocada' if state == 'revoked' else 'vencida'}")
    if not api_keys.allows_method(row.role, method):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="API key de solo lectura: solo permite GET")
    if api_keys.should_touch(row.last_used_at, now):
        row.last_used_at = now
        db.commit()
    # Transient user (never added to the session): acts with the key's role.
    user = User(id=0, email=f"apikey:{row.prefix}", full_name=f"API key · {row.name}",
                role=UserRole(api_keys.user_role(row.role)), is_active=True)
    user.api_key_id = row.id
    return user


def user_from_token(token: str | None, db: Session, method: str = "GET") -> User:
    if not token:
        raise _unauthorized("Not authenticated")
    if api_keys.looks_like_key(token):
        return _user_from_api_key(token, db, method)
    payload = decode_token(token)
    if not payload:
        raise _unauthorized("Invalid token")
    user = db.query(User).filter(User.id == payload.get("sub")).first()
    if not user or not user.is_active:
        raise _unauthorized("User not found")
    return user


def get_current_user(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    api_key: str | None = Depends(api_key_scheme),
    db: Session = Depends(get_db),
) -> User:
    """JWT (login) or API key: `X-API-Key: dwm_…` or `Authorization: Bearer dwm_…`."""
    return user_from_token(api_key or token, db, request.method)


def get_user_from_header_or_cookie(request: Request, db: Session = Depends(get_db)) -> User:
    """For URLs the browser loads by itself (e.g. <img src>), which send no Authorization header:
    also accepts the `access_token` cookie the frontend stores. GET-only use (no CSRF exposure)."""
    auth = request.headers.get("authorization", "")
    token = (request.headers.get("x-api-key") or (auth[7:] if auth.lower().startswith("bearer ") else "")
             or request.cookies.get("access_token", ""))
    return user_from_token(token, db, request.method)


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin required")
    return current_user


def require_admin_session(current_user: User = Depends(require_admin)) -> User:
    """Admin logged in as a person: API keys can't manage API keys."""
    if getattr(current_user, "api_key_id", None) is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Las API keys se administran solo desde una sesión de usuario")
    return current_user


def require_admin_or_comercial(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role not in (UserRole.ADMIN, UserRole.COMERCIAL):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin or Comercial required")
    return current_user
