"""Login / logout and access control.

Every page except the login page requires a signed-in, active user.
Pages that change the catalogue, prices, suppliers or users also require an admin
(see `admin_required`).
"""
import threading
import time
from functools import wraps

from flask import (
    Blueprint,
    Flask,
    abort,
    current_app,
    flash,
    g,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload
from werkzeug.security import generate_password_hash

from . import audit, db
from .models import ApiToken, User, utcnow

bp = Blueprint("auth", __name__)

PUBLIC_ENDPOINTS = {"auth.login", "static"}
MIN_PASSWORD_LENGTH = 8

# Checked when the username does not exist, so a wrong username takes as long as a
# wrong password and response times do not reveal which usernames exist.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


class LoginThrottle:
    """Blocks an IP address after too many failed sign-ins within a time window.

    Kept in memory: simple and enough for a single server process (waitress is one
    process with threads). It resets when the app restarts. Behind a reverse proxy,
    set TRUST_PROXY=1 so the real client IP is used instead of the proxy's.
    """

    def __init__(self, max_attempts: int, window_seconds: int):
        self.max_attempts = max_attempts
        self.window = window_seconds
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        times = [t for t in self._failures.get(key, []) if now - t < self.window]
        if times:
            self._failures[key] = times
        else:
            self._failures.pop(key, None)
        return times

    def retry_after(self, key: str) -> int:
        """Seconds until `key` may try again; 0 if not blocked."""
        now = time.monotonic()
        with self._lock:
            times = self._recent(key, now)
            if len(times) < self.max_attempts:
                return 0
            return max(1, int(self.window - (now - times[0])))

    def failed(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._failures) > 10_000:  # bound memory: forget expired entries
                for k in list(self._failures):
                    self._recent(k, now)
            self._recent(key, now)
            self._failures.setdefault(key, []).append(now)

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def _throttle() -> LoginThrottle:
    return current_app.extensions["login_throttle"]


def init_auth(app: Flask) -> None:
    app.register_blueprint(bp)
    app.extensions["login_throttle"] = LoginThrottle(
        app.config["LOGIN_MAX_ATTEMPTS"], app.config["LOGIN_WINDOW_SECONDS"])

    @app.before_request
    def require_login():
        from .api import authenticate_api_request, is_api_request
        if is_api_request():
            # The API signs in with a bearer token only, never with the session cookie.
            g.user = None
            return authenticate_api_request()
        uid = session.get("user_id")
        g.user = db.session.get(User, uid) if uid else None
        if g.user is not None and not g.user.active:
            session.clear()  # account was disabled: sign out on the next request
            g.user = None
        if g.user is None and request.endpoint not in PUBLIC_ENDPOINTS:
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))


