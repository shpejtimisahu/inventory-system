"""User roles (admin / staff) and disabled accounts.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17

Users that existed before roles had full access, so they become admins.
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _columns(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade():
    existing = _columns("users")
    if "role" not in existing:
        op.add_column("users", sa.Column("role", sa.String(10), nullable=False,
                                         server_default="staff"))
        op.execute("UPDATE users SET role = 'admin'")
    if "active" not in existing:
        op.add_column("users", sa.Column("active", sa.Boolean(), nullable=False,
                                         server_default=sa.true()))


def downgrade():
    with op.batch_alter_table("users") as batch:
        batch.drop_column("active")
        batch.drop_column("role")
