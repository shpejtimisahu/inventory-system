"""Audit log: what gets recorded, and who can see it."""
from sqlalchemy import select

from app import db
from app.audit import Action
from app.models import ApiToken, AuditEntry, Role, User
from app.services import update_product


def _entries(action=None):
    stmt = select(AuditEntry).order_by(AuditEntry.id)
    if action:
        stmt = stmt.where(AuditEntry.action == action)
    return db.session.scalars(stmt).all()


def _one(action):
    entries = _entries(action)
    assert len(entries) == 1, [e.action for e in _entries()]
    return entries[0]


# ---------- products and suppliers ----------

def test_product_create_is_logged(client, user):
    client.post("/products/new", data={"sku": "lap-9", "name": "Laptop", "cost_price": "500",
                                       "sale_price": "800", "opening_stock": "3"})
    e = _one(Action.PRODUCT_CREATE)
    assert e.user_id == user.id and e.target == "LAP-9 Laptop"
    assert e.details == {"cost_price": "500.00", "sale_price": "800.00", "opening_stock": 3}
    assert e.ip == "127.0.0.1"


def test_price_change_records_old_and_new(client, user, product):
    client.post(f"/products/{product.id}/edit",
                data={"name": "Test product", "cost_price": "10", "sale_price": "14.50",
                      "reorder_level": "3", "unit": "pcs"})
    e = _one(Action.PRODUCT_UPDATE)
    assert e.details == {"changes": {"sale_price": ["15.00", "14.50"]}}
    assert e.user_id == user.id


def test_saving_without_changes_logs_nothing(app, product):
    update_product(product, {"name": "Test product", "cost_price": "10", "sale_price": "15",
                             "reorder_level": "3", "unit": "pcs"})
    assert _entries(Action.PRODUCT_UPDATE) == []


def test_failed_edit_logs_nothing(client, product):
    client.post(f"/products/{product.id}/edit", data={"name": "", "sale_price": "1"})
    assert _entries(Action.PRODUCT_UPDATE) == []


def test_supplier_create_is_logged(client):
    client.post("/suppliers", data={"name": "Big Supplier", "email": "a@b.example"})
    e = _one(Action.SUPPLIER_CREATE)
    assert e.target == "Big Supplier" and e.details == {"email": "a@b.example"}


def test_api_changes_are_logged_with_token_user(app, user):
    record, plain = ApiToken.generate(user, "Shop")
    db.session.add(record)
    db.session.commit()
    c = app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {plain}"
    r = c.post("/api/v1/products", json={"sku": "API-1", "name": "From API", "sale_price": "5"})
    assert r.status_code == 201
    r = c.patch(f"/api/v1/products/{r.get_json()['id']}", json={"sale_price": "6"})
    assert r.status_code == 200
    assert _one(Action.PRODUCT_CREATE).user_id == user.id
    e = _one(Action.PRODUCT_UPDATE)
    assert e.user_id == user.id and e.details == {"changes": {"sale_price": ["5.00", "6.00"]}}


# ---------- users ----------

def test_user_management_is_logged(client, user):
    client.post("/users", data={"username": "Ana", "password": "long-enough", "role": "staff"})
    ana = db.session.scalar(select(User).where(User.username == "ana"))
    client.post(f"/users/{ana.id}/role", data={"role": "admin"})
    client.post(f"/users/{ana.id}/role", data={"role": "admin"})  # no change: not logged again
    client.post(f"/users/{ana.id}/active", data={"active": "0"})
    client.post(f"/users/{ana.id}/password", data={"password": "another-pass"})

    assert [e.action for e in _entries()] == [Action.USER_CREATE, Action.USER_ROLE,
                                              Action.USER_STATUS, Action.USER_PASSWORD_RESET]
    assert _one(Action.USER_ROLE).details == {"changes": {"role": ["staff", "admin"]}}
    assert _one(Action.USER_STATUS).details == {"changes": {"status": ["enabled", "disabled"]}}
    assert all(e.user_id == user.id and e.target == "ana" for e in _entries())


