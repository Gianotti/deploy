"""security: Cloudflare firewall / WAF log (/security → Firewall / WAF)

Revision ID: 019_add_security_firewall_events
Revises: 018_add_security_allow_rules
Create Date: 2026-12-24

"""
from alembic import op
import sqlalchemy as sa

revision = "019_add_security_firewall_events"
down_revision = "018_add_security_allow_rules"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "security_firewall_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fingerprint", sa.String(), nullable=False, unique=True),
        sa.Column("zone", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ip", sa.String(), nullable=False),
        sa.Column("country", sa.String(8), nullable=False, server_default=""),
        sa.Column("asn", sa.Integer(), nullable=True),
        sa.Column("asn_name", sa.String(), nullable=True),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("source", sa.String(48), nullable=False, server_default=""),
        sa.Column("rule_id", sa.String(), nullable=True),
        sa.Column("rule", sa.String(), nullable=True),
        sa.Column("host", sa.String(), nullable=False, server_default=""),
        sa.Column("method", sa.String(16), nullable=False, server_default=""),
        sa.Column("path", sa.Text(), nullable=False, server_default=""),
        sa.Column("ua", sa.Text(), nullable=False, server_default=""),
        sa.Column("count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("stopped", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("origin", sa.String(16), nullable=False, server_default="firewall"),
    )
    op.create_index("ix_security_firewall_events_zone", "security_firewall_events", ["zone"])
    op.create_index("ix_security_firewall_events_occurred_at", "security_firewall_events", ["occurred_at"])
    op.create_index("ix_security_firewall_events_ip", "security_firewall_events", ["ip"])


def downgrade():
    op.drop_table("security_firewall_events")
