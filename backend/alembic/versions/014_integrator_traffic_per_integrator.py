"""integrator_traffic_days: one row per client × integrator × day (lighter per-integrator fetches)

Existing rows held every integrator of a client in `data`; they are split into one row per
integrator. Days Cloudflare refused (error rows) are dropped and asked again.

Revision ID: 014_traffic_per_integrator
Revises: 013_add_integrator_traffic_days
Create Date: 2026-12-18

"""
import json

from alembic import op
import sqlalchemy as sa

revision = "014_traffic_per_integrator"
down_revision = "013_add_integrator_traffic_days"
branch_labels = None
depends_on = None

T = "integrator_traffic_days"


def upgrade():
    op.add_column(T, sa.Column("integrator_id", sa.Integer(),
                               sa.ForeignKey("integrators.id", ondelete="CASCADE"), nullable=True))
    # Drop the old one-row-per-client-day constraint *before* inserting the split rows.
    op.drop_constraint("uq_integrator_traffic_days_day_client", T, type_="unique")
    conn = op.get_bind()
    valid = {r[0] for r in conn.execute(sa.text("SELECT id FROM integrators"))}
    rows = conn.execute(sa.text(
        f"SELECT day, client_id, complete, truncated, sig, data, updated_at FROM {T} WHERE error IS NULL")).fetchall()
    for day, client_id, complete, truncated, sig, data, updated_at in rows:
        for iid, entry in (json.loads(data or "{}") or {}).items():
            if int(iid) not in valid:
                continue
            conn.execute(sa.text(
                f"INSERT INTO {T} (day, client_id, integrator_id, complete, truncated, error, sig, data, updated_at) "
                "VALUES (:day, :cid, :iid, :complete, :truncated, NULL, :sig, :data, :updated_at)"),
                {"day": day, "cid": client_id, "iid": int(iid), "complete": complete, "truncated": truncated,
                 # Old client-wide fingerprint: a past day is re-measured if Cloudflare still has it,
                 # and kept as is if Cloudflare refuses it.
                 "sig": sig, "data": json.dumps(entry), "updated_at": updated_at})
    conn.execute(sa.text(f"DELETE FROM {T} WHERE integrator_id IS NULL"))
    op.alter_column(T, "integrator_id", nullable=False)
    op.create_unique_constraint("uq_integrator_traffic_days_day_client_integrator", T,
                                ["day", "client_id", "integrator_id"])
    op.create_index("ix_integrator_traffic_days_integrator_id", T, ["integrator_id"])


def downgrade():
    op.execute(f"DELETE FROM {T}")
    op.drop_index("ix_integrator_traffic_days_integrator_id", T)
    op.drop_constraint("uq_integrator_traffic_days_day_client_integrator", T, type_="unique")
    op.drop_column(T, "integrator_id")
    op.create_unique_constraint("uq_integrator_traffic_days_day_client", T, ["day", "client_id"])
