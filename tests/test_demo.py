"""Public demo mode (DEMO_MODE=1)."""
import pytest
from sqlalchemy import func, select

from app import create_app, db
from app.demo import DEMO_PASSWORD, DEMO_USERNAME
from app.models import Product, Role, User


@pytest.fixture
def demo_app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "test", "DEMO_MODE": True,
                      "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'demo.db'}"})
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def demo_client(demo_app):
    c = demo_app.test_client()
    with c.session_transaction() as s:
        s["_csrf"] = "t"
    r = c.post("/login", data={"username": DEMO_USERNAME, "password": DEMO_PASSWORD, "_csrf": "t"})
    assert r.status_code == 302
    with c.session_transaction() as s:
        s["_csrf"] = "t"  # signing in starts a new session
    return c


def test_demo_start_creates_admin_and_data(demo_app):
    with demo_app.app_context():
        user = db.session.scalar(select(User).where(User.username == DEMO_USERNAME))
        assert user.role == Role.ADMIN and user.active
        assert db.session.scalar(select(func.count(Product.id))) == 10


def test_login_page_shows_demo_account(demo_app):
    html = demo_app.test_client().get("/login").data.decode()
    assert DEMO_USERNAME in html and DEMO_PASSWORD in html


def test_demo_admin_sees_admin_pages(demo_client):
    for path in ("/reports", "/audit", "/users"):
        r = demo_client.get(path)
        assert r.status_code == 200 and b"Public demo" in r.data


def test_demo_blocks_password_and_user_changes(demo_app, demo_client):
    r = demo_client.post("/account/password", data={
        "current_password": DEMO_PASSWORD, "new_password": "hijacked1",
        "confirm_password": "hijacked1", "_csrf": "t"}, follow_redirects=True)
    assert b"public demo" in r.data
    demo_client.post("/users", data={"username": "x", "password": "longenough", "_csrf": "t"})
    with demo_app.app_context():
        uid = db.session.scalar(select(User.id).where(User.username == DEMO_USERNAME))
    demo_client.post(f"/users/{uid}/password", data={"password": "hijacked1", "_csrf": "t"})
    with demo_app.app_context():
        assert db.session.scalar(select(func.count(User.id))) == 1
        assert db.session.get(User, uid).check_password(DEMO_PASSWORD)


def test_demo_still_allows_stock_changes(demo_client):
    r = demo_client.get("/movements/new")
    assert r.status_code == 200


def test_restart_repairs_demo_account_and_keeps_data(demo_app, tmp_path):
    with demo_app.app_context():
        user = db.session.scalar(select(User).where(User.username == DEMO_USERNAME))
        user.set_password("changed-elsewhere")
        user.active = False
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
    again = create_app({"TESTING": True, "SECRET_KEY": "test", "DEMO_MODE": True,
                        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'demo.db'}"})
    with again.app_context():
        user = db.session.scalar(select(User).where(User.username == DEMO_USERNAME))
        assert user.active and user.check_password(DEMO_PASSWORD)
        assert db.session.scalar(select(func.count(Product.id))) == 10  # not seeded twice
        db.session.remove()
        db.engine.dispose()


def test_normal_mode_has_no_demo(anon_client):
    assert b"Demo account" not in anon_client.get("/login").data
