"""security: hourly baseline of watched endpoints + incidents (/security)

Revision ID: 017_add_security
Revises: 016_add_user_avatar_url
Create Date: 2026-12-21

"""
from alembic import op
import sqlalchemy as sa

revision = "017_add_security"
down_revision = "016_add_user_avatar_url"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "security_endpoint_hours",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("endpoint_key", sa.String(), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("data", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("endpoint_key", "hour", name="uq_security_endpoint_hours_key_hour"),
    )
    op.create_index("ix_security_endpoint_hours_id", "security_endpoint_hours", ["id"])
    op.create_index("ix_security_endpoint_hours_endpoint_key", "security_endpoint_hours", ["endpoint_key"])
    op.create_index("ix_security_endpoint_hours_hour", "security_endpoint_hours", ["hour"])
    op.create_table(
        "security_incidents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("endpoint_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("evidence", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("hits", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.String(), nullable=True),
    )
    op.create_index("ix_security_incidents_id", "security_incidents", ["id"])
    op.create_index("ix_security_incidents_fingerprint", "security_incidents", ["fingerprint"])
    op.create_index("ix_security_incidents_status", "security_incidents", ["status"])


def downgrade():
    op.drop_table("security_incidents")
    op.drop_table("security_endpoint_hours")
