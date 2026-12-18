"""User management (admins only): create users, change roles, reset passwords, disable.

An admin cannot change their own role or disable themselves, so there is always at
least one active admin (the one doing the change).
"""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from . import audit, db
from .auth import admin_required, validate_new_user, validate_password
from .models import Role, User

bp = Blueprint("users", __name__, url_prefix="/users")


class UserError(ValueError):
    pass


def create_user(username: str, password: str, role: str = Role.STAFF) -> User:
    """Create a user. Used by the Users page and the `create-user` CLI command."""
    username = (username or "").strip().lower()
    error = validate_new_user(username, password)
    if error:
        raise UserError(error)
    if role not in Role.ALL:
        raise UserError("Unknown role.")
    if db.session.scalar(select(User).where(User.username == username)):
        raise UserError(f"User '{username}' already exists.")
    user = User(username=username, role=role, active=True)
    user.set_password(password)
    db.session.add(user)
    audit.log(audit.Action.USER_CREATE, username, {"role": role})
    db.session.commit()
    return user


def _other_user(user_id: int) -> User:
    """Load a user that is not the signed-in admin (admins cannot lock themselves out)."""
    user = db.get_or_404(User, user_id)
    if user.id == g.user.id:
        abort(400, description="You cannot change your own role or status.")
    return user


@bp.route("", methods=["GET", "POST"])
@admin_required
def list_users():
    if request.method == "POST":
        try:
            u = create_user(request.form.get("username"), request.form.get("password") or "",
                            request.form.get("role", Role.STAFF))
            flash(f"User '{u.username}' created as {u.role_label}.", "success")
            return redirect(url_for("users.list_users"))
        except UserError as e:
            db.session.rollback()
            flash(str(e), "error")
    users = db.session.scalars(select(User).order_by(User.username)).all()
    return render_template("users.html", users=users, roles=Role, form=request.form)


@bp.post("/<int:user_id>/role")
@admin_required
def set_role(user_id):
    user = _other_user(user_id)
    role = request.form.get("role")
    if role not in Role.ALL:
        abort(400)
    if role != user.role:
        audit.log(audit.Action.USER_ROLE, user.username, {"changes": {"role": [user.role, role]}})
        user.role = role
        db.session.commit()
    flash(f"'{user.username}' is now {user.role_label}.", "success")
    return redirect(url_for("users.list_users"))


@bp.post("/<int:user_id>/active")
@admin_required
def set_active(user_id):
    user = _other_user(user_id)
    active = request.form.get("active") == "1"
    if active != user.active:
        audit.log(audit.Action.USER_STATUS, user.username,
                  {"changes": {"status": ["enabled" if user.active else "disabled",
                                          "enabled" if active else "disabled"]}})
        user.active = active
        db.session.commit()
    flash(f"'{user.username}' {'enabled' if user.active else 'disabled'}.", "success")
    return redirect(url_for("users.list_users"))


@bp.post("/<int:user_id>/password")
@admin_required
def reset_password(user_id):
    user = db.get_or_404(User, user_id)
    password = request.form.get("password") or ""
    error = validate_password(password)
    if error:
        flash(error, "error")
    else:
        user.set_password(password)
        audit.log(audit.Action.USER_PASSWORD_RESET, user.username)
        db.session.commit()
        flash(f"Password for '{user.username}' reset. Ask them to change it after signing in.",
              "success")
    return redirect(url_for("users.list_users"))
