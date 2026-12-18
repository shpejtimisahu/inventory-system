"""REST API: token auth, roles, products, movements, suppliers, errors and docs."""
import pytest
from sqlalchemy import select

from app import db
from app.models import ApiToken, StockMovement


def _token(user, name="test"):
    record, plain = ApiToken.generate(user, name)
    db.session.add(record)
    db.session.commit()
    return plain


@pytest.fixture
def admin_api(app, user):
    c = app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {_token(user)}"
    return c


@pytest.fixture
def staff_api(app, staff_user):
    c = app.test_client()
    c.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {_token(staff_user)}"
    return c


# ---------- Authentication ----------

def test_requires_token(anon_client):
    r = anon_client.get("/api/v1/products")
    assert r.status_code == 401
    assert r.get_json()["message"].startswith("Missing API token")
    assert r.headers["WWW-Authenticate"].startswith("Bearer")


def test_session_cookie_is_not_accepted(client):
    """A signed-in browser can't use the API without a token (no CSRF via the API)."""
    assert client.get("/api/v1/me").status_code == 401


def test_me(admin_api):
    r = admin_api.get("/api/v1/me")
    assert r.status_code == 200 and r.get_json() == {"id": 1, "username": "tester", "role": "admin"}


def test_revoked_token_rejected(app, user):
    from app.models import utcnow
    plain = _token(user)
    record = db.session.scalar(select(ApiToken))
    record.revoked_at = utcnow()
    db.session.commit()
    r = app.test_client().get("/api/v1/me", headers={"Authorization": f"Bearer {plain}"})
    assert r.status_code == 401


def test_disabled_user_token_rejected(app, staff_user, staff_api):
    staff_user.active = False
    db.session.commit()
    assert staff_api.get("/api/v1/me").status_code == 401


def test_token_stored_only_as_hash(app, user):
    plain = _token(user)
    record = db.session.scalar(select(ApiToken))
    assert plain not in (record.token_hash, record.hint) and record.token_hash == ApiToken.hash(plain)
    assert plain.startswith("sf_") and len(plain) > 40


def test_last_used_is_recorded(admin_api):
    admin_api.get("/api/v1/me")
    assert db.session.scalar(select(ApiToken)).last_used_at is not None


# ---------- Products ----------

def test_list_products_with_pagination(admin_api, product):
    r = admin_api.get("/api/v1/products?page=1&page_size=10")
    assert r.status_code == 200
    body = r.get_json()
    assert body[0]["sku"] == "TST-1" and body[0]["quantity"] == 10
    assert body[0]["cost_price"] == "10.00"  # money as string, no float rounding
    assert '"total": 1' in r.headers["X-Pagination"]


def test_product_filters(admin_api, product):
    assert len(admin_api.get("/api/v1/products?sku=tst-1").get_json()) == 1
    assert admin_api.get("/api/v1/products?q=nothing-like-this").get_json() == []
    assert admin_api.get("/api/v1/products?low_stock=true").get_json() == []


def test_get_product_and_404(admin_api, product):
    assert admin_api.get(f"/api/v1/products/{product.id}").get_json()["name"] == "Test product"
    r = admin_api.get("/api/v1/products/999")
    assert r.status_code == 404 and r.is_json


def test_admin_creates_and_updates_product(admin_api):
    r = admin_api.post("/api/v1/products", json={"sku": "api-1", "name": "From API",
                                                  "cost_price": "4.20", "opening_stock": 6})
    assert r.status_code == 201
    p = r.get_json()
    assert p["sku"] == "API-1" and p["quantity"] == 6 and p["stock_value"] == "25.20"
    r = admin_api.patch(f"/api/v1/products/{p['id']}", json={"sale_price": "9.90"})
    assert r.status_code == 200
    assert r.get_json()["sale_price"] == "9.90" and r.get_json()["cost_price"] == "4.20"


def test_duplicate_sku_is_409(admin_api, product):
    r = admin_api.post("/api/v1/products", json={"sku": "TST-1", "name": "Dup"})
    assert r.status_code == 409 and "already exists" in r.get_json()["message"]


def test_validation_errors_are_422_with_details(admin_api):
    r = admin_api.post("/api/v1/products", json={"name": "No SKU", "reorder_level": -1})
    assert r.status_code == 422
    errors = r.get_json()["errors"]["json"]
    assert "sku" in errors and "reorder_level" in errors


def test_staff_cannot_change_catalogue(staff_api, product):
    assert staff_api.post("/api/v1/products", json={"sku": "x", "name": "x"}).status_code == 403
    assert staff_api.patch(f"/api/v1/products/{product.id}", json={"name": "y"}).status_code == 403
    assert staff_api.post("/api/v1/suppliers", json={"name": "S"}).status_code == 403
    assert staff_api.get("/api/v1/products").status_code == 200  # reading is fine


# ---------- Movements ----------

def test_record_movement_and_audit(staff_api, staff_user, product):
    r = staff_api.post("/api/v1/movements", json={"product_id": product.id, "type": "OUT",
                                                  "quantity": 3, "reference": "INV-9"})
    assert r.status_code == 201
    m = r.get_json()
    assert m["quantity_change"] == -3 and m["balance_after"] == 7 and m["user"] == "worker"
    assert m["unit_price"] == "15.00" and m["sku"] == "TST-1"
    assert db.session.get(StockMovement, m["id"]).user_id == staff_user.id


def test_overselling_is_409(staff_api, product):
    r = staff_api.post("/api/v1/movements", json={"product_id": product.id, "type": "OUT",
                                                  "quantity": 99})
    assert r.status_code == 409 and "Not enough stock" in r.get_json()["message"]


