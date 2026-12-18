"""Business logic. All stock changes go through record_movement()."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from flask import current_app, g, has_request_context
from sqlalchemy import func, select

from . import audit, db
from .models import MovementType, Product, StockMovement, Supplier, utcnow


class InventoryError(ValueError):
    """Raised when a stock operation violates a business rule."""


def _parse_price(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        price = Decimal(str(value).strip())
        if not price.is_finite():
            raise InvalidOperation
        price = price.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise InventoryError("Price must be a number.") from None
    if price < 0:
        raise InventoryError("Price cannot be negative.")
    if price > MAX_PRICE:
        raise InventoryError("Price is too large.")
    return price


MAX_INT = 1_000_000_000  # far above any real stock level; keeps values inside DB integer range
MAX_PRICE = Decimal("99999999.99")  # Numeric(10, 2)


def _parse_int(value, field: str) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise InventoryError(f"{field} must be a whole number.") from None
    if abs(number) > MAX_INT:
        raise InventoryError(f"{field} is too large.")
    return number


CENT = Decimal("0.01")


def weighted_average_cost(stock: int, avg_cost, received: int, price) -> Decimal:
    """New average cost after receiving `received` units at `price` on top of `stock` units
    that cost `avg_cost` each: e.g. 10 x 500 + 10 x 600 -> 550."""
    stock = max(stock, 0)
    if stock == 0:
        return Decimal(price).quantize(CENT)
    total = stock * Decimal(avg_cost or 0) + received * Decimal(price)
    return (total / (stock + received)).quantize(CENT, rounding=ROUND_HALF_UP)


def record_movement(
    product_id: int,
    movement_type: str,
    quantity,
    *,
    unit_price=None,
    supplier_id: int | None = None,
    reference: str | None = None,
    note: str | None = None,
    user_id: int | None = None,
    commit: bool = True,
) -> StockMovement:
    """Record a stock movement and update the product's stock atomically.

    - IN:     quantity > 0, adds to stock
    - OUT:    quantity > 0, removes from stock, cannot go below zero
    - ADJUST: quantity is the *counted* stock; the difference is recorded

    `user_id` defaults to the signed-in user. With commit=False the caller commits,
    so several changes can be saved in one transaction.
    """
    if movement_type not in MovementType.ALL:
        raise InventoryError("Unknown movement type.")

    # Lock the row where the DB supports it (PostgreSQL/MySQL; SQLite locks the whole
    # database on write). populate_existing re-reads the row even if the product is
    # already loaded in this session, so we never calculate from a stale quantity.
    product = db.session.execute(
        select(Product).where(Product.id == product_id).with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if product is None:
        raise InventoryError("Product not found.")

    qty = _parse_int(quantity, "Quantity")
    price = _parse_price(unit_price)
    if reference and len(reference.strip()) > 60:
        raise InventoryError("Reference is too long (max 60 characters).")

    if movement_type == MovementType.ADJUST:
        if qty < 0:
            raise InventoryError("Counted quantity cannot be negative.")
        change = qty - product.quantity
        if change == 0:
            raise InventoryError("Counted quantity equals current stock - nothing to adjust.")
    else:
        if qty <= 0:
            raise InventoryError("Quantity must be greater than zero.")
        change = qty if movement_type == MovementType.IN else -qty

    new_balance = product.quantity + change
    if new_balance < 0:
        raise InventoryError(
            f"Not enough stock for {product.sku}: available {product.quantity}, requested {qty}."
        )

    supplier = None
    if supplier_id:
        if movement_type != MovementType.IN:
            raise InventoryError("A supplier can only be set for stock-in movements.")
        supplier = db.session.get(Supplier, int(supplier_id))
        if supplier is None:
            raise InventoryError("Supplier not found.")

    if price is None:
        price = product.cost_price if movement_type == MovementType.IN else (
            product.sale_price if movement_type == MovementType.OUT else None
        )

    unit_cost = Decimal(product.cost_price or 0)
    if movement_type == MovementType.IN and price is not None:
        unit_cost = price
        product.cost_price = weighted_average_cost(product.quantity, product.cost_price, qty, price)

    movement = StockMovement(
        product=product,
        supplier=supplier,
        type=movement_type,
        quantity_change=change,
        balance_after=new_balance,
        unit_price=price,
        unit_cost=unit_cost,
        reference=(reference or "").strip() or None,
        note=(note or "").strip() or None,
        user_id=user_id if user_id is not None else _current_user_id(),
    )
    product.quantity = new_balance

    db.session.add(movement)
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return movement


def _current_user_id() -> int | None:
    """The signed-in user during a web request; None for CLI commands and scripts."""
    if has_request_context() and g.get("user") is not None:
        return g.user.id
    return None


def create_product(data: dict, *, opening_supplier_id: int | None = None,
                   opening_note: str = "Opening stock", commit: bool = True) -> Product:
    """Create a product and its opening stock-in movement in one transaction."""
    sku = (data.get("sku") or "").strip().upper()
    name = (data.get("name") or "").strip()
    if not sku or not name:
        raise InventoryError("SKU and name are required.")
    if len(sku) > 40 or len(name) > 150:
        raise InventoryError("SKU (max 40) or name (max 150 characters) is too long.")
    if db.session.scalar(select(Product).where(Product.sku == sku)):
        raise InventoryError(f"SKU {sku} already exists.")

    opening = _parse_int(data.get("opening_stock") or 0, "Opening stock")
    if opening < 0:
        raise InventoryError("Opening stock cannot be negative.")

    product = Product(sku=sku, name=name, quantity=0)
    _apply_product_fields(product, data)
    db.session.add(product)
    db.session.flush()  # assigns product.id, nothing is committed yet
    audit.log(audit.Action.PRODUCT_CREATE, _label(product),
              {"cost_price": product.cost_price, "sale_price": product.sale_price,
               "opening_stock": opening})

    if opening:
        record_movement(product.id, MovementType.IN, opening, supplier_id=opening_supplier_id,
                        note=opening_note, commit=False)
    if commit:
        db.session.commit()
    return product


def update_product(product: Product, data: dict) -> Product:
    name = (data.get("name") or "").strip()
    if not name:
        raise InventoryError("Name is required.")
    if len(name) > 150:
        raise InventoryError("Name is too long (max 150 characters).")
    before = _product_fields(product)
    product.name = name
    _apply_product_fields(product, data)
    changed = audit.changes(before, _product_fields(product))
    if changed:
        audit.log(audit.Action.PRODUCT_UPDATE, _label(product), {"changes": changed})
    db.session.commit()
    return product


AUDITED_PRODUCT_FIELDS = ("name", "category", "unit", "cost_price", "sale_price", "reorder_level")


def _product_fields(product: Product) -> dict:
    return {f: getattr(product, f) for f in AUDITED_PRODUCT_FIELDS}


def _label(product: Product) -> str:
    return f"{product.sku} {product.name}"


def _apply_product_fields(product: Product, data: dict) -> None:
    product.category = (data.get("category") or "").strip() or None
    product.unit = (data.get("unit") or "pcs").strip() or "pcs"
    if product.category and len(product.category) > 80:
        raise InventoryError("Category is too long (max 80 characters).")
    if len(product.unit) > 20:
        raise InventoryError("Unit is too long (max 20 characters).")
    product.cost_price = _parse_price(data.get("cost_price")) or Decimal("0")
    product.sale_price = _parse_price(data.get("sale_price")) or Decimal("0")
    reorder = _parse_int(data.get("reorder_level") or 0, "Reorder level")
    if reorder < 0:
        raise InventoryError("Reorder level cannot be negative.")
    product.reorder_level = reorder


def create_supplier(data: dict, *, commit: bool = True) -> Supplier:
    name = (data.get("name") or "").strip()
    if not name:
        raise InventoryError("Supplier name is required.")
    if len(name) > 120:
        raise InventoryError("Supplier name is too long (max 120 characters).")
    if db.session.scalar(select(Supplier).where(func.lower(Supplier.name) == name.lower())):
        raise InventoryError("A supplier with this name already exists.")
    supplier = Supplier(
        name=name,
        email=(data.get("email") or "").strip() or None,
        phone=(data.get("phone") or "").strip() or None,
    )
    db.session.add(supplier)
    audit.log(audit.Action.SUPPLIER_CREATE, name,
              {k: v for k, v in (("email", supplier.email), ("phone", supplier.phone)) if v})
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return supplier


@dataclass
class DashboardStats:
    product_count: int
    total_units: int
    stock_value: Decimal
    low_stock: list
    in_30d: int
    out_30d: int
    recent: list
    daily: list  # [(date_str, in_qty, out_qty)] for last 14 days


def _local_tz() -> ZoneInfo:
    return ZoneInfo(current_app.config["TIMEZONE"])


def to_local(value: datetime) -> datetime:
    """Stored timestamps are naive UTC; convert to the configured local timezone."""
    return value.replace(tzinfo=timezone.utc).astimezone(_local_tz())


def local_day_start_utc(day: date) -> datetime:
    """Midnight at the start of a local calendar day, as naive UTC (how timestamps are stored)."""
    start = datetime.combine(day, time.min, tzinfo=_local_tz())
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def dashboard_stats() -> DashboardStats:
    since_30 = utcnow() - timedelta(days=30)
    product_count, total_units, stock_value = db.session.execute(
        select(func.count(Product.id),
               func.coalesce(func.sum(Product.quantity), 0),
               func.coalesce(func.sum(Product.quantity * Product.cost_price), 0))
    ).one()
    low_stock = db.session.scalars(
        select(Product).where(Product.quantity <= Product.reorder_level)
        .order_by(Product.quantity, Product.name)
    ).all()

    def sum_type(mtype: str) -> int:
        return abs(db.session.scalar(
            select(func.coalesce(func.sum(StockMovement.quantity_change), 0))
            .where(StockMovement.type == mtype, StockMovement.created_at >= since_30)
        ) or 0)

    recent = db.session.scalars(
        select(StockMovement).order_by(StockMovement.created_at.desc()).limit(8)
    ).all()

    # Daily in/out for the chart: the last 14 *local* calendar days (today included)
    today = to_local(utcnow()).date()
    first_day = today - timedelta(days=13)
    rows = db.session.execute(
        select(StockMovement.created_at, StockMovement.type, StockMovement.quantity_change)
        .where(StockMovement.created_at >= local_day_start_utc(first_day),
               StockMovement.type.in_([MovementType.IN, MovementType.OUT]))
    ).all()
    buckets = {first_day + timedelta(days=i): [0, 0] for i in range(14)}
    for created, mtype, change in rows:
        b = buckets.get(to_local(created).date())
        if b is not None:
            b[0 if mtype == MovementType.IN else 1] += abs(change)
    daily = [(d.strftime("%d.%m"), v[0], v[1]) for d, v in sorted(buckets.items())]

    return DashboardStats(
        product_count=product_count,
        total_units=int(total_units),
        stock_value=Decimal(str(stock_value)).quantize(Decimal("0.01")),
        low_stock=low_stock,
        in_30d=sum_type(MovementType.IN),
        out_30d=sum_type(MovementType.OUT),
        recent=recent,
        daily=daily,
    )


def parse_date(value: str | None) -> date | None:
    """Parse a YYYY-MM-DD form value (a local calendar day)."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None
