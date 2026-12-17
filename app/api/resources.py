"""REST API endpoints (/api/v1/...). They use the same services as the web pages, so the
business rules (no overselling, admin-only catalogue changes, audit trail) are identical."""
from datetime import timedelta

from flask import g
from flask.views import MethodView
from flask_smorest import Blueprint, abort
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload

from .. import db
from ..auth import admin_required
from ..models import MovementType, Product, StockMovement, Supplier
from ..services import (
    InventoryError,
    create_product,
    create_supplier,
    dashboard_stats,
    local_day_start_utc,
    record_movement,
    update_product,
)
from .schemas import (
    MeSchema,
    MovementCreateSchema,
    MovementQuerySchema,
    MovementSchema,
    ProductCreateSchema,
    ProductQuerySchema,
    ProductSchema,
    ProductUpdateSchema,
    StatsSchema,
    SupplierSchema,
)

blp = Blueprint("api_v1", __name__, url_prefix="/api/v1",
                description="Products, stock movements and suppliers. "
                            "Send your token as `Authorization: Bearer <token>`.")


def _business_error(e: InventoryError):
    """A business rule was violated (e.g. not enough stock): 409 for conflicts, else 422."""
    text = str(e)
    status = 409 if ("already exists" in text or "Not enough stock" in text) else 422
    abort(status, message=text)


def _page(stmt, pagination_parameters):
    pagination_parameters.item_count = db.session.scalar(
        select(func.count()).select_from(stmt.order_by(None).subquery()))
    return db.session.scalars(stmt.offset(pagination_parameters.first_item)
                              .limit(pagination_parameters.page_size)).unique().all()


# ---------- Me / stats ----------

@blp.route("/me")
class Me(MethodView):
    @blp.response(200, MeSchema)
    def get(self):
        """The user the token belongs to"""
        return g.user


@blp.route("/stats")
class Stats(MethodView):
    @blp.response(200, StatsSchema)
    def get(self):
        """Dashboard figures: totals, stock value and 30-day in/out"""
        s = dashboard_stats()
        return {"product_count": s.product_count, "total_units": s.total_units,
                "stock_value": s.stock_value, "low_stock_count": len(s.low_stock),
                "in_30d": s.in_30d, "out_30d": s.out_30d}


# ---------- Products ----------

@blp.route("/products")
class Products(MethodView):
    @blp.arguments(ProductQuerySchema, location="query")
    @blp.response(200, ProductSchema(many=True))
    @blp.paginate()
    def get(self, args, pagination_parameters):
        """List products (sorted by name)"""
        stmt = select(Product).order_by(Product.name, Product.id)
        if args.get("q"):
            like = f"%{args['q']}%"
            stmt = stmt.where(or_(Product.name.ilike(like), Product.sku.ilike(like)))
        if args.get("sku"):
            stmt = stmt.where(Product.sku == args["sku"].strip().upper())
        if args.get("category"):
            stmt = stmt.where(Product.category == args["category"])
        if args.get("low_stock"):
            stmt = stmt.where(Product.quantity <= Product.reorder_level)
        return _page(stmt, pagination_parameters)

    @admin_required
    @blp.arguments(ProductCreateSchema)
    @blp.response(201, ProductSchema)
    @blp.alt_response(409, description="SKU already exists")
    def post(self, data):
        """Create a product (admin). Opening stock is recorded as a stock-in movement."""
        try:
            return create_product(data)
        except InventoryError as e:
            db.session.rollback()
            _business_error(e)


@blp.route("/products/<int:product_id>")
class ProductItem(MethodView):
    @blp.response(200, ProductSchema)
    def get(self, product_id):
        """Get one product"""
        return db.get_or_404(Product, product_id)

    @admin_required
    @blp.arguments(ProductUpdateSchema)
    @blp.response(200, ProductSchema)
    def patch(self, data, product_id):
        """Change product details (admin). Stock changes only through movements."""
        product = db.get_or_404(Product, product_id)
        merged = {"name": product.name, "category": product.category, "unit": product.unit,
                  "cost_price": product.cost_price, "sale_price": product.sale_price,
                  "reorder_level": product.reorder_level, **data}
        try:
            return update_product(product, merged)
        except InventoryError as e:
            db.session.rollback()
            _business_error(e)


# ---------- Movements ----------

@blp.route("/movements")
class Movements(MethodView):
    @blp.arguments(MovementQuerySchema, location="query")
    @blp.response(200, MovementSchema(many=True))
    @blp.paginate()
    def get(self, args, pagination_parameters):
        """List stock movements, newest first"""
        stmt = (select(StockMovement)
                .options(joinedload(StockMovement.product), joinedload(StockMovement.user))
                .order_by(StockMovement.created_at.desc(), StockMovement.id.desc()))
        if args.get("product_id"):
            stmt = stmt.where(StockMovement.product_id == args["product_id"])
        if args.get("type"):
            stmt = stmt.where(StockMovement.type == args["type"])
        if args.get("date_from"):
            stmt = stmt.where(StockMovement.created_at >= local_day_start_utc(args["date_from"]))
        if args.get("date_to"):
            end = local_day_start_utc(args["date_to"] + timedelta(days=1))
            stmt = stmt.where(StockMovement.created_at < end)
        return _page(stmt, pagination_parameters)

    @blp.arguments(MovementCreateSchema)
    @blp.response(201, MovementSchema)
    @blp.alt_response(409, description="Not enough stock")
    @blp.alt_response(422, description="Invalid quantity, unknown product, ...")
    def post(self, data):
        """Record a stock movement (IN, OUT or ADJUST). Any signed-in user."""
        try:
            return record_movement(data["product_id"], data["type"], data["quantity"],
                                   unit_price=data["unit_price"], supplier_id=data["supplier_id"],
                                   reference=data["reference"], note=data["note"])
        except InventoryError as e:
            db.session.rollback()
            _business_error(e)


@blp.route("/movements/<int:movement_id>")
class MovementItem(MethodView):
    @blp.response(200, MovementSchema)
    def get(self, movement_id):
        """Get one movement. Movements are immutable: there is no update or delete."""
        return db.get_or_404(StockMovement, movement_id)


# ---------- Suppliers ----------

@blp.route("/suppliers")
class Suppliers(MethodView):
    @blp.response(200, SupplierSchema(many=True))
    def get(self):
        """List suppliers"""
        return db.session.scalars(select(Supplier).order_by(Supplier.name)).all()

    @admin_required
    @blp.arguments(SupplierSchema)
    @blp.response(201, SupplierSchema)
    @blp.alt_response(409, description="Supplier name already exists")
    def post(self, data):
        """Add a supplier (admin)"""
        try:
            return create_supplier(data)
        except InventoryError as e:
            db.session.rollback()
            _business_error(e)


# Movement types, for clients that build forms
@blp.route("/movement-types")
class MovementTypes(MethodView):
    def get(self):
        """The movement types and their labels"""
        return {"types": [{"type": t, "label": MovementType.LABELS[t]} for t in MovementType.ALL]}
