"""HTTP routes."""
import csv
import io
from datetime import timedelta

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload

from . import db
from .auth import admin_required
from .importer import import_products, read_rows, template_csv
from .models import MovementType, Product, StockMovement, Supplier
from .services import (
    InventoryError,
    create_product,
    create_supplier,
    dashboard_stats,
    local_day_start_utc,
    parse_date,
    record_movement,
    update_product,
)

bp = Blueprint("main", __name__)


# ---------- Dashboard ----------

@bp.get("/")
def dashboard():
    return render_template("dashboard.html", stats=dashboard_stats())


# ---------- Products ----------

@bp.get("/products")
def products():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    low = request.args.get("low") == "1"

    stmt = select(Product).order_by(Product.name)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Product.name.ilike(like), Product.sku.ilike(like)))
    if category:
        stmt = stmt.where(Product.category == category)
    if low:
        stmt = stmt.where(Product.quantity <= Product.reorder_level)

    categories = db.session.scalars(
        select(Product.category).where(Product.category.is_not(None))
        .distinct().order_by(Product.category)
    ).all()
    return render_template("products.html", products=db.session.scalars(stmt).all(),
                           categories=categories, q=q, category=category, low=low)


@bp.route("/products/new", methods=["GET", "POST"])
@admin_required
def product_new():
    if request.method == "POST":
        try:
            product = create_product(request.form)
            flash(f"Product {product.sku} created.", "success")
            return redirect(url_for("main.product_detail", product_id=product.id))
        except InventoryError as e:
            db.session.rollback()
            flash(str(e), "error")
    return render_template("product_form.html", product=None, form=request.form)


@bp.route("/products/import", methods=["GET", "POST"])
@admin_required
def product_import():
    result = None
    if request.method == "POST":
        upload = request.files.get("file")
        if not upload or not upload.filename:
            flash("Choose a .csv or .xlsx file first.", "error")
        else:
            try:
                rows = read_rows(upload.read(), upload.filename)
                result = import_products(rows)
                flash(result.summary(), "error" if result.errors and not result.created else "success")
            except InventoryError as e:
                db.session.rollback()
                flash(str(e), "error")
    return render_template("product_import.html", result=result)


@bp.get("/products/import/template.csv")
@admin_required
def product_import_template():
    return Response(template_csv(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=products_template.csv"})


@bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def product_edit(product_id):
    product = db.get_or_404(Product, product_id)
    if request.method == "POST":
        try:
            update_product(product, request.form)
            flash("Product updated.", "success")
            return redirect(url_for("main.product_detail", product_id=product.id))
        except InventoryError as e:
            db.session.rollback()
            flash(str(e), "error")
    return render_template("product_form.html", product=product, form=request.form)


@bp.get("/products/<int:product_id>")
def product_detail(product_id):
    product = db.get_or_404(Product, product_id)
    return render_template("product_detail.html", product=product,
                           movements=product.movements[:50])


# ---------- Movements ----------

def _filtered_movements_stmt():
    stmt = (select(StockMovement)
            .options(joinedload(StockMovement.product), joinedload(StockMovement.supplier),
                     joinedload(StockMovement.user))  # one query instead of one per row
            .order_by(StockMovement.created_at.desc(), StockMovement.id.desc()))
    product_id = request.args.get("product_id", type=int)
    mtype = request.args.get("type", "")
    date_from = parse_date(request.args.get("from"))
    date_to = parse_date(request.args.get("to"))

    if product_id:
        stmt = stmt.where(StockMovement.product_id == product_id)
    if mtype in MovementType.ALL:
        stmt = stmt.where(StockMovement.type == mtype)
    # The dates are local calendar days; timestamps are stored in UTC.
    if date_from:
        stmt = stmt.where(StockMovement.created_at >= local_day_start_utc(date_from))
    if date_to:
        stmt = stmt.where(StockMovement.created_at < local_day_start_utc(date_to + timedelta(days=1)))
    return stmt


@bp.get("/movements")
def movements():
    page = request.args.get("page", 1, type=int)
    pagination = db.paginate(_filtered_movements_stmt(), page=page,
                             per_page=current_app.config["PER_PAGE"], error_out=False)
    products = db.session.scalars(select(Product).order_by(Product.name)).all()
    args = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("movements.html", pagination=pagination, products=products,
                           types=MovementType, args=args)


def _csv_text(value) -> str:
    """Neutralise spreadsheet formulas (CSV injection).

    Excel/LibreOffice run a cell that starts with = + - @ (or tab / CR) as a formula,
    e.g. a product named '=HYPERLINK("http://evil", "Click")'. A leading apostrophe
    makes the spreadsheet show it as plain text. Only used for user-entered text,
    never for numbers, so negative quantities stay numbers.
    """
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


@bp.get("/movements/export.csv")
def movements_export():
    rows = db.session.scalars(_filtered_movements_stmt()).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date (UTC)", "Type", "SKU", "Product", "Qty change", "Balance after",
                "Unit price", "Line total", "Supplier", "Reference", "Note", "User"])
    for m in rows:
        w.writerow([m.created_at.strftime("%Y-%m-%d %H:%M"), m.type, _csv_text(m.product.sku),
                    _csv_text(m.product.name), m.quantity_change, m.balance_after,
                    m.unit_price if m.unit_price is not None else "",
                    m.line_total if m.line_total is not None else "",
                    _csv_text(m.supplier.name if m.supplier else ""),
                    _csv_text(m.reference), _csv_text(m.note),
                    _csv_text(m.user.username if m.user else "")])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=stock_movements.csv"})