def test_passwords_are_never_logged(client, user):
    client.post("/users", data={"username": "ana", "password": "secret-one-1", "role": "staff"})
    ana = db.session.scalar(select(User).where(User.username == "ana"))
    client.post(f"/users/{ana.id}/password", data={"password": "secret-two-2"})
    client.post("/account/password", data={"current_password": "correct-horse",
                                           "new_password": "secret-three-3",
                                           "confirm_password": "secret-three-3"})
    assert _one(Action.PASSWORD_CHANGE).target == "tester"
    text = repr([(e.target, e.details) for e in _entries()])
    assert "secret" not in text


# ---------- sign-in ----------

def test_sign_ins_are_logged(anon_client, user):
    anon_client.post("/login", data={"username": "tester", "password": "wrong"})
    anon_client.post("/login", data={"username": "nobody", "password": "x"})
    anon_client.post("/login", data={"username": "tester", "password": "correct-horse"})
    failed = _entries(Action.LOGIN_FAILED)
    assert [(e.target, e.details["reason"], e.user_id) for e in failed] == [
        ("tester", "wrong password", None), ("nobody", "unknown user", None)]
    ok = _one(Action.LOGIN)
    assert ok.user_id == user.id and ok.ip == "127.0.0.1"


def test_disabled_account_sign_in_is_logged(anon_client, staff_user):
    staff_user.active = False
    db.session.commit()
    anon_client.post("/login", data={"username": "worker", "password": "correct-horse"})
    assert _one(Action.LOGIN_FAILED).details == {"reason": "account disabled"}


# ---------- API tokens ----------

def test_token_create_and_revoke_are_logged(client, staff_user):
    client.post("/account/tokens", data={"name": "Cash register", "user_id": staff_user.id})
    created = _one(Action.TOKEN_CREATE)
    assert created.target == "Cash register"
    assert created.details["acts_as"] == "worker" and created.details["role"] == Role.STAFF
    token = db.session.scalar(select(ApiToken))
    assert created.details["token"] == token.hint + "…"  # only the public hint, never the token

    client.post(f"/account/tokens/{token.id}/revoke")
    assert _one(Action.TOKEN_REVOKE).details["acts_as"] == "worker"


# ---------- command line ----------

def test_cli_actions_are_logged_without_user(app, user):
    runner = app.test_cli_runner()
    runner.invoke(args=["create-user", "bob", "--password", "long-enough"])
    runner.invoke(args=["set-password", "bob", "--password", "long-enough-2"])
    runner.invoke(args=["create-token", "bob", "Job"])
    runner.invoke(args=["reset-db", "--yes", "--empty"])
    actions = [(e.action, e.user_id, e.ip) for e in _entries()]
    assert actions == [(Action.USER_CREATE, None, None), (Action.USER_PASSWORD_RESET, None, None),
                       (Action.TOKEN_CREATE, None, None), (Action.DATA_RESET, None, None)]


def test_reset_keeps_the_audit_log(app, product):
    app.test_cli_runner().invoke(args=["reset-db", "--yes", "--empty"])
    assert _entries(Action.PRODUCT_CREATE)  # the log survives deleting the inventory


# ---------- the page ----------

def test_audit_page_shows_entries(client, product):
    client.post(f"/products/{product.id}/edit",
                data={"name": "Renamed", "cost_price": "10", "sale_price": "15",
                      "reorder_level": "3", "unit": "pcs"})
    html = client.get("/audit").get_data(as_text=True)
    assert "Edited product" in html and "Test product" in html and "<strong>Renamed</strong>" in html


def test_audit_page_filters(client, user, product):
    client.post("/suppliers", data={"name": "ACME 2"})
    html = client.get("/audit?group=supplier").get_data(as_text=True)
    assert "ACME 2" in html and "Created product" not in html
    html = client.get("/audit?user_id=none").get_data(as_text=True)  # fixture product: no user
    assert "Created product" in html and "ACME 2" not in html
    html = client.get(f"/audit?user_id={user.id}&q=acme").get_data(as_text=True)
    assert "ACME 2" in html
    html = client.get("/audit?from=2020-01-01&to=2020-01-02").get_data(as_text=True)
    assert "Nothing recorded for these filters" in html


def test_audit_page_is_admin_only(staff_client):
    assert staff_client.get("/audit").status_code == 403
    assert b'href="/audit"' not in staff_client.get("/").data
