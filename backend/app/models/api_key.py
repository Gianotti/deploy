from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.db.base import Base


class ApiKey(Base):
    """Programmatic access to the API (header `X-API-Key` or `Authorization: Bearer dwm_…`).
    Acts with `role` like a user with that role; only the key's SHA-256 is stored."""
    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    prefix = Column(String(16), nullable=False)
    key_hash = Column(String(64), nullable=False, unique=True, index=True)
    role = Column(String(16), nullable=False, default="reader")
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
