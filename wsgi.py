"""Production entry point.

    waitress-serve --listen=0.0.0.0:8000 wsgi:app

Unlike `python run.py` (development server), this does not load demo data, never
enables the debugger, and uses waitress: a production-quality server that runs on
Windows and Linux. Database migrations are applied when the app is created.
"""
from dotenv import load_dotenv

load_dotenv()  # settings from .env; real environment variables take precedence

from app import create_app

app = create_app()
