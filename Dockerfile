FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Install the service and its browser dependencies in one layer so that the
# Chromium build always matches the installed Playwright version.
COPY pyproject.toml README.md ./
COPY telegram-communities-2026-12-14.csv ./
COPY src ./src
RUN pip install . \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* /root/.cache

# Run as a non-root user; /app/data holds the Telethon session and the
# optional Chromium profile and is expected to be a volume.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data \
    && chown -R app:app /app /ms-playwright

USER app

VOLUME ["/app/data"]

CMD ["tg_clients_parser"]
