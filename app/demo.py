"""Public demo mode (DEMO_MODE=1), used for the live demo.

Anyone with the link can sign in as the demo admin and try every page. To keep the
demo usable for the next visitor:
- the database is filled with demo data when it is empty (on Render's free plan the
  disk is wiped on every restart, so the demo resets itself),
- the demo admin account always exists, with the password shown on the sign-in page,
- passwords and user accounts cannot be changed, so no one can lock others out.
"""
from flask import Flask, flash, redirect, request, url_for
from sqlalchemy import func, select

from . import audit, db
from .models import Product, Role, User

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo1234"  # noqa: S105  (public on purpose: shown on the sign-in page)

# Pages that are read-only in the demo (POST requests are refused), and where to go back to.
BLOCKED = {
    "auth.change_password": "main.dashboard",
    "users.list_users": "users.list_users",
    "users.set_role": "users.list_users",
    "users.set_active": "users.list_users",
    "users.reset_password": "users.list_users",
}


def init_demo(app: Flask) -> None:
    """Call after init_auth. Does nothing unless DEMO_MODE is on."""
    if not app.config.get("DEMO_MODE"):
        return
    app.jinja_env.globals["demo"] = {"username": DEMO_USERNAME, "password": DEMO_PASSWORD}
    with app.app_context():
        prepare_demo()

    @app.before_request
    def demo_read_only():
        if request.method == "POST" and request.endpoint in BLOCKED:
            flash("This is a public demo: passwords and user accounts cannot be changed.", "error")
            return redirect(url_for(BLOCKED[request.endpoint]))
        return None


def prepare_demo() -> None:
    """Make sure the demo admin exists (with the demo password) and there is demo data."""
    from .cli import seed_demo_data

    user = db.session.scalar(select(User).where(User.username == DEMO_USERNAME))
    if user is None:
        user = User(username=DEMO_USERNAME, role=Role.ADMIN, active=True)
        db.session.add(user)
    user.role, user.active = Role.ADMIN, True
    user.set_password(DEMO_PASSWORD)
    db.session.commit()

    if not db.session.scalar(select(func.count(Product.id))):
        products, suppliers, _ = seed_demo_data()
        audit.log(audit.Action.DATA_SEED, f"{products} products, {suppliers} suppliers",
                  {"via": "demo start-up"}, commit=True)
