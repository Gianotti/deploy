"""Login con Google (Sign in with Google / Google Identity Services).

El frontend obtiene un ID token de Google y el backend lo verifica acá. Solo se
aceptan cuentas verificadas de los dominios permitidos (Workspace, claim `hd`).
`check_claims` y `role_for` son puras para poder testearlas sin red.
"""

ISSUERS = ("accounts.google.com", "https://accounts.google.com")


def split_list(value: str) -> list[str]:
    return [v.strip().lower() for v in (value or "").replace(";", ",").split(",") if v.strip()]


def check_claims(claims: dict, allowed_domains: list[str]) -> tuple[str, str]:
    """Valida un ID token ya verificado por firma. Devuelve (email, nombre) o lanza ValueError."""
    if claims.get("iss") not in ISSUERS:
        raise ValueError("Token de Google inválido")
    email = (claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") not in (True, "true"):
        raise ValueError("La cuenta de Google no tiene el email verificado")
    domain = email.rsplit("@", 1)[-1]
    hosted = (claims.get("hd") or "").lower()
    # `hd` solo lo ponen las cuentas de Workspace: un Gmail personal no puede hacerse pasar por el dominio.
    if not allowed_domains or domain not in allowed_domains or hosted != domain:
        raise ValueError(f"Solo se puede ingresar con una cuenta de {', '.join('@' + d for d in allowed_domains) or 'un dominio permitido'}")
    name = (claims.get("name") or "").strip() or email.split("@")[0]
    return email, name


def avatar_from(claims: dict) -> str | None:
    """Google's `picture` claim when it is an https URL (shown as the user's avatar)."""
    pic = claims.get("picture")
    return pic if isinstance(pic, str) and pic.startswith("https://") and len(pic) <= 1000 else None


def role_for(email: str, current: str | None, admin_emails: list[str], default: str) -> str:
    """Rol al ingresar: los emails de admin quedan admin; si no, se respeta el rol existente o el default."""
    if email in admin_emails:
        return "admin"
    return current or default


def verify_credential(credential: str, client_id: str) -> dict:
    """Verifica firma, expiración y audiencia del ID token contra las claves públicas de Google."""
    from google.auth.transport import requests as google_requests   # import diferido: las funciones puras no lo necesitan
    from google.oauth2 import id_token

    try:
        return id_token.verify_oauth2_token(credential, google_requests.Request(), client_id, clock_skew_in_seconds=10)
    except ValueError as exc:
        raise ValueError("Token de Google inválido o vencido") from exc
