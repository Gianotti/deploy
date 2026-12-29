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


class SecurityFirewallEvent(Base):
    """Cloudflare firewall / WAF log ("Firewall / WAF" in /security), kept HISTORY days beyond
    Cloudflare's own retention. `origin` firewall = one row per event (firewallEventsAdaptive,
    fingerprint = zone|rayName); action/origin = rows inferred from edge 403/429 when the plan
    doesn't expose firewall events, grouped per 5 minutes (`count` > 1). `stopped` = Cloudflare
    blocked/challenged it (not log/skip/allow/challenge solved). Lists residential IPs: admin only."""
    __tablename__ = "security_firewall_events"

    id = Column(Integer, primary_key=True)
    fingerprint = Column(String, nullable=False, unique=True)
    zone = Column(String, nullable=False, index=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False, index=True)
    ip = Column(String, nullable=False, index=True)
    country = Column(String(8), nullable=False, default="")
    asn = Column(Integer, nullable=True)
    asn_name = Column(String, nullable=True)
    action = Column(String(48), nullable=False)
    source = Column(String(48), nullable=False, default="")
    rule_id = Column(String, nullable=True)
    rule = Column(String, nullable=True)
    host = Column(String, nullable=False, default="")
    method = Column(String(16), nullable=False, default="")
    path = Column(Text, nullable=False, default="")
    ua = Column(Text, nullable=False, default="")
    count = Column(Integer, nullable=False, default=1)
    stopped = Column(Boolean, nullable=False, default=True)
    origin = Column(String(16), nullable=False, default="firewall")


class SecurityIpHour(Base):
    """One IP on one watched host in one UTC hour ("IPs" in /security): what it did and our verdict
    (services/security_ips.py). `types` and `signals` are JSON. Kept 35 days. Lists residential IPs:
    admin only, never under /public."""
    __tablename__ = "security_ip_hours"
    __table_args__ = (UniqueConstraint("ip", "host", "hour", name="uq_security_ip_hours_ip_host_hour"),)

    id = Column(Integer, primary_key=True)
    ip = Column(String, nullable=False, index=True)
    host = Column(String, nullable=False, index=True)
    hour = Column(DateTime(timezone=True), nullable=False, index=True)
    country = Column(String(8), nullable=False, default="")
    requests = Column(Integer, nullable=False, default=0)
    e4xx = Column(Integer, nullable=False, default=0)
    e5xx = Column(Integer, nullable=False, default=0)
    mitigated = Column(Integer, nullable=False, default=0)
    peak_rpm = Column(Integer, nullable=False, default=0)
    ua = Column(Text, nullable=False, default="")
    paths = Column(Text, nullable=False, default="[]")
    score = Column(Integer, nullable=False, default=0, index=True)
    verdict = Column(String(16), nullable=False, default="normal", index=True)
    severity = Column(String(16), nullable=False, default="")
    types = Column(Text, nullable=False, default="[]")
    signals = Column(Text, nullable=False, default="[]")
    updated_at = Column(DateTime(timezone=True), nullable=False)
