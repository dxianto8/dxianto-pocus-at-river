"""
Start the site on Railway (or any host that runs the Docker image):

1. Apply database migrations.
2. Create the first admin login from DJANGO_SUPERUSER_* variables, if one is set up and
   doesn't exist yet (see bookings/management/commands/ensure_admin.py).
3. Replace this process with gunicorn, listening on Railway's $PORT.

Run one replica of the web service: two copies starting at once would both try to migrate.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def manage(*args: str) -> None:
    subprocess.run([sys.executable, "manage.py", *args], cwd=ROOT, check=True)


def gunicorn_command() -> list[str]:
    return [
        "gunicorn",
        "config.wsgi",
        "--bind",
        f"0.0.0.0:{os.environ.get('PORT', '8000')}",
        # Threads keep the site answering while one request waits on Claude or Stripe.
        "--worker-class",
        "gthread",
        "--workers",
        os.environ.get("WEB_CONCURRENCY", "2"),
        "--threads",
        os.environ.get("GUNICORN_THREADS", "4"),
        # Reading a long menu with Claude can take a few minutes.
        "--timeout",
        "300",
        "--access-logfile",
        "-",
    ]


def main() -> None:
    print("Applying database migrations...", flush=True)
    manage("migrate", "--noinput")
    print("Checking the admin login...", flush=True)
    manage("ensure_admin")
    command = gunicorn_command()
    os.chdir(ROOT)
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
