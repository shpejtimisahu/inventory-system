"""Entry point: `python run.py`."""
from dotenv import load_dotenv

load_dotenv()  # read .env before the app reads its settings (`flask` commands do this too)

from app import create_app
from app.cli import STARTER_DATA_DIR
from app.importer import load_starter_data

app = create_app()


def load_starter_products():
    """First start with an empty database: load data/suppliers.csv and data/products.csv."""
    with app.app_context():
        result = load_starter_data(STARTER_DATA_DIR)
        if result:
            print(f"Loaded starter data from data/: {result.summary()}")
            for err in result.errors:
                print("  ", err)


if __name__ == "__main__":
    load_starter_products()
    # Debug mode (auto-reload + interactive debugger) only when asked for: FLASK_DEBUG=1.
    # Never enable it on a server reachable by others - the debugger can run code.
    app.run()