@bp.route("/movements/new", methods=["GET", "POST"])
def movement_new():
    mtype = request.values.get("type", MovementType.IN)
    if mtype not in MovementType.ALL:
        abort(400)

    if request.method == "POST":
        try:
            m = record_movement(
                product_id=request.form.get("product_id", type=int),
                movement_type=mtype,
                quantity=request.form.get("quantity"),
                unit_price=request.form.get("unit_price"),
                supplier_id=request.form.get("supplier_id", type=int),
                reference=request.form.get("reference"),
                note=request.form.get("note"),
            )
            flash(f"{m.type_label} recorded: {m.product.name} "
                  f"({m.quantity_change:+d}), new balance {m.balance_after}.", "success")
            if request.form.get("next") == "product":
                return redirect(url_for("main.product_detail", product_id=m.product_id))
            return redirect(url_for("main.movements"))
        except InventoryError as e:
            db.session.rollback()
            flash(str(e), "error")

    products = db.session.scalars(select(Product).order_by(Product.name)).all()
    suppliers = db.session.scalars(select(Supplier).order_by(Supplier.name)).all()
    return render_template("movement_form.html", mtype=mtype, types=MovementType,
                           products=products, suppliers=suppliers, form=request.values)


# ---------- Reports ----------

def _report_range():
    """(start, end, preset) from ?preset=... or ?from=...&to=..., default this month."""
    from .reports import PRESETS, preset_range
    start, end = parse_date(request.args.get("from")), parse_date(request.args.get("to"))
    if start and end and not request.args.get("preset"):
        return start, end, None
    preset = request.args.get("preset")
    preset = preset if preset in PRESETS else "this_month"
    return (*preset_range(preset), preset)


@bp.get("/reports")
@admin_required  # profit and costs are business-sensitive
def reports():
    from .reports import PRESETS, build_report
    start, end, preset = _report_range()
    return render_template("reports.html", report=build_report(start, end),
                           preset=preset, presets=PRESETS)


@bp.get("/reports/export")
@admin_required
def reports_export():
    from .reports import build_report
    start, end, _ = _report_range()
    r = build_report(start, end)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["SKU", "Product", "Category", "Units sold", "Revenue", "Cost of sales",
                "Gross profit", "Margin %"])
    for s in r.products:
        w.writerow([_csv_text(s.product.sku), _csv_text(s.product.name),
                    _csv_text(s.product.category or ""), s.units, s.revenue, s.cost, s.profit,
                    "" if s.margin is None else s.margin])
    w.writerow(["", "Total", "", r.units_sold, r.revenue, r.cost_of_sales, r.profit,
                "" if r.margin is None else r.margin])
    name = f"sales_report_{r.start:%Y-%m-%d}_{r.end:%Y-%m-%d}.csv"
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


# ---------- Audit log ----------

@bp.get("/audit")
@admin_required
def audit_log():
    from .audit import Action
    from .models import AuditEntry, User
    stmt = select(AuditEntry).options(joinedload(AuditEntry.user)).order_by(
        AuditEntry.created_at.desc(), AuditEntry.id.desc())
    group = request.args.get("group", "")
    if group in Action.GROUPS:
        stmt = stmt.where(AuditEntry.action.startswith(group + "."))
    user_id = request.args.get("user_id", "")
    if user_id == "none":  # the command line / the app itself
        stmt = stmt.where(AuditEntry.user_id.is_(None))
    elif user_id.isdigit():
        stmt = stmt.where(AuditEntry.user_id == int(user_id))
    q = request.args.get("q", "").strip()
    if q:
        stmt = stmt.where(AuditEntry.target.ilike(f"%{q}%"))
    date_from, date_to = parse_date(request.args.get("from")), parse_date(request.args.get("to"))
    if date_from:
        stmt = stmt.where(AuditEntry.created_at >= local_day_start_utc(date_from))
    if date_to:
        stmt = stmt.where(AuditEntry.created_at < local_day_start_utc(date_to + timedelta(days=1)))

    pagination = db.paginate(stmt, page=request.args.get("page", 1, type=int),
                             per_page=current_app.config["PER_PAGE"] * 2, error_out=False)
    users = db.session.scalars(select(User).order_by(User.username)).all()
    args = {k: v for k, v in request.args.items() if k != "page" and v}
    return render_template("audit.html", pagination=pagination, actions=Action, users=users,
                           args=args)


# ---------- Suppliers ----------

@bp.route("/suppliers", methods=["GET", "POST"])
def suppliers():
    if request.method == "POST":
        if not g.user.is_admin:  # everyone can view suppliers, only admins add them
            abort(403)
        try:
            s = create_supplier(request.form)
            flash(f"Supplier {s.name} added.", "success")
            return redirect(url_for("main.suppliers"))
        except InventoryError as e:
            db.session.rollback()
            flash(str(e), "error")
    rows = db.session.scalars(select(Supplier).order_by(Supplier.name)).all()
    deliveries = dict(db.session.execute(
        select(StockMovement.supplier_id, func.count(StockMovement.id))
        .where(StockMovement.supplier_id.is_not(None)).group_by(StockMovement.supplier_id)
    ).all())
    return render_template("suppliers.html", suppliers=rows, deliveries=deliveries,
                           form=request.form)
