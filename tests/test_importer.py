import io
from decimal import Decimal

from openpyxl import Workbook
from sqlalchemy import func, select

from app import db
from app.cli import STARTER_DATA_DIR
from app.importer import _number, import_products, load_starter_data, read_rows
from app.models import Product, StockMovement, Supplier


def test_number_formats():
    assert _number("5.50") == "5.50"
    assert _number("5,50") == "5.50"
    assert _number("1.234,50") == "1234.50"
    assert _number("1,234.50") == "1234.50"
    assert _number("€ 12") == "12"
    assert _number("15.0") == "15"
    assert _number("") == ""


def test_import_semicolon_csv_with_comma_decimals(app):
    data = ("Kodi;Emri;Kategoria;cost_price;sale_price;reorder_level;Sasia;Furnitori\n"
            "a-1;Kafe 250g;Ushqime;2,40;3,50;10;40;Furnitori X\n"
            "a-2;Çaj 20 qese;Ushqime;1,10;1,90;5;0;\n").encode()
    result = import_products(read_rows(data, "products.csv"))
    assert result.created == 2 and not result.errors
    kafe = db.session.scalar(select(Product).where(Product.sku == "A-1"))
    assert kafe.quantity == 40
    assert kafe.cost_price == Decimal("2.40") and kafe.sale_price == Decimal("3.50")
    assert kafe.movements[0].supplier.name == "Furnitori X"
    caj = db.session.scalar(select(Product).where(Product.sku == "A-2"))
    assert caj.name == "Çaj 20 qese" and caj.quantity == 0 and not caj.movements


def test_reimport_skips_existing_and_reports_bad_rows(app):
    data = b"sku,name,opening_stock\nX-1,First,5\nX-2,,3\nX-3,Third,-4\n"
    first = import_products(read_rows(data, "p.csv"))
    assert first.created == 1 and len(first.errors) == 2
    second = import_products(read_rows(data, "p.csv"))
    assert second.created == 0 and second.skipped == 1
    assert db.session.scalar(select(func.count(Product.id))) == 1


def test_import_xlsx(app):
    wb = Workbook()
    ws = wb.active
    ws.append(["sku", "name", "cost_price", "opening_stock"])
    ws.append(["XL-1", "From Excel", 9.99, 12])
    buf = io.BytesIO()
    wb.save(buf)
    result = import_products(read_rows(buf.getvalue(), "list.xlsx"))
    assert result.created == 1
    p = db.session.scalar(select(Product).where(Product.sku == "XL-1"))
    assert p.quantity == 12 and p.cost_price == Decimal("9.99")


def test_starter_data_loads_once(app):
    result = load_starter_data(STARTER_DATA_DIR)
    assert result.created == 10 and not result.errors
    assert db.session.scalar(select(func.count(Supplier.id))) == 3
    # One opening stock-in per product, no fake history
    assert db.session.scalar(select(func.count(StockMovement.id))) == 10
    assert load_starter_data(STARTER_DATA_DIR) is None


def test_upload_route(client):
    data = {"file": (io.BytesIO(b"sku,name,opening_stock\nUP-1,Uploaded,7\n"), "up.csv")}
    r = client.post("/products/import", data=data, content_type="multipart/form-data",
                    follow_redirects=True)
    assert b"1 imported" in r.data
    assert client.get("/products/import/template.csv").data.startswith(b"sku,name")
