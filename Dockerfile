# Web service image. Cron services should use Railpack (see railway/cron-*.json)
# so they do not pull Chromium.
FROM python:3.11.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# libatomic1 is required before `playwright install`: the driver is a Node
# binary that will not start on slim images without it, so --with-deps never runs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        libatomic1 \
        fontconfig \
        libjpeg62-turbo \
        libxrender1 \
        libxext6 \
        xfonts-75dpi \
        xfonts-base \
    && curl -fsSL -o /tmp/wkhtmltox.deb \
        https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6.1-3/wkhtmltox_0.12.6.1-3.bookworm_amd64.deb \
    && apt-get install -y --no-install-recommends /tmp/wkhtmltox.deb \
    && rm -rf /tmp/wkhtmltox.deb /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && mkdir -p /ms-playwright \
    && playwright install --with-deps chromium

COPY . .

RUN useradd --create-home --uid 10001 app \
    && chown -R app:app /app /ms-playwright
USER app

EXPOSE 8080

CMD ["gunicorn", "-c", "gunicorn.conf.py", "app:app"]
