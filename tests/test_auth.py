import pytest

from app import create_app


@pytest.mark.parametrize("url", ["/", "/products", "/movements", "/suppliers",
                                 "/movements/export.csv", "/products/import/template.csv"])
def test_pages_require_login(anon_client, url):
    r = anon_client.get(url)
    assert r.status_code == 302
    assert "/login" in r.headers["Location"]


def test_post_requires_login(anon_client):
    r = anon_client.post("/suppliers", data={"name": "Sneaky"})
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_login_success_redirects_to_next(anon_client, user):
    r = anon_client.post("/login", data={"username": "Tester", "password": "correct-horse",
                                         "next": "/products"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/products")
    assert anon_client.get("/products").status_code == 200


def test_login_wrong_password(anon_client, user):
    r = anon_client.post("/login", data={"username": "tester", "password": "wrong"})
    assert b"Invalid username or password" in r.data
    assert anon_client.get("/").status_code == 302


def test_login_unknown_user(anon_client, user):
    r = anon_client.post("/login", data={"username": "nobody", "password": "correct-horse"})
    assert b"Invalid username or password" in r.data


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/", "/\\evil.example"])
def test_login_ignores_external_next(anon_client, user, target):
    r = anon_client.post("/login", data={"username": "tester", "password": "correct-horse",
                                         "next": target})
    assert r.headers["Location"] in ("/", "http://localhost/")


def test_logout(client):
    assert client.get("/").status_code == 200
    r = client.post("/logout")
    assert r.status_code == 302
    assert client.get("/").status_code == 302


def test_login_page_hints_when_no_users(anon_client):
    assert b"create-user" in anon_client.get("/login").data


def test_create_user_cli(app):
    runner = app.test_cli_runner()
    r = runner.invoke(args=["create-user", "Admin", "--password", "s3cret-pass"])
    assert r.exit_code == 0, r.output
    r = runner.invoke(args=["create-user", "admin", "--password", "s3cret-pass"])
    assert r.exit_code != 0 and "already exists" in r.output
    r = runner.invoke(args=["create-user", "bob", "--password", "short"])
    assert r.exit_code != 0 and "at least" in r.output


def test_no_default_secret_key(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    a = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    assert a.config["SECRET_KEY"] not in ("", "dev-change-me")
    assert len(a.config["SECRET_KEY"]) >= 32
