"""Security and correctness fixes: CSV injection, login throttling, atomic imports,
audit trail, timezones, input limits and error pages."""
from datetime import datetime

import pytest
from sqlalchemy import func, select

from app import db
from app.importer import import_products, read_rows
from app.models import MovementType, Product, StockMovement, Supplier
from app.services import InventoryError, create_product, local_day_start_utc, record_movement, update_product

# ---------- CSV export ----------

def test_csv_export_neutralises_formulas(client, user):
    p = create_product({"sku": "f-1", "name": '=HYPERLINK("http://evil.example","x")',
                        "opening_stock": "5"})
    record_movement(p.id, MovementType.OUT, 1, note="+cmd|' /C calc'!A0", user_id=user.id)
    text = client.get("/movements/export.csv").data.decode()
    assert "'=HYPERLINK" in text and "\n=HYPERLINK" not in text and ",=HYPERLINK" not in text
    assert "'+cmd" in text
    assert ",-1," in text  # numbers are untouched: negative quantities stay numbers


# ---------- Login throttling ----------

def test_login_blocked_after_too_many_failures(anon_client, user):
    for _ in range(5):
        r = anon_client.post("/login", data={"username": "tester", "password": "wrong"})
        assert r.status_code == 200
    r = anon_client.post("/login", data={"username": "tester", "password": "correct-horse"})
    assert r.status_code == 429 and b"Too many failed sign-in attempts" in r.data
    assert anon_client.get("/").status_code == 302  # still signed out


def test_successful_login_resets_failures(anon_client, user):
    for _ in range(4):
        anon_client.post("/login", data={"username": "tester", "password": "wrong"})
    r = anon_client.post("/login", data={"username": "tester", "password": "correct-horse"})
    assert r.status_code == 302
    anon_client.post("/logout")
    for _ in range(4):  # the counter started again from zero
        r = anon_client.post("/login", data={"username": "tester", "password": "wrong"})
    assert r.status_code == 200


# ---------- Transactions ----------

def test_failed_import_row_leaves_nothing_behind(app):
    data = b"sku,name,opening_stock,supplier\nBAD-1,,5,Ghost Supplier\nOK-1,Fine,2,Real Supplier\n"
    result = import_products(read_rows(data, "p.csv"))
    assert result.created == 1 and len(result.errors) == 1
    names = set(db.session.scalars(select(Supplier.name)))
    assert names == {"Real Supplier"}  # the failed row did not create its supplier


def test_product_and_opening_stock_saved_together(app):
    p = create_product({"sku": "t-1", "name": "Together", "opening_stock": "3"})
    assert p.quantity == 3
    assert db.session.scalar(select(func.count(StockMovement.id))) == 1


def test_stale_quantity_is_reloaded(app, product):
    """Another connection changes the stock while this session still holds the product
    in memory; record_movement must re-read it instead of using the old value."""
    pid = product.id
    assert product.quantity == 10  # loaded into this session's identity map
    with db.engine.begin() as conn:
        conn.execute(Product.__table__.update().where(Product.id == pid).values(quantity=2))
    with pytest.raises(InventoryError, match="available 2"):
        record_movement(pid, MovementType.OUT, 5)


# ---------- Audit trail ----------

def test_movement_records_signed_in_user(client, user, product):
    client.post("/movements/new", data={"type": "OUT", "product_id": product.id, "quantity": "1"})
    m = db.session.scalar(select(StockMovement).order_by(StockMovement.id.desc()))
    assert m.user_id == user.id
    assert b"tester" in client.get("/movements").data
    assert client.get("/movements/export.csv").data.decode().splitlines()[1].endswith(",tester")


def test_cli_movements_have_no_user(app, product):
    assert product.movements[0].user is None


# ---------- Timezones ----------