def test_bad_movement_input(staff_api, product):
    r = staff_api.post("/api/v1/movements", json={"product_id": product.id, "type": "STEAL",
                                                  "quantity": 1})
    assert r.status_code == 422
    r = staff_api.post("/api/v1/movements", json={"product_id": product.id, "type": "IN",
                                                  "quantity": 0})
    assert r.status_code == 422 and "greater than zero" in r.get_json()["message"]


def test_adjust_via_api(staff_api, product):
    r = staff_api.post("/api/v1/movements", json={"product_id": product.id, "type": "ADJUST",
                                                  "quantity": 8})
    assert r.status_code == 201 and r.get_json()["quantity_change"] == -2


def test_list_and_filter_movements(staff_api, product):
    staff_api.post("/api/v1/movements", json={"product_id": product.id, "type": "OUT", "quantity": 1})
    all_m = staff_api.get("/api/v1/movements").get_json()
    assert [m["type"] for m in all_m] == ["OUT", "IN"]  # newest first
    assert len(staff_api.get("/api/v1/movements?type=IN").get_json()) == 1
    assert staff_api.get("/api/v1/movements?from=2000-01-01&to=2000-01-02").get_json() == []
    one = staff_api.get(f"/api/v1/movements/{all_m[0]['id']}")
    assert one.status_code == 200


def test_movements_are_immutable(staff_api, product):
    mid = product.movements[0].id
    assert staff_api.delete(f"/api/v1/movements/{mid}").status_code == 405
    assert staff_api.patch(f"/api/v1/movements/{mid}", json={}).status_code == 405


# ---------- Suppliers, stats ----------

def test_suppliers(admin_api):
    r = admin_api.post("/api/v1/suppliers", json={"name": "API Supplier", "email": "a@example.com"})
    assert r.status_code == 201
    assert admin_api.post("/api/v1/suppliers", json={"name": "api supplier"}).status_code == 409
    assert admin_api.post("/api/v1/suppliers", json={"name": "X", "email": "not-an-email"}).status_code == 422
    assert [s["name"] for s in admin_api.get("/api/v1/suppliers").get_json()] == ["API Supplier"]


def test_stats(admin_api, product):
    s = admin_api.get("/api/v1/stats").get_json()
    assert s == {"product_count": 1, "total_units": 10, "stock_value": "100.00",
                 "low_stock_count": 0, "in_30d": 10, "out_30d": 0}


# ---------- Errors and docs ----------

def test_unknown_api_path_is_json_404(admin_api):
    r = admin_api.get("/api/v1/nope")
    assert r.status_code == 404 and r.get_json()["code"] == 404


def test_docs_are_public(anon_client):
    assert anon_client.get("/api/docs").status_code == 200
    spec = anon_client.get("/api/openapi.json").get_json()
    assert "/api/v1/movements" in spec["paths"]
    assert spec["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"


# ---------- Token page in the web app ----------

def test_token_page_creates_and_revokes(client, user):
    r = client.post("/account/tokens", data={"name": "My script"})
    assert r.status_code == 200 and b"It will not be shown again" in r.data
    assert r.headers["Cache-Control"] == "no-store"
    record = db.session.scalar(select(ApiToken))
    assert record.name == "My script" and record.user_id == user.id
    assert record.created_by_id == user.id
    r = client.post(f"/account/tokens/{record.id}/revoke", follow_redirects=True)
    assert b"revoked" in r.data
    db.session.refresh(record)
    assert not record.active


def test_admin_creates_token_for_staff_user(client, user, staff_user):
    r = client.post("/account/tokens", data={"name": "Cash register", "user_id": staff_user.id})
    assert b"New token for worker (Staff)" in r.data
    record = db.session.scalar(select(ApiToken))
    assert record.user_id == staff_user.id and record.created_by_id == user.id


def test_admin_cannot_create_token_for_disabled_user(client, staff_user):
    staff_user.active = False
    db.session.commit()
    r = client.post("/account/tokens", data={"name": "X", "user_id": staff_user.id})
    assert b"Choose an active user" in r.data
    assert db.session.scalar(select(ApiToken)) is None


def test_staff_cannot_create_or_see_tokens(staff_client, staff_user):
    assert staff_client.get("/account/tokens").status_code == 403
    assert staff_client.post("/account/tokens", data={"name": "Mine"}).status_code == 403
    assert db.session.scalar(select(ApiToken)) is None
    assert b'href="/account/tokens"' not in staff_client.get("/").data  # no menu link


def test_staff_cannot_revoke_tokens(staff_client, user):
    _token(user)
    record = db.session.scalar(select(ApiToken))
    assert staff_client.post(f"/account/tokens/{record.id}/revoke").status_code == 403
    db.session.refresh(record)
    assert record.active


def test_admin_sees_and_revokes_any_token(client, staff_user):
    """Including tokens a staff member made for themselves before tokens became admin-only."""
    _token(staff_user, name="Old staff token")
    html = client.get("/account/tokens").get_data(as_text=True)
    assert "Old staff token" in html and "worker" in html
    record = db.session.scalar(select(ApiToken))
    client.post(f"/account/tokens/{record.id}/revoke")
    db.session.refresh(record)
    assert not record.active


def test_revoke_missing_token_is_404(client):
    assert client.post("/account/tokens/999/revoke").status_code == 404


def test_create_token_cli(app, user):
    r = app.test_cli_runner().invoke(args=["create-token", "tester", "CI job"])
    assert r.exit_code == 0 and "sf_" in r.output
