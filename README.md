# StockFlow – Inventory Management System

[![CI](https://github.com/shpejtimisahu/inventory-system/actions/workflows/ci.yml/badge.svg)](https://github.com/shpejtimisahu/inventory-system/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
[![Coverage](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/shpejtimisahu/inventory-system/badges/coverage.json)](https://github.com/shpejtimisahu/inventory-system/actions/workflows/ci.yml)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-tested-336791)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A web-based inventory management system built with **Python, Flask and SQLAlchemy**.
It tracks stock movements (goods in, goods out and stock-count adjustments) through an
auditable ledger, alerts when products fall below their reorder level, and exports
movement history to CSV. Users sign in with an **admin** or **staff** role, and other
programs can connect through a documented **REST API**.

![Dashboard](docs/dashboard.png)

## Features

**Stock**
- **Stock in**: receive goods from suppliers with purchase price and PO/delivery-note reference
- **Stock out**: issue or sell goods; **overselling is blocked** (stock can never go negative)
- **Adjustments**: enter the physically counted quantity; the difference is recorded automatically
- **Full audit trail**: every change is an immutable movement with a running balance and
  **the user who made it**
- **Low-stock alerts** on the dashboard, with one-click restock
- **Dashboard**: KPIs, stock value at cost, 14-day in/out chart, recent activity
- **Movement history** with filters (product, type, date range), pagination and **CSV export**

**Reports (admins)**
- **Profit report**: sales revenue, cost of goods sold, gross profit and margin for this month,
  last month, the last 30 days, this year or any date range
- **Most profitable products** and **profit by category**
- **Slow-moving stock**: products in stock that haven't sold for 90 days, with the money tied up in them
- Stock lost or found in stock counts, purchases in the period, and **CSV export**

**Catalogue**
- Products (SKU, category, cost/sale price, reorder level) and suppliers
- **Weighted-average cost**: each purchase updates the product's average cost
  (10 × €500 + 10 × €600 → €550), so stock value and profit use what you really paid
- **Bulk import from CSV or Excel (.xlsx)**: upload page with template, accepts `,` or `;`
  separators and `5.50` / `5,50` prices; existing SKUs are skipped, errors reported per row,
  each row saved completely or not at all
- **Starter catalogue**: on first start the app loads `data/suppliers.csv` and `data/products.csv`

**Users and security**
- **Sign-in required** on every page, with two roles:
  - **Staff**: view everything, record stock in / out / adjustments, export CSV
  - **Admin**: also create and edit products and prices, import, add suppliers, and manage
    users on the **Users** page (add, change role, reset password, disable)
- **Audit log** (admins): who did what and when, with the old and new value. It covers sign-ins
  and failed attempts, users, roles, password resets, API tokens, products and prices,
  suppliers, and data resets. Entries can't be edited or deleted, and passwords are never logged
- Every user can change their own password (click your name in the top bar)
- Hashed passwords, **login rate limiting** (5 failed attempts → 15-minute block per IP),
  CSRF protection on all forms, protection against CSV/Excel formula injection in exports
- **Security headers**: a strict Content Security Policy (no inline JavaScript, no framing),
  `nosniff`, Referrer and Permissions policies, HSTS over HTTPS, and pages are not cached
- Friendly error pages (403, 404, 500), responsive layout for mobile

**REST API**
- JSON API under `/api/v1` for products, stock movements, suppliers and stats
- Interactive **Swagger documentation** at `/api/docs` (OpenAPI 3)
- API tokens **issued only by admins** (stored hashed, revocable). Each token acts as one
  user, with that user's role; admins see every token, who created it and when it was last used

## Tech stack

| Layer      | Technology |
|------------|------------|
| Backend    | Python 3.10+, Flask 3 (application factory, blueprints) |
| Database   | SQLAlchemy 2 ORM, SQLite (development) or PostgreSQL (production, psycopg 3), **Alembic migrations** (Flask-Migrate) |
| API        | REST + OpenAPI 3 / Swagger UI (flask-smorest, marshmallow), bearer-token auth |
| Frontend   | Jinja2 templates, plain CSS, server-rendered SVG chart; one small script for page helpers (no framework) |
| Server     | waitress (production), Docker / Docker Compose |
| Quality    | pytest (164 tests, coverage report), ruff linter, GitHub Actions CI on Linux, Windows and PostgreSQL |

## Design decisions

- **Ledger + cached balance.** `StockMovement` is an append-only ledger; `Product.quantity`
  is a cached balance updated in the same transaction. `flask check-stock` verifies that
  cached balances equal the ledger sum. Products with history cannot be deleted (foreign
  keys are enforced, also on SQLite), so the audit trail is never lost.
- **Single entry point for stock changes.** All changes go through `services.record_movement()`,
  which validates the input, prevents negative stock, re-reads and locks the product row
  (`SELECT … FOR UPDATE` on PostgreSQL/MySQL) against concurrent updates.
- **Database constraints as a second line of defence**: `CHECK (quantity >= 0)` and
  `CHECK (quantity_change <> 0)`.
- **Business logic separate from HTTP** (`services.py` vs `routes.py`), so it is tested directly.
- **Access control on the server**: admin-only pages are protected by `@admin_required`
  (403 otherwise); hiding buttons in the templates is only for convenience.
- **Cost of each sale is frozen.** Every movement stores the product's average cost at that
  moment (`unit_cost`), so later purchases never change past profit. Migration 0006 fills it
  in for older movements by replaying each product's history.
- **Audit entries are saved in the same transaction as the change**, so a change is never
  saved without its entry. Stock movements are not repeated there: the ledger already records
  them with their user.
- **Timezones**: timestamps are stored in UTC; the dashboard chart, date filters and all
  displayed times use the configured local timezone.

## Getting started (development)

```bash
git clone https://github.com/shpejtimisahu/inventory-system.git
cd inventory-system
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                 # Windows: copy .env.example .env  - then edit the values

flask --app run create-user admin    # asks for a password (min. 8 characters)
python run.py                        # open http://127.0.0.1:5000 and sign in
```

- The first user is always an admin. After that, admins add users on the **Users** page.
- On the first start (empty database) the 10 products and 3 suppliers in `data/` are loaded,
  each with its opening stock. Edit those CSV files before the first start to use your own.
- For auto-reload and the debugger set `FLASK_DEBUG=1` in `.env`. Never on a public server.

### Tests and linting

```bash
python -m pytest        # all tests
python -m pytest --cov  # with a test-coverage report (fails below 85%)
ruff check .            # code style and common bugs
```

The tests use an in-memory SQLite database by default. To run them on PostgreSQL, point
`TEST_DATABASE_URL` at an **empty test database** (all its tables are dropped):

```bash
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/stockflow_test python -m pytest
```

Everything runs automatically on GitHub for every push and pull request (see
`.github/workflows/ci.yml`): lint, tests on Python 3.10–3.13 (Linux and Windows), and the
full test suite plus the migrations on PostgreSQL 17.

### Command-line tools

```bash
flask --app run create-user <name> [--role admin|staff]   # default: staff
flask --app run set-password <name>
flask --app run create-token <user> <token-name>   # API token
flask --app run import-products my_products.xlsx           # bulk import (.csv or .xlsx)
flask --app run check-stock      # verify stock balances against the movement ledger
flask --app run reset-db         # delete all inventory data (users kept), reload data/
flask --app run seed --reset     # wipe inventory and fill with 60 days of demo history
```

### Database migrations

The schema is managed with Alembic (`migrations/`). Migrations are applied automatically
when the app starts (set `AUTO_MIGRATE=0` to do it manually with `flask --app run db upgrade`).
Databases created by older versions of the app are detected and upgraded in place.

After changing a model:

```bash
flask --app run db migrate -m "describe the change"   # creates migrations/versions/xxxx.py
# review the generated file, then:
flask --app run db upgrade
```

## REST API

Interactive documentation: **`/api/docs`** (try every endpoint in the browser) and the
OpenAPI spec at `/api/openapi.json`.

**1. Get a token.** Only admins can create tokens: click **API** in the top bar, choose the
user the token acts as, then *Create token*. Or, with access to the server:

```bash
flask --app run create-token admin "Shop integration"
```

The token is shown once and stored only as a hash. It has the same role as the user it
belongs to (staff: read + record movements; admin: also products and suppliers), so give a
program a staff user's token unless it needs more. Admins can revoke any token at any time;
disabling a user also stops all of their tokens.

**2. Call the API** with the token in the `Authorization` header:

```bash
# List products at or below their reorder level
curl -H "Authorization: Bearer sf_..." "http://127.0.0.1:5000/api/v1/products?low_stock=true"

# Record a sale of 3 units
curl -X POST -H "Authorization: Bearer sf_..." -H "Content-Type: application/json" \
     -d '{"product_id": 1, "type": "OUT", "quantity": 3, "reference": "INV-1001"}' \
     http://127.0.0.1:5000/api/v1/movements
```

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/v1/me` | any | The token's user |
| GET | `/api/v1/stats` | any | Totals, stock value, 30-day in/out |
| GET / POST | `/api/v1/products` | any / admin | List (search, filters, pages) / create |
| GET / PATCH | `/api/v1/products/{id}` | any / admin | Read / change details |
| GET / POST | `/api/v1/movements` | any | List (filters, pages) / record IN, OUT, ADJUST |
| GET | `/api/v1/movements/{id}` | any | Read one (movements are immutable) |
| GET / POST | `/api/v1/suppliers` | any / admin | List / create |

Lists are paginated with `?page=1&page_size=10` (pagination info in the `X-Pagination`
header). Money values are strings (`"12.50"`) so no precision is lost. Errors are JSON:
`{"code": 409, "status": "Conflict", "message": "Not enough stock for ..."}`. 401 = missing
or invalid token, 403 = role not allowed, 404 = not found, 409 = business rule (e.g. not
enough stock, duplicate SKU), 422 = invalid input (details in `errors`).

## Deployment

### With Docker

```bash
cp .env.example .env            # set SECRET_KEY (and DATABASE_URL for PostgreSQL)
docker compose up -d --build
docker compose exec web flask --app wsgi create-user admin
```

Open http://localhost:8000. The database and secret key are kept in the `stockflow-data` volume.

### Without Docker

```bash
pip install -r requirements.txt
waitress-serve --listen=0.0.0.0:8000 wsgi:app
```

`wsgi.py` is the production entry point: no demo data, no debugger.

### Public demo on Render (free)

`render.yaml` describes the demo. In Render: **New → Blueprint**, pick this repository, and
click **Apply**. Render installs the app and starts it with `DEMO_MODE=1`:

- the sign-in page shows the demo admin account (`demo` / `demo1234`),
- the database is filled with 60 days of demo data,
- passwords and user accounts cannot be changed, so no visitor can lock others out,
- the free plan's disk is wiped on every restart, so the demo resets itself.

The free plan sleeps after 15 minutes without visitors; the first visit after that takes
about a minute. Never use `DEMO_MODE` for a real shop.

**Production checklist**
- Set a strong `SECRET_KEY` and strong user passwords
- Serve over HTTPS (e.g. behind nginx or Caddy) and set `SESSION_COOKIE_SECURE=1`
- Behind a reverse proxy, set `TRUST_PROXY=1` so rate limiting sees the real client IP
- Keep `FLASK_DEBUG=0`
- Back up the database (`instance/inventory.db`, or your PostgreSQL database)

## Configuration

Settings are read from environment variables, or from `.env` (copied from `.env.example`;
ignored by git, so secrets never end up in the repository). Real environment variables
take precedence over `.env`.

| Variable       | Default | Purpose |
|----------------|---------|---------|
| `SECRET_KEY`   | random, saved in `instance/secret_key` | Signs session cookies. Set it explicitly when running several instances |
| `DATABASE_URL` | `sqlite:///instance/inventory.db` | e.g. `postgresql://user:pass@host/db` (`postgres://` also works) |
| `TIMEZONE`     | `Europe/Belgrade` | Timezone used for dates and the dashboard chart |
| `FLASK_DEBUG`  | `0` | `1` enables the debugger and auto-reload (development only) |
| `SESSION_COOKIE_SECURE` | `0` | `1` when served over HTTPS |
| `TRUST_PROXY`  | `0` | `1` when running behind one reverse proxy (nginx, Caddy, a load balancer) |
| `AUTO_MIGRATE` | `1` | `0` to apply database migrations manually |
| `DEMO_MODE`    | `0` | `1` for a public demo: demo account and data, users and passwords read-only |

## Project structure

```
app/
  __init__.py      application factory, config, CSRF, error pages, migrations on start-up
  audit.py         audit log: actions, log(), what changed
  auth.py          sign-in / sign-out, login required, admin_required, rate limiting, API tokens page
  api/             REST API: schemas.py (JSON shapes), resources.py (endpoints), token auth
  users.py         Users page for admins (create, role, reset password, disable)
  models.py        User, ApiToken, AuditEntry, Product, Supplier, StockMovement
  services.py      business rules (record_movement, create_product, dashboard stats)
  reports.py       profit, best sellers, categories, slow-moving stock
  routes.py        HTTP routes (dashboard, products, movements, suppliers, reports, CSV export)
  importer.py      CSV / Excel import
  cli.py           command-line tools, demo data
  demo.py          public demo mode (DEMO_MODE=1)
  templates/       Jinja2 templates
  static/          style.css, app.js (small page helpers)
migrations/        Alembic database migrations
data/              starter suppliers.csv and products.csv
tests/             pytest suite
run.py             development entry point
wsgi.py            production entry point (waitress)
Dockerfile, docker-compose.yml
render.yaml        public demo on Render
```

## Possible extensions

- Self-registration with admin approval
- Multiple warehouses and transfers between them
- Purchase orders and customer sales documents
- Barcode scanning

## Screenshots

| Product detail | Stock-out with validation | Mobile |
|---|---|---|
| ![Product](docs/product.png) | ![Error](docs/error.png) | ![Mobile](docs/mobile.png) |

## License

[MIT](LICENSE)
