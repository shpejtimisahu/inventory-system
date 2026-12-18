"""Record which admin issued each API token.

Tokens made before this (when every user could create their own) are marked as
issued by their owner, so admins can see and review them.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-18
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "created_by_id" in {c["name"] for c in sa.inspect(bind).get_columns("api_tokens")}:
        return
    if bind.dialect.name == "sqlite":
        # Inline REFERENCES avoids rebuilding the table
        op.execute("ALTER TABLE api_tokens ADD COLUMN created_by_id INTEGER REFERENCES users (id)")
    else:
        op.add_column("api_tokens", sa.Column("created_by_id", sa.Integer(), nullable=True))
        op.create_foreign_key("fk_api_tokens_created_by_id_users", "api_tokens", "users",
                              ["created_by_id"], ["id"])
    op.execute("UPDATE api_tokens SET created_by_id = user_id")


def downgrade():
    with op.batch_alter_table("api_tokens") as batch:
        if op.get_bind().dialect.name != "sqlite":
            batch.drop_constraint("fk_api_tokens_created_by_id_users", type_="foreignkey")
        batch.drop_column("created_by_id")
