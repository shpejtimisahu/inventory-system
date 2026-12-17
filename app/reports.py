"""Business reports: profit, best sellers, categories and slow-moving stock.

Profit = sales revenue - cost of goods sold, where the cost of each sale is the product's
weighted-average cost at the moment it was sold (StockMovement.unit_cost).
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from . import db
from .models import MovementType, Product, StockMovement, utcnow
from .services import CENT, local_day_start_utc, to_local

SLOW_MOVING_DAYS = 90


def _money(value) -> Decimal:
    # SQLite returns sums of NUMERIC columns as floats; str() avoids binary noise
    return Decimal(str(value or 0)).quantize(CENT)


def _margin(profit: Decimal, revenue: Decimal) -> Decimal | None:
    if not revenue:
        return None
    return (profit / revenue * 100).quantize(Decimal("0.1"))


@dataclass
class ProductSales:
    product: Product
    units: int
    revenue: Decimal
    cost: Decimal

    @property
    def profit(self) -> Decimal:
        return self.revenue - self.cost

    @property
    def margin(self) -> Decimal | None:
        return _margin(self.profit, self.revenue)


@dataclass
class CategorySales:
    name: str
    units: int = 0
    revenue: Decimal = Decimal("0.00")
    cost: Decimal = Decimal("0.00")

    @property
    def profit(self) -> Decimal:
        return self.revenue - self.cost

    @property
    def margin(self) -> Decimal | None:
        return _margin(self.profit, self.revenue)


@dataclass
class SlowItem:
    product: Product
    last_sale: datetime | None  # naive UTC, None = never sold

    @property
    def days_since_sale(self) -> int | None:
        return None if self.last_sale is None else (utcnow() - self.last_sale).days


@dataclass
class Report:
    start: date
    end: date
    revenue: Decimal
    cost_of_sales: Decimal
    units_sold: int
    purchases: Decimal
    units_received: int
    adjustments: Decimal  # value of stock-count corrections (negative = stock lost)
    products: list[ProductSales] = field(default_factory=list)
    categories: list[CategorySales] = field(default_factory=list)
    slow_moving: list[SlowItem] = field(default_factory=list)
    slow_days: int = SLOW_MOVING_DAYS

    @property
    def profit(self) -> Decimal:
        return self.revenue - self.cost_of_sales

    @property
    def margin(self) -> Decimal | None:
        return _margin(self.profit, self.revenue)

    @property
    def slow_value(self) -> Decimal:
        return sum((i.product.stock_value for i in self.slow_moving), Decimal("0.00"))


def build_report(start: date, end: date, *, slow_days: int = SLOW_MOVING_DAYS) -> Report:
    """Report for the local calendar days start..end (both included)."""
    if start > end:
        start, end = end, start
    since, until = local_day_start_utc(start), local_day_start_utc(end + timedelta(days=1))
    in_range = (StockMovement.created_at >= since, StockMovement.created_at < until)
    units = -StockMovement.quantity_change  # OUT changes are negative

    # Sales per product
    rows = db.session.execute(
        select(StockMovement.product_id,
               func.sum(units),
               func.sum(units * func.coalesce(StockMovement.unit_price, 0)),
               func.sum(units * func.coalesce(StockMovement.unit_cost, 0)))
        .where(StockMovement.type == MovementType.OUT, *in_range)
        .group_by(StockMovement.product_id)
    ).all()
    by_id = {p.id: p for p in db.session.scalars(
        select(Product).where(Product.id.in_([r[0] for r in rows])))} if rows else {}
    products = [ProductSales(by_id[pid], int(u), _money(rev), _money(cost)) for pid, u, rev, cost in rows]
    products.sort(key=lambda s: (s.profit, s.revenue), reverse=True)

    categories: dict[str, CategorySales] = {}
    for s in products:
        c = categories.setdefault(s.product.category or "Uncategorised", CategorySales(
            s.product.category or "Uncategorised"))
        c.units += s.units
        c.revenue += s.revenue
        c.cost += s.cost

    received, purchases = db.session.execute(
        select(func.coalesce(func.sum(StockMovement.quantity_change), 0),
               func.sum(StockMovement.quantity_change * func.coalesce(StockMovement.unit_price, 0)))
        .where(StockMovement.type == MovementType.IN, *in_range)
    ).one()
    adjustments = db.session.scalar(
        select(func.sum(StockMovement.quantity_change * func.coalesce(StockMovement.unit_cost, 0)))
        .where(StockMovement.type == MovementType.ADJUST, *in_range))

    return Report(
        start=start, end=end,
        revenue=sum((s.revenue for s in products), Decimal("0.00")),
        cost_of_sales=sum((s.cost for s in products), Decimal("0.00")),
        units_sold=sum(s.units for s in products),
        purchases=_money(purchases), units_received=int(received),
        adjustments=_money(adjustments),
        products=products,
        categories=sorted(categories.values(), key=lambda c: c.profit, reverse=True),
        slow_moving=slow_moving_stock(slow_days), slow_days=slow_days,
    )


def slow_moving_stock(days: int = SLOW_MOVING_DAYS) -> list[SlowItem]:
    """Products in stock that have not been sold for `days` days (or ever), by stock value."""
    last_sale = (select(StockMovement.product_id, func.max(StockMovement.created_at).label("last"))
                 .where(StockMovement.type == MovementType.OUT)
                 .group_by(StockMovement.product_id).subquery())
    cutoff = utcnow() - timedelta(days=days)
    rows = db.session.execute(
        select(Product, last_sale.c.last)
        .outerjoin(last_sale, last_sale.c.product_id == Product.id)
        .where(Product.quantity > 0, (last_sale.c.last.is_(None)) | (last_sale.c.last < cutoff))
    ).all()
    items = [SlowItem(p, last) for p, last in rows]
    items.sort(key=lambda i: (i.product.stock_value, i.product.quantity), reverse=True)
    return items


# ---------- Date ranges ----------

PRESETS = {
    "this_month": "This month",
    "last_month": "Last month",
    "last_30": "Last 30 days",
    "this_year": "This year",
}


def preset_range(name: str, today: date | None = None) -> tuple[date, date]:
    today = today or to_local(utcnow()).date()
    if name == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if name == "last_30":
        return today - timedelta(days=29), today
    if name == "this_year":
        return today.replace(month=1, day=1), today
    return today.replace(day=1), today  # this_month (default)
