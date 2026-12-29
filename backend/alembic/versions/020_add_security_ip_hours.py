"""security: per-IP hourly activity with our verdict (/security → IPs)

Revision ID: 020_add_security_ip_hours
Revises: 019_add_security_firewall_events
Create Date: 2026-12-29

"""
from alembic import op
import sqlalchemy as sa

revision = "020_add_security_ip_hours"
down_revision = "019_add_security_firewall_events"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "security_ip_hours",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ip", sa.String(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("country", sa.String(8), nullable=False, server_default=""),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("e4xx", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("e5xx", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mitigated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("peak_rpm", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ua", sa.Text(), nullable=False, server_default=""),
        sa.Column("paths", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verdict", sa.String(16), nullable=False, server_default="normal"),
        sa.Column("severity", sa.String(16), nullable=False, server_default=""),
        sa.Column("types", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("signals", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("ip", "host", "hour", name="uq_security_ip_hours_ip_host_hour"),
    )
    for col in ("ip", "host", "hour", "score", "verdict"):
        op.create_index(f"ix_security_ip_hours_{col}", "security_ip_hours", [col])


def downgrade():
    op.drop_table("security_ip_hours")
