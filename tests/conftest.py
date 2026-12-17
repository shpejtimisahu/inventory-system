import pytest

from app import create_app, db
from app.models import Role, User
from app.services import create_product, create_supplier


@pytest.fixture
def app():
    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "test",
        "AUTO_MIGRATE": False,  # create_all() is faster; migrations have their own tests
    })
    with app.app_context():
        yield app
        db.session.remove()
        db.drop_all()


def _make_user(username, role):
    u = User(username=username, role=role)
    u.set_password("correct-horse")
    db.session.add(u)
    db.session.commit()
    return u


def _signed_in(app, user):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = user.id
    return c


@pytest.fixture
def user(app):
    """An admin user."""
    return _make_user("tester", Role.ADMIN)


@pytest.fixture
def staff_user(app):
    return _make_user("worker", Role.STAFF)


@pytest.fixture
def staff_client(app, staff_user):
    """A client signed in as a staff (non-admin) user."""
    return _signed_in(app, staff_user)


@pytest.fixture
def anon_client(app):
    """A client that is not signed in."""
    return app.test_client()


@pytest.fixture
def client(app, user):
    """A client signed in as the admin `user`."""
    return _signed_in(app, user)


@pytest.fixture
def product(app):
    return create_product({"sku": "tst-1", "name": "Test product", "cost_price": "10",
                           "sale_price": "15", "reorder_level": "3", "opening_stock": "10"})


@pytest.fixture
def supplier(app):
    return create_supplier({"name": "ACME"})
