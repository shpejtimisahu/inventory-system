"""Database models."""
import hashlib
import secrets
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from . import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Role:
    ADMIN = "admin"  # everything, incl. products, prices, import, suppliers, users
    STAFF = "staff"  # view everything, record stock movements, export

    ALL = (ADMIN, STAFF)
    LABELS = {ADMIN: "Admin", STAFF: "Staff"}


class User(db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)  # stored lowercase
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(10), default=Role.STAFF)
    active: Mapped[bool] = mapped_column(default=True)  # disabled users cannot sign in
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN

    @property
    def role_label(self) -> str:
        return Role.LABELS.get(self.role, self.role)

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def __repr__(self) -> str:
        return f"<User {self.username}>"


class ApiToken(db.Model):
    """A personal access token for the REST API. Acts with its owner's role.

    Only a SHA-256 hash of the token is stored: the plain token is shown once when it
    is created and can never be read back. (A fast hash is fine here because tokens are
    long random strings, unlike passwords.)
    """

    __tablename__ = "api_tokens"

    PREFIX = "sf_"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)  # acts as this user
    # The admin who issued it; NULL = created on the command line (server access)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(80))  # e.g. "Shop integration"
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    hint: Mapped[str] = mapped_column(String(12))  # first characters, to recognise it in the list
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]

    user: Mapped[User] = relationship(foreign_keys=[user_id])
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id])

    @staticmethod
    def hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @classmethod
    def generate(cls, user: User, name: str,
                 created_by: User | None = None) -> tuple["ApiToken", str]:
        """Create a token; returns (record, plain token). Caller adds and commits."""
        plain = cls.PREFIX + secrets.token_urlsafe(32)
        record = cls(user_id=user.id, created_by_id=created_by.id if created_by else None,
                     name=name, token_hash=cls.hash(plain), hint=plain[:10])
        return record, plain

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def __repr__(self) -> str:
        return f"<ApiToken {self.hint}… of user {self.user_id}>"


class MovementType:
    IN = "IN"          # goods received (purchase from supplier)
    OUT = "OUT"        # goods issued (sale / consumption)
    ADJUST = "ADJUST"  # stock count correction

    ALL = (IN, OUT, ADJUST)
    LABELS = {IN: "Stock in", OUT: "Stock out", ADJUST: "Adjustment"}


class Supplier(db.Model):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    email: Mapped[str | None] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    movements: Mapped[list["StockMovement"]] = relationship(back_populates="supplier")

    def __repr__(self) -> str:
        return f"<Supplier {self.name}>"


class Product(db.Model):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_product_quantity_non_negative"),
        CheckConstraint("reorder_level >= 0", name="ck_product_reorder_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(150))
    category: Mapped[str | None] = mapped_column(String(80), index=True)
    unit: Mapped[str] = mapped_column(String(20), default="pcs")
    # Weighted-average purchase cost; recalculated by services.record_movement() on stock in
    cost_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0)
    sale_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0)
    reorder_level: Mapped[int] = mapped_column(default=0)
    # Cached current stock; only ever changed through services.record_movement()
    quantity: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    movements: Mapped[list["StockMovement"]] = relationship(
        back_populates="product",
        order_by="StockMovement.created_at.desc()",
        # No delete cascade: the ledger is immutable, so a product with history can't be
        # deleted (the foreign key refuses it) instead of silently losing its audit trail.
        passive_deletes="all",
    )

    @property
    def is_low_stock(self) -> bool:
        return self.quantity <= self.reorder_level

    @property
    def stock_value(self) -> Decimal:
        return Decimal(self.quantity) * Decimal(self.cost_price or 0)

    def __repr__(self) -> str:
        return f"<Product {self.sku}>"


class StockMovement(db.Model):
    """Immutable ledger entry. Product.quantity == sum(quantity_change)."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint("quantity_change <> 0", name="ck_movement_non_zero"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"))
    # Who recorded it; NULL for CLI imports, demo data and movements made before users existed
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    type: Mapped[str] = mapped_column(String(10), index=True)
    quantity_change: Mapped[int]  # signed: + for IN, - for OUT, +/- for ADJUST
    balance_after: Mapped[int]
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))  # purchase or sale price
    # The product's average cost when the movement was made, so profit (sale price minus
    # cost) stays correct after later purchases change the average.
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    reference: Mapped[str | None] = mapped_column(String(60))  # invoice / order no.
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)

    product: Mapped[Product] = relationship(back_populates="movements")
    supplier: Mapped[Supplier | None] = relationship(back_populates="movements")
    user: Mapped[User | None] = relationship()

    @property
    def type_label(self) -> str:
        return MovementType.LABELS.get(self.type, self.type)

    @property
    def line_total(self) -> Decimal | None:
        if self.unit_price is None:
            return None
        return abs(self.quantity_change) * Decimal(self.unit_price)


class AuditEntry(db.Model):
    """Who did what, and when: sign-ins, users, API tokens, products, suppliers, data resets.

    Append-only: the app never edits or deletes entries. Stock changes are not repeated
    here; the StockMovement ledger already records them with their user.
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    # NULL = the command line or the app itself (e.g. starter data on first start)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(40), index=True)  # see audit.Action
    target: Mapped[str | None] = mapped_column(String(200))      # e.g. "LAP-001 Laptop"
    details: Mapped[dict | None] = mapped_column(JSON)            # e.g. {"changes": {...}}
    ip: Mapped[str | None] = mapped_column(String(45))

    user: Mapped[User | None] = relationship()

    def __repr__(self) -> str:
        return f"<AuditEntry {self.action} {self.target!r}>"
