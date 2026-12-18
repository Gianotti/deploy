import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.core.config import settings
from app.core.security import hash_password, verify_password, create_access_token
from app.db.base import get_db
from app.models.user import User, UserRole
from app.schemas.auth import GoogleConfig, GoogleLoginRequest, LoginRequest, Token, UserCreate, UserOut
from app.services import google_sso

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=Token)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    token = create_access_token({"sub": str(user.id), "role": user.role})
    return Token(access_token=token)


@router.get("/google/config", response_model=GoogleConfig)
def google_config():
    """Público: el login lo usa para saber si mostrar el botón de Google."""
    return GoogleConfig(client_id=settings.GOOGLE_CLIENT_ID or None,
                        domains=google_sso.split_list(settings.GOOGLE_ALLOWED_DOMAINS))


@router.post("/google", response_model=Token)
def google_login(payload: GoogleLoginRequest, db: Session = Depends(get_db)):
    if not settings.GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=404, detail="El login con Google no está configurado")
    try:
        claims = google_sso.verify_credential(payload.credential, settings.GOOGLE_CLIENT_ID)
        email, name = google_sso.check_claims(claims, google_sso.split_list(settings.GOOGLE_ALLOWED_DOMAINS))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))

    user = db.query(User).filter(func.lower(User.email) == email).first()
    if user and not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Usuario deshabilitado")
    current = user.role.value if user else None
    role = google_sso.role_for(email, current, google_sso.split_list(settings.GOOGLE_ADMIN_EMAILS),
                               settings.GOOGLE_DEFAULT_ROLE)
    if user is None:
        # Contraseña aleatoria que nadie conoce: estos usuarios entran solo con Google.
        user = User(email=email, full_name=name, role=UserRole(role),
                    hashed_password=hash_password(secrets.token_urlsafe(32)))
        db.add(user)
    elif role != current:
        user.role = UserRole(role)
    user.avatar_url = google_sso.avatar_from(claims) or user.avatar_url
    db.commit()
    db.refresh(user)
    return Token(access_token=create_access_token({"sub": str(user.id), "role": user.role.value}))


@router.post("/register", response_model=UserOut, dependencies=[Depends(require_admin)])
def register(payload: UserCreate, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")
    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
        role=payload.role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.get("/me", response_model=UserOut)
def me(current_user: User = Depends(get_current_user)):
    return current_user
