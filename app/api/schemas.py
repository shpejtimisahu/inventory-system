"""JSON shapes of the REST API (marshmallow schemas). They also generate the OpenAPI docs.

Money is sent and returned as a string ("12.50") so no precision is lost to floats.
"""
from marshmallow import Schema, fields, validate

from ..models import MovementType

Money = fields.Decimal(places=2, as_string=True)


# ---------- Products ----------

class ProductSchema(Schema):
    id = fields.Int(dump_only=True)
    sku = fields.Str(metadata={"example": "LAP-001"})
    name = fields.Str(metadata={"example": "Laptop Lenovo ThinkPad E14"})
    category = fields.Str(allow_none=True, metadata={"example": "Electronics"})
    unit = fields.Str(metadata={"example": "pcs"})
    cost_price = fields.Decimal(places=2, as_string=True, metadata={"example": "520.00"})
    sale_price = fields.Decimal(places=2, as_string=True, metadata={"example": "699.00"})
    reorder_level = fields.Int(metadata={"example": 5})
    quantity = fields.Int(dump_only=True, metadata={"description": "Current stock"})
    is_low_stock = fields.Bool(dump_only=True)
    stock_value = fields.Decimal(places=2, as_string=True, dump_only=True,
                                 metadata={"description": "quantity x cost price"})
    created_at = fields.DateTime(dump_only=True, metadata={"description": "UTC"})


class ProductCreateSchema(Schema):
    sku = fields.Str(required=True, validate=validate.Length(1, 40))
    name = fields.Str(required=True, validate=validate.Length(1, 150))
    category = fields.Str(allow_none=True, validate=validate.Length(max=80))
    unit = fields.Str(load_default="pcs", validate=validate.Length(1, 20))
    cost_price = fields.Decimal(places=2, as_string=True, load_default=None, allow_none=True,
                                validate=validate.Range(min=0))
    sale_price = fields.Decimal(places=2, as_string=True, load_default=None, allow_none=True,
                                validate=validate.Range(min=0))
    reorder_level = fields.Int(load_default=0, validate=validate.Range(min=0))
    opening_stock = fields.Int(load_default=0, validate=validate.Range(min=0),
                               metadata={"description": "Recorded as a stock-in movement"})


class ProductUpdateSchema(Schema):
    """All fields optional: only what is sent is changed. SKU and stock can't be changed here."""
    name = fields.Str(validate=validate.Length(1, 150))
    category = fields.Str(allow_none=True, validate=validate.Length(max=80))
    unit = fields.Str(validate=validate.Length(1, 20))
    cost_price = fields.Decimal(places=2, as_string=True, validate=validate.Range(min=0))
    sale_price = fields.Decimal(places=2, as_string=True, validate=validate.Range(min=0))
    reorder_level = fields.Int(validate=validate.Range(min=0))


class ProductQuerySchema(Schema):
    q = fields.Str(metadata={"description": "Search in name and SKU"})
    sku = fields.Str(metadata={"description": "Exact SKU (case-insensitive)"})
    category = fields.Str()
    low_stock = fields.Bool(metadata={"description": "Only products at or below their reorder level"})


# ---------- Movements ----------

class MovementSchema(Schema):
    id = fields.Int()
    product_id = fields.Int()
    sku = fields.Str(attribute="product.sku")
    type = fields.Str(metadata={"enum": list(MovementType.ALL)})
    quantity_change = fields.Int(metadata={"description": "Signed: + in, - out"})
    balance_after = fields.Int()
    unit_price = fields.Decimal(places=2, as_string=True, allow_none=True)
    supplier_id = fields.Int(allow_none=True)
    reference = fields.Str(allow_none=True)
    note = fields.Str(allow_none=True)
    user = fields.Str(attribute="user.username", allow_none=True,
                      metadata={"description": "Who recorded it (null for imports / CLI)"})
    created_at = fields.DateTime(metadata={"description": "UTC"})


class MovementCreateSchema(Schema):
    product_id = fields.Int(required=True)
    type = fields.Str(required=True, validate=validate.OneOf(MovementType.ALL))
    quantity = fields.Int(required=True, metadata={
        "description": "IN / OUT: units moved (> 0). ADJUST: the counted stock (>= 0)."})
    unit_price = fields.Decimal(places=2, as_string=True, load_default=None, allow_none=True,
                                metadata={"description": "Default: cost price (IN) or sale price (OUT)"})
    supplier_id = fields.Int(load_default=None, allow_none=True,
                             metadata={"description": "Only for IN"})
    reference = fields.Str(load_default=None, allow_none=True, validate=validate.Length(max=60))
    note = fields.Str(load_default=None, allow_none=True)


class MovementQuerySchema(Schema):
    product_id = fields.Int()
    type = fields.Str(validate=validate.OneOf(MovementType.ALL))
    date_from = fields.Date(data_key="from", metadata={"description": "Local calendar day, YYYY-MM-DD"})
    date_to = fields.Date(data_key="to", metadata={"description": "Local calendar day, inclusive"})


# ---------- Suppliers ----------

class SupplierSchema(Schema):
    id = fields.Int(dump_only=True)
    name = fields.Str(required=True, validate=validate.Length(1, 120))
    email = fields.Email(allow_none=True, validate=validate.Length(max=120))
    phone = fields.Str(allow_none=True, validate=validate.Length(max=40))
    created_at = fields.DateTime(dump_only=True)


# ---------- Other ----------

class StatsSchema(Schema):
    product_count = fields.Int()
    total_units = fields.Int()
    stock_value = Money
    low_stock_count = fields.Int()
    in_30d = fields.Int(metadata={"description": "Units received in the last 30 days"})
    out_30d = fields.Int(metadata={"description": "Units issued in the last 30 days"})


class MeSchema(Schema):
    id = fields.Int()
    username = fields.Str()
    role = fields.Str()
