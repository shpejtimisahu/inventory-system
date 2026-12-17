"""Record which user made each stock movement.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17

Existing movements keep user_id NULL (made before this was tracked).
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "user_id" in {c["name"] for c in sa.inspect(bind).get_columns("stock_movements")}:
        return
    if bind.dialect.name == "sqlite":
        # SQLite can add a column with an inline REFERENCES clause without rebuilding
        # the table (a rebuild would be slower and riskier for the ledger).
        op.execute("ALTER TABLE stock_movements ADD COLUMN user_id INTEGER REFERENCES users (id)")
    else:
        op.add_column("stock_movements", sa.Column("user_id", sa.Integer(), nullable=True))
        op.create_foreign_key("fk_stock_movements_user_id_users", "stock_movements", "users",
                              ["user_id"], ["id"])
    op.create_index("ix_stock_movements_user_id", "stock_movements", ["user_id"])


def downgrade():
    op.drop_index("ix_stock_movements_user_id", table_name="stock_movements")
    with op.batch_alter_table("stock_movements") as batch:
        if op.get_bind().dialect.name != "sqlite":
            batch.drop_constraint("fk_stock_movements_user_id_users", type_="foreignkey")
        batch.drop_column("user_id")
