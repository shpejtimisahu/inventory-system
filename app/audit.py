"""Audit log: record who changed what. See models.AuditEntry."""
from decimal import Decimal

from flask import g, has_request_context, request

from . import db
from .models import AuditEntry, User


class Action:
    LOGIN = "auth.login"
    LOGIN_FAILED = "auth.login_failed"
    PASSWORD_CHANGE = "auth.password_change"   # a user changed their own password
    USER_CREATE = "user.create"
    USER_ROLE = "user.role"
    USER_STATUS = "user.status"                # enabled / disabled
    USER_PASSWORD_RESET = "user.password_reset"
    TOKEN_CREATE = "token.create"
    TOKEN_REVOKE = "token.revoke"
    PRODUCT_CREATE = "product.create"
    PRODUCT_UPDATE = "product.update"
    SUPPLIER_CREATE = "supplier.create"
    DATA_RESET = "data.reset"
    DATA_SEED = "data.seed"

    LABELS = {
        LOGIN: "Signed in", LOGIN_FAILED: "Failed sign-in", PASSWORD_CHANGE: "Changed own password",
        USER_CREATE: "Created user", USER_ROLE: "Changed role", USER_STATUS: "Enabled / disabled user",
        USER_PASSWORD_RESET: "Reset password", TOKEN_CREATE: "Created API token",
        TOKEN_REVOKE: "Revoked API token", PRODUCT_CREATE: "Created product",
        PRODUCT_UPDATE: "Edited product", SUPPLIER_CREATE: "Created supplier",
        DATA_RESET: "Deleted inventory data", DATA_SEED: "Loaded demo data",
    }
    # For the filter on the audit page: group name -> action prefix
    GROUPS = {"auth": "Sign-in", "user": "Users", "token": "API tokens", "product": "Products",
              "supplier": "Suppliers", "data": "Data"}
    # Shown in red: worth a second look
    WARN = {LOGIN_FAILED, USER_ROLE, USER_STATUS, USER_PASSWORD_RESET, TOKEN_CREATE, DATA_RESET}


def _plain(value):
    """Make a value JSON-friendly (prices are Decimals)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def log(action: str, target: str | None = None, details: dict | None = None, *,
        user: User | None = None, commit: bool = False) -> AuditEntry:
    """Add an audit entry to the session.

    By default it is saved by the caller's next commit, in the same transaction as the
    change itself, so a change is never saved without its entry (or the other way round).
    `user` defaults to the signed-in user; outside a request (CLI) it is None.
    """
    if user is None and has_request_context():
        user = g.get("user")
    entry = AuditEntry(
        action=action,
        target=(target or "")[:200] or None,
        details=_plain(details) if details else None,
        user_id=user.id if user is not None else None,
        ip=((request.remote_addr or "")[:45] or None) if has_request_context() else None,
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry


def changes(before: dict, after: dict) -> dict:
    """{"field": [old, new]} for the fields whose value changed."""
    # Compare the values themselves, so 0 and 0.00 count as the same price
    return {k: [_plain(before.get(k)), _plain(after[k])] for k in after if before.get(k) != after[k]}
