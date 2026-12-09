"""Checks for the Railway deployment setup."""

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def requirement_names(lines):
    return sorted(
        re.split(r"[=<>\[ ]", line.strip(), maxsplit=1)[0].lower()
        for line in lines
        if line.strip() and not line.startswith(("#", "-r"))
    )


def test_pyproject_lists_the_same_runtime_dependencies_as_requirements_txt():
    """Docker installs requirements.txt; pyproject.toml lists the same: keep them equal."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    from_pyproject = sorted(pyproject["project"]["dependencies"])
    from_requirements = sorted(
        line.strip()
        for line in (ROOT / "requirements.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )
    assert from_pyproject == from_requirements
    assert "django" in requirement_names(from_pyproject)


def test_python_version_is_pinned():
    assert (ROOT / ".python-version").read_text().strip() == "3.13"


def load_settings(**env) -> dict:
    """Import config.settings in a fresh process with the given environment."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "RAILWAY_"))}
    clean.update(
        DATABASE_URL="postgres://user:pw@db.example.com:5432/app",
        DJANGO_SECRET_KEY="test-only-secret-key-0123456789abcdefghijklmnopqrstuvwxyz",
        **env,
    )
    code = (
        "import json; from config import settings as s; "
        "print(json.dumps({'hosts': s.ALLOWED_HOSTS, 'origins': s.CSRF_TRUSTED_ORIGINS, "
        "'conn_max_age': s.DATABASES['default']['CONN_MAX_AGE'], "
        "'no_server_cursors': s.DATABASES['default'].get('DISABLE_SERVER_SIDE_CURSORS')}))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=clean,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


def test_on_railway_accepts_its_address_and_healthcheck():
    settings = load_settings(
        RAILWAY_ENVIRONMENT_NAME="production",
        RAILWAY_PUBLIC_DOMAIN="pocus.up.railway.app",
        DJANGO_ALLOWED_HOSTS="pocusatriver.com",
    )
    assert settings["hosts"] == [
        "pocusatriver.com",
        "pocus.up.railway.app",
        "healthcheck.railway.app",
    ]
    assert settings["origins"] == ["https://pocus.up.railway.app"]
    assert settings["conn_max_age"] == 600


def test_elsewhere_keeps_persistent_connections_and_only_listed_hosts():
    settings = load_settings(DJANGO_ALLOWED_HOSTS="pocusatriver.com")
    assert settings["hosts"] == ["pocusatriver.com"]
    assert settings["conn_max_age"] == 600


def test_server_side_cursors_are_off_for_connection_poolers():
    assert load_settings()["no_server_cursors"] is True


def test_healthcheck_answers_over_plain_http_in_production():
    """Railway's healthcheck uses http://; the HTTPS redirect must not turn it into a 301."""
    code = (
        "import django; django.setup(); from django.test import Client; "
        "r = Client().get('/healthz/', HTTP_HOST='healthcheck.railway.app'); "
        "print(r.status_code)"
    )
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "RAILWAY_"))}
    clean.update(
        DJANGO_SETTINGS_MODULE="config.settings",
        DJANGO_SECRET_KEY="test-only-secret-key-0123456789abcdefghijklmnopqrstuvwxyz",
        RAILWAY_ENVIRONMENT_NAME="production",
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=clean, capture_output=True, text=True
    )
    assert out.stdout.strip() == "200", out.stderr


def test_no_vercel_leftovers():
    for name in ["vercel.json", ".vercelignore", "scripts/vercel_build.py"]:
        assert not (ROOT / name).exists()
    assert "vercel" not in (ROOT / "pyproject.toml").read_text().lower()
    assert '"scripts/start.py"' in (ROOT / "Dockerfile").read_text()
