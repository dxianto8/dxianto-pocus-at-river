FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# DEV=true (set by docker-compose.yml) adds pytest, ruff and Playwright's Chromium for running tests.
ARG DEV=false
COPY requirements.txt requirements-dev.txt ./
RUN if [ "$DEV" = "true" ]; then \
      pip install -r requirements-dev.txt && playwright install --with-deps chromium; \
    else \
      pip install -r requirements.txt; \
    fi

COPY . .

# Collect static files at build time. The values here exist only so settings can load.
RUN DJANGO_SECRET_KEY=build-only DATABASE_URL=postgres://build@localhost/build \
    python manage.py collectstatic --noinput

EXPOSE 8000

# Apply any new migrations, create the first admin login if set up, then serve on $PORT
# (Railway sets it). A Railway cron service overrides this with its own start command.
CMD ["python", "scripts/start.py"]
