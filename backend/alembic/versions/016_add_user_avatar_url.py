"""users.avatar_url: Google profile picture shown in the header

Revision ID: 016_add_user_avatar_url
Revises: 015_add_api_keys
Create Date: 2026-12-18

"""
from alembic import op
import sqlalchemy as sa

revision = "016_add_user_avatar_url"
down_revision = "015_add_api_keys"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("avatar_url", sa.String(), nullable=True))


def downgrade():
    op.drop_column("users", "avatar_url")
