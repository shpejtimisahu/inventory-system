"""REST API with OpenAPI (Swagger) documentation.

- Endpoints:  /api/v1/...
- Docs:       /api/docs (Swagger UI, try requests in the browser), /api/openapi.json
- Auth:       `Authorization: Bearer <token>` with a personal API token (created on the
              "API tokens" page or with `flask create-token`). The token acts with its
              owner's role, so admin-only actions need an admin's token.

The API never uses the browser's session cookie, so it needs no CSRF token and cannot
be triggered by another website.
"""
from flask import Flask, g, jsonify, request
from flask_smorest import Api
from sqlalchemy import select

from .. import db
from ..models import ApiToken, User, utcnow

API_PREFIX = "/api/"
PUBLIC_API_PATHS = {"/api/docs", "/api/openapi.json"}  # the documentation itself


def init_api(app: Flask) -> None:
    app.config.update(
        API_TITLE="StockFlow API",
        API_VERSION="v1",
        OPENAPI_VERSION="3.0.3",
        OPENAPI_URL_PREFIX="/api",
        OPENAPI_JSON_PATH="openapi.json",
        OPENAPI_SWAGGER_UI_PATH="/docs",
        OPENAPI_SWAGGER_UI_URL="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/",
        API_SPEC_OPTIONS={
            "info": {"description": "Inventory REST API. Create a token on the *API tokens* page "
                                    "in the app, then click **Authorize** and paste it."},
            "security": [{"bearerAuth": []}],
            "components": {"securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer"}}},
        },
    )
    api = Api(app)  # one per app (tests create several apps)
    from .resources import blp
    api.register_blueprint(blp)


def is_api_request() -> bool:
    return request.path.startswith(API_PREFIX) or request.path == "/api"


def authenticate_api_request():
    """Set g.user from the bearer token. Returns an error response, or None if OK."""
    if request.path in PUBLIC_API_PATHS or request.path.startswith("/api/docs/"):
        return None
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return api_error(401, "Missing API token. Send 'Authorization: Bearer <token>'.")
    record = db.session.scalar(select(ApiToken).where(ApiToken.token_hash == ApiToken.hash(token.strip())))
    user = db.session.get(User, record.user_id) if record else None
    if record is None or not record.active or user is None or not user.active:
        return api_error(401, "Invalid or revoked API token.")
    # Record usage at most once a minute, so busy integrations don't write on every call
    now = utcnow()
    if record.last_used_at is None or (now - record.last_used_at).total_seconds() > 60:
        record.last_used_at = now
        db.session.commit()
    g.user = user
    g.api_token = record
    return None


def api_error(status: int, message: str, errors=None):
    """Error body used by every API response: {"code", "status", "message", "errors"?}."""
    from werkzeug.http import HTTP_STATUS_CODES
    body = {"code": status, "status": HTTP_STATUS_CODES.get(status, "Error"), "message": message}
    if errors:
        body["errors"] = errors
    response = jsonify(body)
    response.status_code = status
    if status == 401:
        response.headers["WWW-Authenticate"] = 'Bearer realm="StockFlow API"'
    return response
