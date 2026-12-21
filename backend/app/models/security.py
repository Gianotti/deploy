from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, UniqueConstraint

from app.db.base import Base


class SecurityEndpointHour(Base):
    """Traffic of one watched endpoint (`endpoint_key` = host + path prefix) in one UTC hour: the
    baseline for /security anomalies (Cloudflare keeps only a few days). `data` is JSON
    {requests, countries, status, scripted}; `complete` = measured after the hour ended."""
    __tablename__ = "security_endpoint_hours"
    __table_args__ = (UniqueConstraint("endpoint_key", "hour", name="uq_security_endpoint_hours_key_hour"),)

    id = Column(Integer, primary_key=True, index=True)
    endpoint_key = Column(String, nullable=False, index=True)
    hour = Column(DateTime(timezone=True), nullable=False, index=True)
    complete = Column(Boolean, nullable=False, default=False)
    data = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime(timezone=True), nullable=False)


class SecurityIncident(Base):
    """An anomaly on a watched endpoint (or a scan on a host), deduplicated by `fingerprint`
    (endpoint key + kind). `status`: open | ack | resolved. `evidence` is JSON."""
    __tablename__ = "security_incidents"

    id = Column(Integer, primary_key=True, index=True)
    fingerprint = Column(String, nullable=False, index=True)
    endpoint_key = Column(String, nullable=False)
    kind = Column(String(32), nullable=False)
    severity = Column(String(16), nullable=False)
    title = Column(String, nullable=False)
    detail = Column(Text, nullable=False, default="")
    evidence = Column(Text, nullable=False, default="{}")
    status = Column(String(16), nullable=False, default="open", index=True)
    hits = Column(Integer, nullable=False, default=1)
    first_seen = Column(DateTime(timezone=True), nullable=False)
    last_seen = Column(DateTime(timezone=True), nullable=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolved_by = Column(String, nullable=True)


class SecurityAllowRule(Base):
    """Known / muted traffic for /security: `type` ip (exact address), ua (User-Agent contains
    `value`, case-sensitive) or kind (anomaly kind muted). `endpoint_key` None = every endpoint;
    `expires_at` None = forever."""
    __tablename__ = "security_allow_rules"

    id = Column(Integer, primary_key=True, index=True)
    type = Column(String(16), nullable=False)
    value = Column(String, nullable=False)
    endpoint_key = Column(String, nullable=True)
    note = Column(String, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False)
