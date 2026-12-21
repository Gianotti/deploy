"""security: allowlist / muted anomalies (/security)

Revision ID: 018_add_security_allow_rules
Revises: 017_add_security
Create Date: 2026-12-21

"""
from alembic import op
import sqlalchemy as sa

revision = "018_add_security_allow_rules"
down_revision = "017_add_security"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "security_allow_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("endpoint_key", sa.String(), nullable=True),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_security_allow_rules_id", "security_allow_rules", ["id"])


def downgrade():
    op.drop_table("security_allow_rules")
