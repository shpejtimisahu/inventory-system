"""Average cost on each stock movement (for profit reports).

Existing movements get their cost by replaying each product's history with the
weighted-average method. Product cost prices are not changed.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-18
"""
from decimal import ROUND_HALF_UP, Decimal

from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

CENT = Decimal("0.01")


def upgrade():
    bind = op.get_bind()
    if "unit_cost" not in {c["name"] for c in sa.inspect(bind).get_columns("stock_movements")}:
        op.add_column("stock_movements", sa.Column("unit_cost", sa.Numeric(10, 2), nullable=True))

    movements = sa.table("stock_movements", sa.column("id"), sa.column("product_id"),
                         sa.column("type"), sa.column("quantity_change"),
                         sa.column("unit_price", sa.Numeric(10, 2)),
                         sa.column("unit_cost", sa.Numeric(10, 2)), sa.column("created_at"))
    products = sa.table("products", sa.column("id"), sa.column("cost_price", sa.Numeric(10, 2)))
    fallback = dict(bind.execute(sa.select(products.c.id, products.c.cost_price)).all())

    rows = bind.execute(
        sa.select(movements.c.id, movements.c.product_id, movements.c.type,
                  movements.c.quantity_change, movements.c.unit_price)
        .where(movements.c.unit_cost.is_(None))
        .order_by(movements.c.product_id, movements.c.created_at, movements.c.id)
    ).all()

    stock, avg, product_id, updates = 0, None, None, []
    for mid, pid, mtype, change, price in rows:
        if pid != product_id:
            stock, avg, product_id = 0, None, pid
        if mtype == "IN" and price is not None:
            price = Decimal(str(price))
            if stock <= 0 or avg is None:
                avg = price.quantize(CENT)
            else:
                avg = ((stock * avg + change * price) / (stock + change)).quantize(CENT, ROUND_HALF_UP)
            cost = price
        else:
            cost = avg if avg is not None else Decimal(str(fallback.get(pid) or 0))
        stock += change
        updates.append({"mid": mid, "cost": cost})

    if updates:
        bind.execute(movements.update().where(movements.c.id == sa.bindparam("mid"))
                     .values(unit_cost=sa.bindparam("cost")), updates)


def downgrade():
    with op.batch_alter_table("stock_movements") as batch:
        batch.drop_column("unit_cost")