def admin_required(view):
    """Allow the view only for admins; everyone else gets 403 Forbidden."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.user is None or not g.user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def _safe_next(target: str | None) -> str:
    """Only follow redirects to paths on this site (no open redirect)."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("main.dashboard")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("main.dashboard"))
    next_url = request.values.get("next", "")
    status = 200
    if request.method == "POST":
        client = request.remote_addr or "unknown"
        wait = _throttle().retry_after(client)
        if wait:
            minutes = -(-wait // 60)  # round up
            flash(f"Too many failed sign-in attempts. Try again in {minutes} "
                  f"minute{'s' if minutes != 1 else ''}.", "error")
            status = 429
        else:
            username = (request.form.get("username") or "").strip().lower()
            password = request.form.get("password") or ""
            user = db.session.scalar(select(User).where(User.username == username))
            if user is None:
                User(password_hash=_DUMMY_HASH).check_password(password)
                user_ok = False
            else:
                user_ok = user.check_password(password)
            if not user_ok:
                _throttle().failed(client)
                current_app.logger.warning("Failed sign-in for %r from %s", username, client)
                audit.log(audit.Action.LOGIN_FAILED, username[:80] or None,
                          {"reason": "unknown user" if user is None else "wrong password"},
                          commit=True)  # no user: we don't know who tried
                flash("Invalid username or password.", "error")
            elif not user.active:
                audit.log(audit.Action.LOGIN_FAILED, user.username, {"reason": "account disabled"},
                          commit=True)
                flash("This account is disabled. Ask an administrator.", "error")
            else:
                _throttle().succeeded(client)
                session.clear()  # drop any pre-login session data (session fixation)
                session["user_id"] = user.id
                current_app.logger.info("User %r signed in from %s", user.username, client)
                audit.log(audit.Action.LOGIN, user.username, user=user, commit=True)
                return redirect(_safe_next(next_url))
    no_users = not db.session.scalar(select(func.count(User.id)))
    return render_template("login.html", next=next_url, no_users=no_users), status


@bp.post("/logout")
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"))


@bp.route("/account/password", methods=["GET", "POST"])
def change_password():
    """Any signed-in user can change their own password."""
    if request.method == "POST":
        current = request.form.get("current_password") or ""
        new = request.form.get("new_password") or ""
        error = None
        if not g.user.check_password(current):
            error = "Current password is wrong."
        elif new != request.form.get("confirm_password"):
            error = "The new passwords do not match."
        else:
            error = validate_password(new)
        if error:
            flash(error, "error")
        else:
            g.user.set_password(new)
            audit.log(audit.Action.PASSWORD_CHANGE, g.user.username)
            db.session.commit()
            flash("Password changed.", "success")
            return redirect(url_for("main.dashboard"))
    return render_template("change_password.html")


# ---------- API tokens (admins only) ----------
# A token lets a program act as one user, with that user's role. Only admins can issue and
# see tokens, so no one can quietly hand out access to the API.

MAX_ACTIVE_TOKENS = 10  # per user


@bp.route("/account/tokens", methods=["GET", "POST"])
@admin_required
def api_tokens():
    new_token = owner = None
    active_users = db.session.scalars(
        select(User).where(User.active.is_(True)).order_by(User.username)).all()
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        owner = db.session.get(User, request.form.get("user_id", type=int) or g.user.id)
        if owner is None or not owner.active:
            flash("Choose an active user for the token.", "error")
        elif not name or len(name) > 80:
            flash("Give the token a name (max 80 characters), e.g. 'Shop integration'.", "error")
        elif db.session.scalar(select(func.count(ApiToken.id)).where(
                ApiToken.user_id == owner.id, ApiToken.revoked_at.is_(None))) >= MAX_ACTIVE_TOKENS:
            flash(f"'{owner.username}' already has {MAX_ACTIVE_TOKENS} active tokens. "
                  "Revoke one first.", "error")
        else:
            record, new_token = ApiToken.generate(owner, name, created_by=g.user)
            db.session.add(record)
            audit.log(audit.Action.TOKEN_CREATE, name,
                      {"acts_as": owner.username, "role": owner.role, "token": record.hint + "…"})
            db.session.commit()
            current_app.logger.info("Admin %r created API token %r for user %r",
                                    g.user.username, name, owner.username)
    tokens = db.session.scalars(
        select(ApiToken).options(joinedload(ApiToken.user), joinedload(ApiToken.created_by))
        .order_by(ApiToken.revoked_at.is_not(None), ApiToken.created_at.desc())).all()
    # The plain token is rendered once, in this response only; it is never stored.
    response = make_response(render_template(
        "api_tokens.html", tokens=tokens, new_token=new_token,
        new_owner=owner if new_token else None, users=active_users))
    response.headers["Cache-Control"] = "no-store"  # keep it out of the browser cache
    return response


@bp.post("/account/tokens/<int:token_id>/revoke")
@admin_required
def revoke_api_token(token_id):
    record = db.session.get(ApiToken, token_id)
    if record is None:
        abort(404)
    if record.revoked_at is None:
        record.revoked_at = utcnow()
        audit.log(audit.Action.TOKEN_REVOKE, record.name,
                  {"acts_as": record.user.username, "token": record.hint + "…"})
        db.session.commit()
        current_app.logger.info("Admin %r revoked API token %r of user %r",
                                g.user.username, record.name, record.user.username)
        flash(f"Token '{record.name}' revoked. Programs using it can no longer connect.", "success")
    return redirect(url_for("auth.api_tokens"))


def validate_password(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    return None


def validate_new_user(username: str, password: str) -> str | None:
    """Return an error message, or None if the username/password are acceptable."""
    if not username:
        return "Username is required."
    if len(username) > 80:
        return "Username is too long (max 80 characters)."
    return validate_password(password)
