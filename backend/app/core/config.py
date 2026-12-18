from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://deploy_user:deploy_pass@db:5432/deploy_db"
    SECRET_KEY: str = "change-me-in-production-use-strong-secret"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours

    # Login con Google. Vacío = deshabilitado (no se muestra el botón).
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_ALLOWED_DOMAINS: str = "avenida.com"   # separados por coma
    GOOGLE_ADMIN_EMAILS: str = ""                 # entran (o pasan) a admin al ingresar
    GOOGLE_DEFAULT_ROLE: str = "reader"           # rol de los usuarios nuevos

    # Correo saliente (reporte mensual de integradores). Vacío = no se envía.
    SMTP_HOST: str = ""                           # p. ej. smtp.gmail.com
    SMTP_PORT: int = 587                          # 587 = STARTTLS, 465 = SSL
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""                       # en Google Workspace: contraseña de aplicación
    SMTP_FROM: str = ""                           # vacío = SMTP_USER
    INTEGRATOR_REPORT_TO: str = "integradores@avenida.com"   # separados por coma

    class Config:
        env_file = ".env"


settings = Settings()
