"""CLI commands: seed, import-products, reset-db, create-user, set-password, check-stock."""
import contextlib
import random
from datetime import timedelta
from pathlib import Path

import click
from sqlalchemy import func, select

from . import audit, db
from .models import MovementType, Product, StockMovement, Supplier, utcnow
from .services import CENT, InventoryError, create_product, create_supplier, record_movement

STARTER_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

SAMPLE_PRODUCTS = [
    ("LAP-001", "Laptop Lenovo ThinkPad E14", "Electronics", 520, 699, 5),
    ("MON-024", "Monitor Dell 24\"", "Electronics", 115, 159, 8),
    ("KEY-101", "Mechanical Keyboard", "Accessories", 38, 59, 10),
    ("MOU-210", "Wireless Mouse Logitech", "Accessories", 14, 24.9, 15),
    ("CAB-HD2", "HDMI Cable 2m", "Cables", 3.2, 7.5, 30),
    ("CAB-USC", "USB-C Cable 1m", "Cables", 2.5, 6.9, 30),
    ("PAP-A4", "Copy Paper A4 (500 sheets)", "Office", 3.9, 5.5, 40),
    ("TON-HP", "Toner HP 85A", "Office", 28, 45, 6),
    ("CHR-ERG", "Ergonomic Office Chair", "Furniture", 95, 149, 3),
    ("DSK-140", "Desk 140x70", "Furniture", 110, 179, 2),
]
SAMPLE_SUPPLIERS = [
    ("TechDistribution Sh.p.k", "orders@techdist.example", "+383 44 111 222"),
    ("Office Supplies Prishtina", "sales@officesupplies.example", "+383 49 333 444"),
    ("Furniture Balkan", "info@furniturebalkan.example", "+355 69 555 6666"),
]


def _reset_inventory_tables():
    """Drop and recreate products, suppliers and movements; user accounts are kept."""
    tables = [StockMovement.__table__, Product.__table__, Supplier.__table__]
    db.session.remove()
    db.metadata.drop_all(db.engine, tables=tables)
    db.metadata.create_all(db.engine, tables=tables)
    audit.log(audit.Action.DATA_RESET, "Products, suppliers and stock movements",
              {"via": "command line"}, commit=True)


