import pytest
from sqlalchemy import select

from app import db
from app.models import Role, User


@pytest.mark.parametrize("url", ["/products/new", "/products/import",
                                 "/products/import/template.csv", "/users"])
def test_staff_cannot_open_admin_pages(staff_client, url):
    assert staff_client.get(url).status_code == 403


def test_staff_cannot_edit_product(staff_client, product):
    assert staff_client.get(f"/products/{product.id}/edit").status_code == 403
    r = staff_client.post(f"/products/{product.id}/edit", data={"name": "Hacked"})
    assert r.status_code == 403
    assert product.name == "Test product"


def test_staff_cannot_add_supplier(staff_client):
    assert staff_client.get("/suppliers").status_code == 200  # viewing is allowed
    assert staff_client.post("/suppliers", data={"name": "X"}).status_code == 403


def test_staff_can_record_movements_and_export(staff_client, product):
    r = staff_client.post("/movements/new", data={"type": "OUT", "product_id": product.id,
                                                  "quantity": "2"})
    assert r.status_code == 302
    assert product.quantity == 8
    assert staff_client.get("/movements/export.csv").status_code == 200


def test_staff_does_not_see_admin_buttons(staff_client, product):
    html = staff_client.get("/products").data
    assert b"+ New product" not in html and b"Import CSV" not in html
    assert b">Users<" not in staff_client.get("/").data
    assert b">Edit<" not in staff_client.get(f"/products/{product.id}").data


def test_admin_creates_staff_user(client):
    r = client.post("/users", data={"username": "Ana", "password": "long-enough", "role": "staff"})
    assert r.status_code == 302
    ana = db.session.scalar(select(User).where(User.username == "ana"))
    assert ana.role == Role.STAFF and ana.active and ana.check_password("long-enough")


def test_admin_user_validation(client, staff_user):
    r = client.post("/users", data={"username": "worker", "password": "long-enough"})
    assert b"already exists" in r.data
    r = client.post("/users", data={"username": "x", "password": "short"})
    assert b"at least 8" in r.data


def test_admin_changes_role_and_disables(client, staff_user):
    client.post(f"/users/{staff_user.id}/role", data={"role": "admin"})
    db.session.refresh(staff_user)
    assert staff_user.role == Role.ADMIN
    client.post(f"/users/{staff_user.id}/active", data={"active": "0"})
    db.session.refresh(staff_user)
    assert not staff_user.active


def test_disabled_user_is_signed_out_and_cannot_sign_in(app, staff_client, staff_user, anon_client):
    staff_user.active = False
    db.session.commit()
    assert staff_client.get("/").status_code == 302  # session dropped on next request
    r = anon_client.post("/login", data={"username": "worker", "password": "correct-horse"})
    assert b"disabled" in r.data
    assert anon_client.get("/").status_code == 302


def test_admin_cannot_lock_themselves_out(client, user):
    assert client.post(f"/users/{user.id}/role", data={"role": "staff"}).status_code == 400
    assert client.post(f"/users/{user.id}/active", data={"active": "0"}).status_code == 400
    assert user.is_admin and user.active


def test_admin_resets_password(client, staff_user):
    client.post(f"/users/{staff_user.id}/password", data={"password": "brand-new-pass"})
    assert staff_user.check_password("brand-new-pass")


def test_user_changes_own_password(staff_client, staff_user):
    r = staff_client.post("/account/password", data={
        "current_password": "wrong", "new_password": "next-password", "confirm_password": "next-password"})
    assert b"Current password is wrong" in r.data
    r = staff_client.post("/account/password", data={
        "current_password": "correct-horse", "new_password": "next-password",
        "confirm_password": "next-password"})
    assert r.status_code == 302
    assert staff_user.check_password("next-password")


def test_first_cli_user_is_admin_then_staff_by_default(app):
    runner = app.test_cli_runner()
    runner.invoke(args=["create-user", "boss", "--password", "long-enough"])
    runner.invoke(args=["create-user", "helper", "--password", "long-enough"])
    roles = dict(db.session.execute(select(User.username, User.role)).all())
    assert roles == {"boss": Role.ADMIN, "helper": Role.STAFF}
