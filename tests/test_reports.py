"""Weighted-average cost and the Reports page."""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import create_engine, text

from app import create_app, db
from app.models import MovementType, StockMovement, utcnow
from app.reports import build_report, preset_range, slow_moving_stock
from app.services import create_product, record_movement, weighted_average_cost


def _today():
    from app.services import to_local
    return to_local(utcnow()).date()


# ---------- weighted-average cost ----------

def test_weighted_average_example():
    assert weighted_average_cost(10, Decimal("500"), 10, Decimal("600")) == Decimal("550.00")
    assert weighted_average_cost(0, Decimal("500"), 5, Decimal("600")) == Decimal("600.00")


def test_average_cost_follows_purchases(app):
    p = create_product({"sku": "LAP", "name": "Laptop", "cost_price": "500", "sale_price": "800",
                        "opening_stock": "10"})
    record_movement(p.id, MovementType.IN, 10, unit_price="600")
    assert p.cost_price == Decimal("550.00")

    sale = record_movement(p.id, MovementType.OUT, 5)
    assert sale.unit_cost == Decimal("550.00")  # cost of this sale is frozen
    assert p.cost_price == Decimal("550.00")    # selling does not change the average

    record_movement(p.id, MovementType.IN, 5, unit_price="700")  # 15 x 550 + 5 x 700
    assert p.cost_price == Decimal("587.50")
    db.session.refresh(sale)
    assert sale.unit_cost == Decimal("550.00")


def test_sold_out_product_takes_new_price(app):
    p = create_product({"sku": "A", "name": "A", "cost_price": "5", "opening_stock": "2"})
    record_movement(p.id, MovementType.OUT, 2)
    record_movement(p.id, MovementType.IN, 3, unit_price="8")
    assert p.cost_price == Decimal("8.00")


def test_adjustment_uses_average_cost(product):
    m = record_movement(product.id, MovementType.ADJUST, 8)
    assert m.unit_cost == Decimal("10.00") and product.cost_price == Decimal("10.00")


# ---------- report numbers ----------

def _shop(app):
    lap = create_product({"sku": "LAP", "name": "Laptop", "category": "Electronics",
                          "cost_price": "500", "sale_price": "800", "opening_stock": "10"})
    mouse = create_product({"sku": "MOU", "name": "Mouse", "category": "Accessories",
                            "cost_price": "10", "sale_price": "25", "opening_stock": "100"})
    chair = create_product({"sku": "CHR", "name": "Chair", "category": "Furniture",
                            "cost_price": "50", "sale_price": "90", "opening_stock": "4"})
    record_movement(lap.id, MovementType.OUT, 2)                   # 1600 revenue, 1000 cost
    record_movement(mouse.id, MovementType.OUT, 10, unit_price="20")  # 200 revenue, 100 cost
    record_movement(mouse.id, MovementType.ADJUST, 88)              # 2 lost: -20
    return lap, mouse, chair


def test_report_totals(app):
    _shop(app)
    today = _today()
    r = build_report(today, today)
    assert r.revenue == Decimal("1800.00")
    assert r.cost_of_sales == Decimal("1100.00")
    assert r.profit == Decimal("700.00")
    assert r.margin == Decimal("38.9")
    assert r.units_sold == 12
    assert r.purchases == Decimal("6200.00") and r.units_received == 114
    assert r.adjustments == Decimal("-20.00")

    assert [s.product.sku for s in r.products] == ["LAP", "MOU"]  # by profit
    assert r.products[0].profit == Decimal("600.00") and r.products[0].margin == Decimal("37.5")
    assert [(c.name, c.profit) for c in r.categories] == [("Electronics", Decimal("600.00")),
                                                          ("Accessories", Decimal("100.00"))]


def test_report_ignores_other_days(app):
    _shop(app)
    yesterday = _today() - timedelta(days=1)
    r = build_report(yesterday, yesterday)
    assert r.revenue == 0 and r.products == [] and r.margin is None


def test_report_swaps_reversed_dates(app):
    r = build_report(date(2026, 3, 31), date(2026, 3, 1))
    assert (r.start, r.end) == (date(2026, 3, 1), date(2026, 3, 31))


def test_slow_moving_stock(app):
    lap, mouse, chair = _shop(app)
    # Chair was never sold; the laptop's last sale is backdated beyond the window
    old = db.session.scalar(db.select(StockMovement).where(
        StockMovement.product_id == lap.id, StockMovement.type == MovementType.OUT))
    old.created_at = utcnow() - timedelta(days=120)
    db.session.commit()

    items = slow_moving_stock(90)
    assert [i.product.sku for i in items] == ["LAP", "CHR"]  # by stock value: 4000, 200
    assert items[0].days_since_sale == 120 and items[1].last_sale is None


def test_presets():
    today = date(2026, 3, 15)
    assert preset_range("this_month", today) == (date(2026, 3, 1), today)
    assert preset_range("last_month", today) == (date(2026, 2, 1), date(2026, 2, 28))
    assert preset_range("last_30", today) == (date(2026, 2, 14), today)
    assert preset_range("this_year", today) == (date(2026, 1, 1), today)
    assert preset_range("nonsense", today) == (date(2026, 3, 1), today)
    assert preset_range("last_month", date(2026, 1, 10)) == (date(2025, 12, 1), date(2025, 12, 31))


# ---------- page ----------

def test_reports_page(client, app):
    _shop(app)
    r = client.get("/reports")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "Gross profit" in html and "Laptop" in html and "Chair" in html


def test_reports_page_custom_range_and_empty(client, app):
    r = client.get("/reports?from=2020-01-01&to=2020-01-31")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "01.01.2020" in html and "No sales in this period." in html


def test_reports_are_admin_only(staff_client):
    assert staff_client.get("/reports").status_code == 403
    assert staff_client.get("/reports/export").status_code == 403


def test_reports_export_csv(client, app):
    _shop(app)
    r = client.get("/reports/export?preset=this_month")
    assert r.mimetype == "text/csv"
    lines = r.get_data(as_text=True).splitlines()
    assert lines[0].startswith("SKU,Product")
    assert lines[1].startswith("LAP,Laptop,Electronics,2,1600.00,1000.00,600.00")
    assert lines[-1].startswith(",Total,,12,1800.00,1100.00,700.00")


# ---------- migration backfill ----------

def test_migration_backfills_unit_cost(tmp_path):
    """Movements recorded before 0006 get their average cost from the history."""
    path = tmp_path / "old.db"
    app = create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{path}"})
    with app.app_context():
        p = create_product({"sku": "P", "name": "P", "cost_price": "10", "opening_stock": "10"})
        record_movement(p.id, MovementType.IN, 10, unit_price="20")
        record_movement(p.id, MovementType.OUT, 4, unit_price="30")
        db.engine.dispose()

    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:  # make it look like a database from before 0006
        conn.execute(text("UPDATE stock_movements SET unit_cost = NULL"))
        conn.execute(text("UPDATE alembic_version SET version_num = '0005'"))
        conn.execute(text("ALTER TABLE stock_movements DROP COLUMN unit_cost"))
    engine.dispose()

    app = create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{path}"})
    with app.app_context():
        costs = db.session.execute(text("SELECT type, unit_cost FROM stock_movements ORDER BY id")).all()
        assert [(t, Decimal(str(c))) for t, c in costs] == [
            ("IN", Decimal("10")), ("IN", Decimal("20")), ("OUT", Decimal("15"))]
        db.engine.dispose()


def test_money_filter_negative(app):
    money = app.jinja_env.filters["money"]
    assert money(Decimal("-33.3")) == "-€33.30" and money(1234.5) == "€1,234.50"
