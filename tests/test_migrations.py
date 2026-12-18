"""The migrations must produce the same schema as the models, from scratch and when
upgrading a database created by an older version of the app."""
import os
import sqlite3

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import MetaData, create_engine, inspect, text

from app import create_app, database_url, db
from app.models import Role, User

TEST_DATABASE_URL = database_url(os.environ.get("TEST_DATABASE_URL")) or "sqlite:///:memory:"


def _app(db_path):
    return create_app({"TESTING": True, "SECRET_KEY": "test",
                       "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path}"})


def _schema_diff(app):
    with app.app_context(), db.engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        return compare_metadata(ctx, db.metadata)


def test_migrations_match_models(tmp_path):
    app = _app(tmp_path / "fresh.db")
    assert _schema_diff(app) == []
    with app.app_context():
        assert db.session.scalar(text("SELECT version_num FROM alembic_version")) == "0007"


def test_check_constraints_survive(tmp_path):
    _app(tmp_path / "c.db")
    sql = sqlite3.connect(tmp_path / "c.db").execute(
        "SELECT sql FROM sqlite_master WHERE name = 'products'").fetchone()[0]
    assert "quantity >= 0" in sql


def test_upgrades_database_from_before_migrations(tmp_path):
    """A database made by db.create_all() with users but no roles (an earlier version)."""
    path = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE suppliers (id INTEGER NOT NULL, name VARCHAR(120) NOT NULL, "
                          "email VARCHAR(120), phone VARCHAR(40), created_at DATETIME NOT NULL, "
                          "PRIMARY KEY (id), UNIQUE (name))"))
        conn.execute(text("CREATE TABLE products (id INTEGER NOT NULL, sku VARCHAR(40) NOT NULL, "
                          "name VARCHAR(150) NOT NULL, category VARCHAR(80), unit VARCHAR(20) NOT NULL, "
                          "cost_price NUMERIC(10, 2) NOT NULL, sale_price NUMERIC(10, 2) NOT NULL, "
                          "reorder_level INTEGER NOT NULL, quantity INTEGER NOT NULL, "
                          "created_at DATETIME NOT NULL, PRIMARY KEY (id), "
                          "CONSTRAINT ck_product_quantity_non_negative CHECK (quantity >= 0), "
                          "CONSTRAINT ck_product_reorder_non_negative CHECK (reorder_level >= 0))"))
        conn.execute(text("CREATE UNIQUE INDEX ix_products_sku ON products (sku)"))
        conn.execute(text("CREATE INDEX ix_products_category ON products (category)"))
        conn.execute(text("CREATE TABLE stock_movements (id INTEGER NOT NULL, "
                          "product_id INTEGER NOT NULL REFERENCES products (id), "
                          "supplier_id INTEGER REFERENCES suppliers (id), type VARCHAR(10) NOT NULL, "
                          "quantity_change INTEGER NOT NULL, balance_after INTEGER NOT NULL, "
                          "unit_price NUMERIC(10, 2), reference VARCHAR(60), note TEXT, "
                          "created_at DATETIME NOT NULL, PRIMARY KEY (id), "
                          "CONSTRAINT ck_movement_non_zero CHECK (quantity_change <> 0))"))
        for col in ("product_id", "type", "created_at"):
            conn.execute(text(f"CREATE INDEX ix_stock_movements_{col} ON stock_movements ({col})"))
        conn.execute(text("CREATE TABLE users (id INTEGER NOT NULL, username VARCHAR(80) NOT NULL, "
                          "password_hash VARCHAR(255) NOT NULL, created_at DATETIME NOT NULL, "
                          "PRIMARY KEY (id))"))
        conn.execute(text("CREATE UNIQUE INDEX ix_users_username ON users (username)"))
        conn.execute(text("INSERT INTO users (username, password_hash, created_at) "
                          "VALUES ('old', 'x', '2026-01-01')"))
        conn.execute(text("INSERT INTO products (sku, name, unit, cost_price, sale_price, reorder_level, "
                          "quantity, created_at) VALUES ('P-1', 'Kept', 'pcs', 1, 2, 0, 5, '2026-01-01')"))
    engine.dispose()

    app = _app(path)
    assert _schema_diff(app) == []
    with app.app_context():
        old = db.session.scalar(db.select(User).where(User.username == "old"))
        assert old.role == Role.ADMIN and old.active  # pre-role accounts had full access
        assert db.session.scalar(text("SELECT name FROM products")) == "Kept"
        assert "user_id" in {c["name"] for c in inspect(db.engine).get_columns("stock_movements")}

    # Starting again changes nothing
    assert _schema_diff(_app(path)) == []


def _drop_everything(url):
    engine = create_engine(url)
    meta = MetaData()
    meta.reflect(engine)
    meta.drop_all(engine)  # includes alembic_version
    engine.dispose()


@pytest.mark.skipif(TEST_DATABASE_URL.startswith("sqlite"),
                    reason="needs TEST_DATABASE_URL pointing at a server database (e.g. PostgreSQL)")
def test_migrations_on_server_database():
    """The migrations also build the exact model schema on PostgreSQL."""
    _drop_everything(TEST_DATABASE_URL)
    try:
        app = create_app({"TESTING": True, "SECRET_KEY": "test",
                          "SQLALCHEMY_DATABASE_URI": TEST_DATABASE_URL})
        assert _schema_diff(app) == []
        with app.app_context():
            assert db.session.scalar(text("SELECT version_num FROM alembic_version")) == "0007"
            db.session.remove()
            db.engine.dispose()
    finally:
        _drop_everything(TEST_DATABASE_URL)


def test_old_tokens_marked_as_created_by_owner(tmp_path):
    """Tokens from before 0007 (self-made by any user) show their owner as creator."""
    from app.models import ApiToken
    path = tmp_path / "tokens.db"
    app = _app(path)
    with app.app_context():
        u = User(username="staffer", role=Role.STAFF)
        u.set_password("long-enough")
        db.session.add(u)
        db.session.commit()
        db.session.add(ApiToken.generate(u, "self-made")[0])
        db.session.commit()
        db.engine.dispose()

    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0006'"))
        conn.execute(text("ALTER TABLE api_tokens DROP COLUMN created_by_id"))
    engine.dispose()

    app = _app(path)
    with app.app_context():
        token = db.session.scalar(db.select(ApiToken))
        assert token.created_by_id == token.user_id
        db.engine.dispose()
    assert _schema_diff(app) == []
