"""integrator_traffic_days: per-day integrator traffic per client, for the monthly report

Revision ID: 013_add_integrator_traffic_days
Revises: 012_add_client_api_hosts
Create Date: 2026-12-18

"""
from alembic import op
import sqlalchemy as sa

revision = "013_add_integrator_traffic_days"
down_revision = "012_add_client_api_hosts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "integrator_traffic_days",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("sig", sa.String(), nullable=True),
        sa.Column("data", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("day", "client_id", name="uq_integrator_traffic_days_day_client"),
    )
    op.create_index("ix_integrator_traffic_days_id", "integrator_traffic_days", ["id"])
    op.create_index("ix_integrator_traffic_days_day", "integrator_traffic_days", ["day"])
    op.create_index("ix_integrator_traffic_days_client_id", "integrator_traffic_days", ["client_id"])


def downgrade():
    op.drop_table("integrator_traffic_days")
