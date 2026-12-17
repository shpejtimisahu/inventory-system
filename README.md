# StockFlow – Inventory Management System

[![CI](https://github.com/YOUR-GITHUB-USERNAME/inventory-system/actions/workflows/ci.yml/badge.svg)](https://github.com/YOUR-GITHUB-USERNAME/inventory-system/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A web-based inventory management system built with **Python, Flask and SQLAlchemy**.
It tracks stock movements (goods in, goods out and stock-count adjustments) through an
auditable ledger, alerts when products fall below their reorder level, and exports
movement history to CSV. Users sign in with an **admin** or **staff** role.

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

**Catalogue**
- Products (SKU, category, cost/sale price, reorder level) and suppliers
- **Bulk import from CSV or Excel (.xlsx)**: upload page with template, accepts `,` or `;`
  separators and `5.50` / `5,50` prices; existing SKUs are skipped, errors reported per row,
  each row saved completely or not at all
- **Starter catalogue**: on first start the app loads `data/suppliers.csv` and `data/products.csv`

**Users and security**
- **Sign-in required** on every page, with two roles:
  - **Staff**: view everything, record stock in / out / adjustments, export CSV
  - **Admin**: also create and edit products and prices, import, add suppliers, and manage
    users on the **Users** page (add, change role, reset password, disable)
- Every user can change their own password (click your name in the top bar)
- Hashed passwords, **login rate limiting** (5 failed attempts → 15-minute block per IP),
  CSRF protection on all forms, protection against CSV/Excel formula injection in exports
- Friendly error pages (403, 404, 500), responsive layout for mobile

## Tech stack

| Layer      | Technology |
|------------|------------|
| Backend    | Python 3.10+, Flask 3 (application factory, blueprints) |
| Database   | SQLAlchemy 2 ORM, SQLite or PostgreSQL, **Alembic migrations** (Flask-Migrate) |
| Frontend   | Jinja2 templates, plain CSS, server-rendered SVG chart (no JavaScript needed) |
| Server     | waitress (production), Docker / Docker Compose |
| Quality    | pytest (88 tests), ruff linter, GitHub Actions CI on Linux and Windows |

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
- **Timezones**: timestamps are stored in UTC; the dashboard chart, date filters and all
  displayed times use the configured local timezone.

## Getting started (development)

```bash
git clone https://github.com/YOUR-GITHUB-USERNAME/inventory-system.git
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
ruff check .            # code style and common bugs
```

Both run automatically on GitHub for every push and pull request (see `.github/workflows/ci.yml`).

### Command-line tools

```bash
flask --app run create-user <name> [--role admin|staff]   # default: staff
flask --app run set-password <name>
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
| `DATABASE_URL` | `sqlite:///instance/inventory.db` | e.g. `postgresql://user:pass@host/db` |
| `TIMEZONE`     | `Europe/Belgrade` | Timezone used for dates and the dashboard chart |
| `FLASK_DEBUG`  | `0` | `1` enables the debugger and auto-reload (development only) |
| `SESSION_COOKIE_SECURE` | `0` | `1` when served over HTTPS |
| `TRUST_PROXY`  | `0` | `1` when running behind one reverse proxy (nginx, Caddy, a load balancer) |
| `AUTO_MIGRATE` | `1` | `0` to apply database migrations manually |

## Project structure

```
app/
  __init__.py      application factory, config, CSRF, error pages, migrations on start-up
  auth.py          sign-in / sign-out, login required, admin_required, rate limiting
  users.py         Users page for admins (create, role, reset password, disable)
  models.py        User, Product, Supplier, StockMovement
  services.py      business rules (record_movement, create_product, dashboard stats)
  routes.py        HTTP routes (dashboard, products, movements, suppliers, CSV export)
  importer.py      CSV / Excel import
  cli.py           command-line tools
  templates/       Jinja2 templates
  static/style.css
migrations/        Alembic database migrations
data/              starter suppliers.csv and products.csv
tests/             pytest suite
run.py             development entry point
wsgi.py            production entry point (waitress)
Dockerfile, docker-compose.yml
```

## Possible extensions

- Self-registration with admin approval
- Multiple warehouses and transfers between them
- Purchase orders and customer sales documents
- Barcode scanning, REST API

## Screenshots

| Product detail | Stock-out with validation | Mobile |
|---|---|---|
| ![Product](docs/product.png) | ![Error](docs/error.png) | ![Mobile](docs/mobile.png) |

## License

[MIT](LICENSE)
