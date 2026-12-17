"""Bulk import of products and suppliers from CSV or Excel (.xlsx) files.

Expected product columns (header row, any order, case-insensitive):
    sku, name, category, unit, cost_price, sale_price, reorder_level, opening_stock, supplier
Only `sku` and `name` are required. Rows whose SKU already exists are skipped, so
the same file can be imported more than once safely.
"""
import csv
import io
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, select

from . import db
from .models import Product, Supplier
from .services import InventoryError, create_product, create_supplier

PRODUCT_COLUMNS = ["sku", "name", "category", "unit", "cost_price", "sale_price",
                   "reorder_level", "opening_stock", "supplier"]

# Accept a few common alternative / Albanian header names.
HEADER_ALIASES = {
    "code": "sku", "kodi": "sku", "product": "name", "emri": "name", "produkti": "name",
    "kategoria": "category", "njesia": "unit", "njësia": "unit",
    "cost": "cost_price", "cmimi_blerjes": "cost_price", "çmimi_blerjes": "cost_price",
    "price": "sale_price", "cmimi_shitjes": "sale_price", "çmimi_shitjes": "sale_price",
    "reorder": "reorder_level", "min_stock": "reorder_level", "stoku_minimal": "reorder_level",
    "quantity": "opening_stock", "qty": "opening_stock", "stock": "opening_stock",
    "sasia": "opening_stock", "stoku": "opening_stock", "furnitori": "supplier",
}


@dataclass
class ImportResult:
    created: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        msg = f"{self.created} imported, {self.skipped} skipped (SKU already exists)"
        if self.errors:
            msg += f", {len(self.errors)} rows with errors"
        return msg + "."


# ---------- Reading files ----------

def _normalize_header(name) -> str:
    key = str(name or "").strip().lower().replace(" ", "_").replace("-", "_")
    return HEADER_ALIASES.get(key, key)


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):  # cp1252: CSVs saved by Excel on Windows
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise InventoryError("Could not read the file encoding. Save it as 'CSV UTF-8'.")


def _rows_from_csv(text: str) -> list[dict]:
    sample = text[:4096]
    try:
        # Excel with European regional settings saves CSV with ';'
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    return _rows_from_table(list(reader))


def _rows_from_xlsx(data: bytes) -> list[dict]:
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise InventoryError("Excel import needs openpyxl: pip install openpyxl")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise InventoryError("Could not open the Excel file.")
    ws = wb.worksheets[0]
    table = [["" if v is None else v for v in row] for row in ws.iter_rows(values_only=True)]
    wb.close()
    return _rows_from_table(table)


def _rows_from_table(table: list[list]) -> list[dict]:
    if not table:
        raise InventoryError("The file is empty.")
    headers = [_normalize_header(h) for h in table[0]]
    if "sku" not in headers or "name" not in headers:
        raise InventoryError("The first row must contain at least the columns 'sku' and 'name'.")
    rows = []
    for values in table[1:]:
        # strict=False: rows shorter than the header are fine (empty trailing cells)
        row = {h: ("" if v is None else str(v).strip())
               for h, v in zip(headers, values, strict=False) if h}
        rows.append(row)
    return rows


def read_rows(data: bytes, filename: str) -> list[dict]:
    if filename.lower().endswith(".xlsx"):
        return _rows_from_xlsx(data)
    if filename.lower().endswith((".csv", ".txt")):
        return _rows_from_csv(_decode(data))
    raise InventoryError("Unsupported file type. Use .csv or .xlsx.")


# ---------- Value parsing ----------

def _number(value) -> str:
    """Accept '5.50', '5,50', '1,234.50', '1.234,50', '€ 12' -> plain decimal string."""
    v = str(value or "").strip().replace("€", "").replace(" ", "").replace("\u00a0", "")
    if not v:
        return ""
    if "," in v and "." in v:
        if v.rfind(",") > v.rfind("."):   # 1.234,50  # noqa: SIM108 (clearer with the examples)
            v = v.replace(".", "").replace(",", ".")
        else:                              # 1,234.50
            v = v.replace(",", "")
    elif "," in v:
        v = v.replace(",", ".")
    if v.endswith(".0") and v.count(".") == 1 and v[:-2].lstrip("-").isdigit():
        v = v[:-2]                         # Excel gives 15.0 for whole numbers
    return v


def _get_or_create_supplier(name: str) -> Supplier | None:
    name = (name or "").strip()
    if not name:
        return None
    supplier = db.session.scalar(select(Supplier).where(func.lower(Supplier.name) == name.lower()))
    return supplier or create_supplier({"name": name}, commit=False)


# ---------- Import ----------

def import_products(rows: list[dict]) -> ImportResult:
    result = ImportResult()
    for line, row in enumerate(rows, start=2):
        if not any(row.values()):
            continue  # blank line
        sku = (row.get("sku") or "").strip().upper()
        try:
            if sku and db.session.scalar(select(Product.id).where(Product.sku == sku)):
                result.skipped += 1
                continue
            opening_raw = _number(row.get("opening_stock")) or "0"
            if not opening_raw.lstrip("-").isdigit() or int(opening_raw) < 0:
                raise InventoryError("opening_stock must be a whole number ≥ 0.")
            opening = int(opening_raw)

            # Supplier, product and opening stock are saved together or not at all.
            supplier = _get_or_create_supplier(row.get("supplier", ""))
            create_product({
                "sku": sku, "name": row.get("name"), "category": row.get("category"),
                "unit": row.get("unit") or "pcs",
                "cost_price": _number(row.get("cost_price")),
                "sale_price": _number(row.get("sale_price")),
                "reorder_level": _number(row.get("reorder_level")) or "0",
                "opening_stock": opening,
            }, opening_supplier_id=supplier.id if supplier else None,
               opening_note="Opening stock (import)", commit=False)
            db.session.commit()
            result.created += 1
        except InventoryError as e:
            db.session.rollback()
            result.errors.append(f"Row {line}{f' ({sku})' if sku else ''}: {e}")
    return result


def import_suppliers(rows: list[dict]) -> ImportResult:
    result = ImportResult()
    for line, row in enumerate(rows, start=2):
        name = (row.get("name") or "").strip()
        if not name:
            continue
        if db.session.scalar(select(Supplier.id).where(func.lower(Supplier.name) == name.lower())):
            result.skipped += 1
            continue
        try:
            create_supplier(row)
            result.created += 1
        except InventoryError as e:
            db.session.rollback()
            result.errors.append(f"Row {line}: {e}")
    return result


def import_file(path: Path, kind: str = "products") -> ImportResult:
    path = Path(path)
    data = path.read_bytes()
    if kind == "suppliers":
        text = _decode(data)
        reader = csv.DictReader(io.StringIO(text))
        rows = [{_normalize_header(k): (v or "").strip() for k, v in r.items()} for r in reader]
        return import_suppliers(rows)
    return import_products(read_rows(data, path.name))


def load_starter_data(data_dir: Path) -> ImportResult | None:
    """On first run (empty database) load data/suppliers.csv and data/products.csv."""
    if db.session.scalar(select(func.count(Product.id))):
        return None
    products_csv = Path(data_dir) / "products.csv"
    if not products_csv.exists():
        return None
    suppliers_csv = Path(data_dir) / "suppliers.csv"
    if suppliers_csv.exists():
        import_file(suppliers_csv, "suppliers")
    return import_file(products_csv)


def template_csv() -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(PRODUCT_COLUMNS)
    w.writerow(["ABC-001", "Example product", "Category", "pcs", "10.00", "15.00", "5", "20",
                "Supplier name"])
    return buf.getvalue()
