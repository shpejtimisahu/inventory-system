"""Browser security headers (Content Security Policy and friends)."""
import re

import pytest


def test_pages_send_security_headers(client):
    r = client.get("/")
    h = r.headers
    csp = h["Content-Security-Policy"]
    assert "script-src 'self';" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert h["Referrer-Policy"] == "same-origin"
    assert "camera=()" in h["Permissions-Policy"]
    assert h["Cross-Origin-Opener-Policy"] == "same-origin"
    assert h["Cache-Control"] == "no-store"


def test_login_page_and_errors_have_headers(anon_client):
    assert "Content-Security-Policy" in anon_client.get("/login").headers
    assert "Content-Security-Policy" in anon_client.get("/no-such-page").headers


def test_api_responses_have_headers(anon_client):
    r = anon_client.get("/api/v1/products")
    assert r.status_code == 401 and r.headers["X-Content-Type-Options"] == "nosniff"


def test_swagger_docs_may_load_the_cdn(anon_client):
    csp = anon_client.get("/api/docs").headers["Content-Security-Policy"]
    assert "https://cdn.jsdelivr.net" in csp and "frame-ancestors 'none'" in csp


def test_static_files_can_be_cached(anon_client):
    r = anon_client.get("/static/app.js")
    assert r.status_code == 200 and r.headers.get("Cache-Control") != "no-store"
    r.close()


def test_hsts_only_over_https(anon_client):
    assert "Strict-Transport-Security" not in anon_client.get("/login").headers
    r = anon_client.get("/login", base_url="https://localhost")
    assert r.headers["Strict-Transport-Security"].startswith("max-age=")


@pytest.mark.parametrize("path", ["/", "/products", "/products/1", "/movements", "/movements/new",
                                  "/suppliers", "/reports", "/audit", "/users", "/account/tokens",
                                  "/account/password", "/no-such-page"])
def test_templates_have_no_inline_code(client, staff_user, product, path):
    """The CSP blocks inline scripts, event handlers and style attributes: keep them out."""
    from app.models import MovementType
    from app.services import record_movement
    record_movement(product.id, MovementType.OUT, 2)  # a sale, so Reports draws its bars
    r = client.get(path)
    assert r.status_code == (404 if path == "/no-such-page" else 200)
    html = r.data.decode()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\son[a-z]+=", html)
    assert "style=" not in html and "javascript:" not in html
