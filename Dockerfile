# StockFlow - production image
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first, so this layer is cached when only the code changes
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY migrations ./migrations
COPY data ./data
COPY wsgi.py run.py ./

# Run as an unprivileged user; the database and secret key live in /app/instance
RUN useradd --create-home --uid 1000 stockflow \
    && mkdir -p /app/instance \
    && chown -R stockflow:stockflow /app/instance
USER stockflow
VOLUME ["/app/instance"]

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4)" || exit 1

CMD ["waitress-serve", "--listen=0.0.0.0:8000", "--threads=8", "wsgi:app"]
