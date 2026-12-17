"""The `flask ...` command-line tools."""
from sqlalchemy import func, select

from app import db
from app.models import Product, StockMovement, User


def _run(app, *args, **kwargs):
    return app.test_cli_runner().invoke(args=list(args), **kwargs)


def test_seed_creates_consistent_demo_data(app):
    r = _run(app, "seed")
    assert r.exit_code == 0 and r.output.startswith("Seeded")
    assert db.session.scalar(select(func.count(Product.id))) > 0
    assert db.session.scalar(select(func.count(StockMovement.id))) > 0

    r = _run(app, "check-stock")
    assert "All stock levels consistent." in r.output

    # A second run does not duplicate anything
    r = _run(app, "seed")
    assert "already has data" in r.output


def test_check_stock_reports_mismatch(app, product):
    product.quantity = 99  # cached value no longer matches the ledger
    db.session.commit()
    r = _run(app, "check-stock")
    assert "MISMATCH TST-1" in r.output and "1 mismatches found." in r.output


def test_reset_db_keeps_users(app, user, product):
    r = _run(app, "reset-db", "--yes", "--empty")
    assert r.exit_code == 0 and "user accounts kept" in r.output
    assert db.session.scalar(select(func.count(Product.id))) == 0
    assert db.session.scalar(select(User).where(User.username == "tester")) is not None


def test_reset_db_reloads_starter_data(app):
    r = _run(app, "reset-db", "--yes")
    assert r.exit_code == 0 and "Starter data:" in r.output
    assert db.session.scalar(select(func.count(Product.id))) > 0


def test_reset_db_asks_for_confirmation(app, product):
    r = _run(app, "reset-db", input="n\n")
    assert r.exit_code != 0
    assert db.session.scalar(select(func.count(Product.id))) == 1


def test_import_products(app, tmp_path):
    f = tmp_path / "p.csv"
    f.write_text("sku,name,cost_price,sale_price\nCLI-1,From the CLI,1,2\n", encoding="utf-8")
    r = _run(app, "import-products", str(f))
    assert r.exit_code == 0
    assert db.session.scalar(select(Product).where(Product.sku == "CLI-1")) is not None


def test_import_products_rejects_bad_file(app, tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("nothing", encoding="utf-8")
    r = _run(app, "import-products", str(f))
    assert r.exit_code != 0 and "Error" in r.output


def test_set_password(app, user):
    r = _run(app, "set-password", "Tester", "--password", "a-new-password")
    assert r.exit_code == 0
    db.session.refresh(user)
    assert user.check_password("a-new-password")


def test_set_password_errors(app, user):
    assert "No user 'ghost'" in _run(app, "set-password", "ghost", "--password", "long-enough").output
    assert _run(app, "set-password", "tester", "--password", "short").exit_code != 0


def test_create_token_errors(app, user):
    assert "No active user" in _run(app, "create-token", "ghost", "Job").output
    assert "NAME is required" in _run(app, "create-token", "tester", "  ").output