def seed_demo_data() -> tuple[int, int, int]:
    """Fill an empty database with realistic demo data (60 days of movements).

    Returns the number of products, suppliers and movements. Used by `flask seed` and
    by the public demo (DEMO_MODE=1).
    """
    random.seed(42)
    suppliers = [create_supplier({"name": n, "email": e, "phone": p})
                 for n, e, p in SAMPLE_SUPPLIERS]
    products = []
    for sku, name, cat, cost, sale, reorder in SAMPLE_PRODUCTS:
        products.append(create_product({
            "sku": sku, "name": name, "category": cat, "unit": "pcs",
            "cost_price": cost, "sale_price": sale, "reorder_level": reorder,
        }))

    base_cost = {p.id: p.cost_price for p in products}  # purchase prices vary around it
    supplier_for = {"Electronics": 0, "Accessories": 0, "Cables": 0,
                    "Office": 1, "Furniture": 2}
    now = utcnow()
    start = (now - timedelta(days=60)).replace(hour=0, minute=0, second=0, microsecond=0)
    latest = now - timedelta(hours=2)  # never create movements in the future

    for day in range(61):
        for p in products:
            ts = min(latest, start + timedelta(days=day, hours=random.randint(7, 16),
                                               minutes=random.randint(0, 59)))
            # Restock when low, or on the first day
            if day == 0 or (p.quantity <= p.reorder_level and random.random() < 0.6):
                qty = p.reorder_level * random.randint(2, 4) + random.randint(1, 5)
                price = (base_cost[p.id] * random.randint(92, 108) / 100).quantize(CENT)
                m = record_movement(p.id, MovementType.IN, qty, unit_price=price,
                                    supplier_id=suppliers[supplier_for[p.category]].id,
                                    reference=f"PO-{1000 + day}{p.id}")
                m.created_at = ts
            elif random.random() < 0.45 and p.quantity > 0:
                qty = random.randint(1, max(1, min(p.quantity, p.reorder_level // 2 + 2)))
                m = record_movement(p.id, MovementType.OUT, qty,
                                    reference=f"INV-{2000 + day}{p.id}")
                m.created_at = min(latest, ts + timedelta(hours=1))
        db.session.commit()

    # A couple of stock-count adjustments
    for p in random.sample(products, 2):
        with contextlib.suppress(InventoryError):  # e.g. already at 0: nothing to adjust
            record_movement(p.id, MovementType.ADJUST, max(0, p.quantity - 1),
                            note="Monthly stock count - 1 unit damaged")

    # Make a few products deliberately low so the dashboard alert is visible
    for p in products[-3:]:
        if p.quantity > p.reorder_level:
            record_movement(p.id, MovementType.OUT, p.quantity - p.reorder_level + 1,
                            reference="INV-BULK", note="Bulk order")

    return (len(products), len(suppliers),
            db.session.scalar(select(func.count(StockMovement.id))))


def register_cli(app):
    @app.cli.command("seed")
    @click.option("--reset", is_flag=True, help="Drop all data first.")
    def seed(reset):
        """Fill the database with realistic demo data (60 days of movements)."""
        if reset:
            _reset_inventory_tables()
        if db.session.scalar(select(func.count(Product.id))):
            click.echo("Database already has data. Use --reset to start over.")
            return

        products, suppliers, movements = seed_demo_data()
        audit.log(audit.Action.DATA_SEED, f"{products} products, {suppliers} suppliers",
                  {"via": "command line"}, commit=True)
        click.echo(f"Seeded {products} products, {suppliers} suppliers, {movements} movements.")

    @app.cli.command("import-products")
    @click.argument("path", type=click.Path(exists=True, dir_okay=False))
    def import_products_cmd(path):
        """Import products from a .csv or .xlsx file."""
        from .importer import import_file
        try:
            result = import_file(path)
        except InventoryError as e:
            raise click.ClickException(str(e))
        click.echo(result.summary())
        for err in result.errors:
            click.echo(f"  {err}")

    @app.cli.command("reset-db")
    @click.option("--empty", is_flag=True, help="Do not load data/products.csv afterwards.")
    @click.confirmation_option(prompt="This deletes ALL products, suppliers and movements. Continue?")
    def reset_db(empty):
        """Delete all data and (by default) reload the starter products from data/."""
        from .importer import load_starter_data
        _reset_inventory_tables()
        click.echo("Inventory data cleared (user accounts kept).")
        if not empty:
            result = load_starter_data(STARTER_DATA_DIR)
            click.echo(f"Starter data: {result.summary()}" if result else "No data/products.csv found.")

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--role", type=click.Choice(["admin", "staff"]), default=None,
                  help="Default: staff (the very first user is always admin).")
    @click.password_option(help="Prompted for if not given.")
    def create_user_cmd(username, role, password):
        """Create a user who can sign in to the web app."""
        from .models import Role, User
        from .users import UserError, create_user
        if db.session.scalar(select(func.count(User.id))) == 0:
            role = Role.ADMIN  # someone has to be able to manage users
        try:
            user = create_user(username, password, role or Role.STAFF)
        except UserError as e:
            raise click.ClickException(str(e))
        click.echo(f"User '{user.username}' created ({user.role_label}).")

    @app.cli.command("set-password")
    @click.argument("username")
    @click.password_option(help="Prompted for if not given.")
    def set_password(username, password):
        """Change an existing user's password."""
        from .auth import validate_new_user
        from .models import User
        username = username.strip().lower()
        error = validate_new_user(username, password)
        if error:
            raise click.ClickException(error)
        user = db.session.scalar(select(User).where(User.username == username))
        if user is None:
            raise click.ClickException(f"No user '{username}'.")
        user.set_password(password)
        audit.log(audit.Action.USER_PASSWORD_RESET, username, {"via": "command line"})
        db.session.commit()
        click.echo(f"Password for '{username}' updated.")

    @app.cli.command("create-token")
    @click.argument("username")
    @click.argument("name")
    def create_token(username, name):
        """Create an API token for USERNAME, called NAME (e.g. "Shop integration")."""
        from .models import ApiToken, User
        user = db.session.scalar(select(User).where(User.username == username.strip().lower()))
        if user is None or not user.active:
            raise click.ClickException(f"No active user '{username}'.")
        name = name.strip()
        if not name or len(name) > 80:
            raise click.ClickException("NAME is required (max 80 characters).")
        record, plain = ApiToken.generate(user, name)
        db.session.add(record)
        audit.log(audit.Action.TOKEN_CREATE, name, {"acts_as": user.username, "role": user.role,
                                                    "token": record.hint + "…", "via": "command line"})
        db.session.commit()
        click.echo(f"Token for '{user.username}' ({user.role_label}). Copy it now, it is not shown again:")
        click.echo(plain)

    @app.cli.command("check-stock")
    def check_stock():
        """Verify cached product quantities match the movement ledger."""
        bad = 0
        for p in db.session.scalars(select(Product)):
            ledger = db.session.scalar(
                select(func.coalesce(func.sum(StockMovement.quantity_change), 0))
                .where(StockMovement.product_id == p.id))
            if ledger != p.quantity:
                bad += 1
                click.echo(f"MISMATCH {p.sku}: cached={p.quantity} ledger={ledger}")
        click.echo("All stock levels consistent." if not bad else f"{bad} mismatches found.")