def test_local_day_start_in_utc(app):
    # Europe/Belgrade is UTC+1 in winter, UTC+2 in summer
    assert local_day_start_utc(datetime(2026, 1, 15).date()) == datetime(2026, 1, 14, 23, 0)
    assert local_day_start_utc(datetime(2026, 7, 15).date()) == datetime(2026, 7, 14, 22, 0)


def test_date_filter_uses_local_days(client, product):
    m = product.movements[0]
    m.created_at = datetime(2026, 1, 14, 23, 30)  # UTC = 15 Jan 00:30 local time
    db.session.commit()
    csv_15 = client.get("/movements/export.csv?from=2026-01-15&to=2026-01-15").data.decode()
    csv_14 = client.get("/movements/export.csv?from=2026-01-14&to=2026-01-14").data.decode()
    assert len(csv_15.strip().splitlines()) == 2
    assert len(csv_14.strip().splitlines()) == 1


def test_dashboard_chart_buckets_by_local_day(client, product, app):
    from app.models import utcnow
    from app.services import dashboard_stats, to_local
    stats = dashboard_stats()
    today_label = to_local(utcnow()).strftime("%d.%m")
    assert stats.daily[-1][0] == today_label and stats.daily[-1][1] == 10
    assert len(stats.daily) == 14


# ---------- Input limits ----------

@pytest.mark.parametrize("field,value", [("name", "x" * 151), ("category", "c" * 81),
                                         ("unit", "u" * 21), ("reorder_level", "99999999999"),
                                         ("cost_price", "123456789012"), ("cost_price", "NaN")])
def test_product_field_limits(product, field, value):
    data = {"name": "Ok", field: value}
    with pytest.raises(InventoryError):
        update_product(product, data)
    db.session.rollback()


def test_quantity_and_reference_limits(product):
    with pytest.raises(InventoryError, match="too large"):
        record_movement(product.id, MovementType.IN, 10**12)
    with pytest.raises(InventoryError, match="Reference"):
        record_movement(product.id, MovementType.IN, 1, reference="r" * 61)


def test_product_with_history_cannot_be_deleted(app, product):
    from sqlalchemy.exc import IntegrityError
    db.session.delete(product)
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()


# ---------- Error pages ----------

def test_404_page(client):
    r = client.get("/no-such-page")
    assert r.status_code == 404 and b"Page not found" in r.data and b"StockFlow" in r.data


def test_403_page(staff_client):
    r = staff_client.get("/users")
    assert r.status_code == 403 and b"Access denied" in r.data


def test_csrf_error_page_is_friendly():
    from app import create_app
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    r = app.test_client().post("/login", data={"username": "x"})
    assert r.status_code == 400 and b"Reload the page" in r.data


def test_500_page_when_not_debugging(app, client, monkeypatch):
    app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False)
    monkeypatch.setattr("app.routes.dashboard_stats", lambda: 1 / 0)
    r = client.get("/")
    assert r.status_code == 500 and b"Something went wrong" in r.data


def test_movements_page_query_count(client, product):
    """Joined loading: the list does not run one query per movement."""
    for _ in range(15):
        record_movement(product.id, MovementType.IN, 1)
    from sqlalchemy import event
    statements = []
    listener = lambda *a, **k: statements.append(1)  # noqa: E731
    event.listen(db.engine, "before_cursor_execute", listener)
    try:
        assert client.get("/movements").status_code == 200
    finally:
        event.remove(db.engine, "before_cursor_execute", listener)
    assert len(statements) < 10


def test_dashboard_totals(client, product):
    from app.services import dashboard_stats
    create_product({"sku": "v-2", "name": "Two", "cost_price": "2.50", "opening_stock": "4"})
    s = dashboard_stats()
    assert s.product_count == 2 and s.total_units == 14
    assert str(s.stock_value) == "110.00"  # 10 x 10.00 + 4 x 2.50


def test_database_url_uses_psycopg_for_postgres():
    from app import database_url
    assert database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert database_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert database_url("sqlite:///x.db") == "sqlite:///x.db"
    assert database_url("") is None
