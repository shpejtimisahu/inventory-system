from app import create_app


def test_pages_load(client, product, supplier):
    for url in ["/", "/products", f"/products/{product.id}", f"/products/{product.id}/edit",
                "/products/new", "/movements", "/movements/new?type=IN",
                "/movements/new?type=OUT", "/movements/new?type=ADJUST", "/suppliers"]:
        assert client.get(url).status_code == 200, url


def test_stock_out_via_form(client, product):
    r = client.post("/movements/new", data={"type": "OUT", "product_id": product.id,
                                            "quantity": "3"}, follow_redirects=True)
    assert r.status_code == 200
    assert b"new balance 7" in r.data
    assert product.quantity == 7


def test_overselling_shows_error(client, product):
    r = client.post("/movements/new", data={"type": "OUT", "product_id": product.id,
                                            "quantity": "50"})
    assert b"Not enough stock" in r.data
    assert product.quantity == 10


def test_create_product_via_form(client):
    r = client.post("/products/new", data={"sku": "new-1", "name": "Widget",
                                           "opening_stock": "4"}, follow_redirects=True)
    assert b"Product NEW-1 created" in r.data


def test_movement_filters_and_csv(client, product):
    client.post("/movements/new", data={"type": "OUT", "product_id": product.id, "quantity": "2"})
    r = client.get(f"/movements?type=OUT&product_id={product.id}")
    assert b"Stock out" in r.data
    csv = client.get("/movements/export.csv?type=OUT").data.decode()
    lines = csv.strip().splitlines()
    assert lines[0].startswith("Date (UTC),Type,SKU")
    assert len(lines) == 2 and ",OUT,TST-1," in lines[1]


def test_csrf_blocks_post_without_token():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    r = app.test_client().post("/suppliers", data={"name": "X"})
    assert r.status_code == 400
