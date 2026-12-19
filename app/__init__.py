"""Inventory Management System - Flask application factory."""
import os
import secrets
import sqlite3

from flask import Flask, abort, request, session
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase
from werkzeug.middleware.proxy_fix import ProxyFix


class Base(DeclarativeBase):
    pass


@event.listens_for(Engine, "connect")
def _sqlite_enforce_foreign_keys(dbapi_connection, _record):
    """SQLite ignores foreign keys unless asked; other databases always enforce them."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


db = SQLAlchemy(model_class=Base)
migrate = Migrate()
MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "migrations")


def database_url(url: str | None) -> str | None:
    """Accept the usual postgres:// / postgresql:// URLs (Render, Heroku, Docker) and use the
    psycopg 3 driver for them; anything else is passed through unchanged."""
    if not url:
        return None
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    app.config.from_mapping(
        SECRET_KEY=_load_secret_key(app.instance_path),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",  # set when served over HTTPS
        SQLALCHEMY_DATABASE_URI=database_url(os.environ.get("DATABASE_URL"))  # empty = not set
        or "sqlite:///" + os.path.join(app.instance_path, "inventory.db"),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        WTF_CSRF_ENABLED=True,
        PER_PAGE=20,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # 5 MB upload limit
        TIMEZONE=os.environ.get("TIMEZONE") or "Europe/Belgrade",
        LOGIN_MAX_ATTEMPTS=5,         # failed sign-ins per IP address ...
        LOGIN_WINDOW_SECONDS=15 * 60,  # ... within this window, then blocked for the rest of it
        TRUST_PROXY=os.environ.get("TRUST_PROXY") == "1",  # behind nginx / a load balancer
        AUTO_MIGRATE=os.environ.get("AUTO_MIGRATE", "1") != "0",  # apply migrations on start-up
        DEMO_MODE=os.environ.get("DEMO_MODE") == "1",  # public demo: see app/demo.py
    )
    if config:
        app.config.update(config)

    if app.config["TRUST_PROXY"]:
        # Use the client's IP / scheme from X-Forwarded-* headers set by ONE trusted proxy.
        # Only enable when a proxy is in front, otherwise clients could fake their IP.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)

    from . import models  # noqa: F401  (register models)
    from .auth import init_auth
    from .cli import register_cli
    from .routes import bp
    from .users import bp as users_bp

    app.register_blueprint(bp)
    app.register_blueprint(users_bp)
    register_cli(app)
    _setup_csrf(app)   # registered first: CSRF is checked before the login check
    init_auth(app)
    from .api import init_api
    init_api(app)
    _setup_errors(app)  # after init_api: our handler also formats the API's JSON errors
    _setup_filters(app)
    _setup_security_headers(app)

    migrate.init_app(app, db, directory=MIGRATIONS_DIR, render_as_batch=True)
    with app.app_context():
        if app.config["AUTO_MIGRATE"]:
            _upgrade_database()
        else:
            db.create_all()  # tests: fast schema straight from the models

    from .demo import init_demo
    init_demo(app)  # needs the tables, so after the migrations
    return app


def _upgrade_database() -> None:
    """Bring the database schema up to date with the migrations in migrations/.

    Databases created by older versions of the app (with db.create_all(), before
    migrations existed) have no alembic_version table: they are stamped as the
    initial revision first. The later migrations check what already exists, so they
    only add what is missing.
    """
    from flask_migrate import stamp, upgrade
    from sqlalchemy import inspect

    tables = set(inspect(db.engine).get_table_names())
    if "products" in tables and "alembic_version" not in tables:
        stamp(directory=MIGRATIONS_DIR, revision="0001")
    upgrade(directory=MIGRATIONS_DIR)


def _load_secret_key(instance_path: str) -> str:
    """Use SECRET_KEY from the environment, else a random key kept in instance/secret_key.

    The key is generated once and reused, so sessions survive restarts, and there is
    never a guessable built-in default.
    """
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    path = os.path.join(instance_path, "secret_key")
    try:
        with open(path, encoding="utf-8") as f:
            key = f.read().strip()
    except FileNotFoundError:
        key = ""
    if not key:
        key = secrets.token_hex(32)
        with open(path, "w", encoding="utf-8") as f:
            f.write(key)
    return key


def _setup_csrf(app: Flask) -> None:
    """Minimal session-based CSRF protection for all POST forms."""

    def csrf_token() -> str:
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_hex(16)
        return session["_csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def check_csrf():
        if not app.config.get("WTF_CSRF_ENABLED"):
            return
        if request.path.startswith("/api/"):
            return  # token-authenticated, no cookies: CSRF does not apply
        if request.method == "POST":
            token = request.form.get("_csrf") or ""
            expected = session.get("_csrf") or ""
            if not token or not expected or not secrets.compare_digest(token.encode(), expected.encode()):
                abort(400, description="Your session expired or the form was not valid "
                                       "(missing security token). Reload the page and try again.")


ERROR_TEXT = {
    400: ("Bad request", "The request could not be processed. If you submitted a form, "
                         "reload the page and try again."),
    403: ("Access denied", "You don't have permission to do this. Ask an administrator "
                           "if you need access."),
    404: ("Page not found", "The page you are looking for does not exist or was removed."),
    405: ("Not allowed", "This action is not allowed here."),
    413: ("File too large", "The uploaded file is larger than the 5 MB limit."),
    500: ("Something went wrong", "An unexpected error occurred. It has been logged; "
                                  "please try again."),
}


def _setup_errors(app: Flask) -> None:
    from flask import g, render_template
    from werkzeug.exceptions import HTTPException

    def render(code: int, detail: str | None = None):
        title, message = ERROR_TEXT.get(code, ("Error", "An error occurred."))
        # Werkzeug's default descriptions are generic; show our own unless we set a specific one.
        return render_template("error.html", code=code, title=title,
                               message=detail or message), code

    # Unhandled exceptions arrive here as a 500 InternalServerError after Flask has logged
    # them. In debug mode and tests Flask re-raises them instead, so tracebacks stay visible.
    @app.errorhandler(HTTPException)
    def http_error(e: HTTPException):
        from .api import api_error, is_api_request
        if is_api_request():  # the API always answers in JSON
            data = getattr(e, "data", None) or {}
            message = data.get("message") or (
                e.description if e.description != type(e).description else e.name)
            return api_error(e.code or 500, message, data.get("errors") or data.get("messages"))
        if e.code not in ERROR_TEXT:
            return e  # e.g. 3xx: keep Werkzeug's response
        g.setdefault("user", None)  # CSRF errors happen before the login check sets it
        custom = e.description if e.description != type(e).description else None
        return render(e.code, custom)


# Content Security Policy: the browser only runs scripts and styles from our own server,
# so injected HTML cannot run JavaScript, and no other site can show the app in a frame.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
# Swagger UI (/api/docs) loads its files from a CDN and uses one inline script.
SWAGGER_CDN = "https://cdn.jsdelivr.net"
CSP_SWAGGER = (f"default-src 'self'; script-src 'self' 'unsafe-inline' {SWAGGER_CDN}; "
               f"style-src 'self' 'unsafe-inline' {SWAGGER_CDN}; img-src 'self' data: {SWAGGER_CDN}; "
               "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")


def _setup_security_headers(app: Flask) -> None:
    """Add browser security headers to every response (a route may set its own)."""

    @app.after_request
    def security_headers(response):
        h = response.headers
        docs = request.path == "/api/docs" or request.path.startswith("/api/docs/")
        h.setdefault("Content-Security-Policy", CSP_SWAGGER if docs else CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")  # older browsers; CSP frame-ancestors for new ones
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.is_secure:  # over HTTPS only: browsers then refuse plain HTTP for a year
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.endpoint != "static":
            # Pages show stock and prices: don't keep them in the browser cache, so after
            # signing out the Back button cannot show them again.
            h.setdefault("Cache-Control", "no-store")
        return response


def _setup_filters(app: Flask) -> None:
    @app.template_filter("money")
    def money(value) -> str:
        if value is None:
            return "-"
        amount = float(value)
        return f"-€{-amount:,.2f}" if amount < 0 else f"€{amount:,.2f}"

    from datetime import timezone
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(app.config["TIMEZONE"])

    @app.template_filter("dt")
    def dt(value) -> str:
        """Timestamps are stored in UTC; show them in the configured local timezone."""
        if not value:
            return "-"
        return value.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%d.%m.%Y %H:%M")
