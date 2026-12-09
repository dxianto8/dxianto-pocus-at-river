"""
Keys and settings for outside services, entered either in the admin (Integrations) or as
deployment environment variables.

An environment variable always wins, so a key set in Railway or Vercel can't be overridden from the
admin. Keys entered in the admin are stored encrypted with a key derived from
DJANGO_SECRET_KEY (old keys in DJANGO_SECRET_KEY_FALLBACKS still decrypt). If the secret key
changes without a fallback, saved keys can't be read and simply count as not set: enter them
again.

Every caller reads keys through get(), at the moment it needs them, so a key saved in the
admin takes effect on the next request without a redeploy.
"""

import base64
import hashlib
import os
from dataclasses import dataclass

from django.conf import settings


@dataclass(frozen=True)
class Key:
    name: str
    label: str
    service: str
    secret: bool = True
    help: str = ""


KEYS = [
    Key(
        "ANTHROPIC_API_KEY",
        "API key",
        "Claude (chat assistant and menu reading)",
        help="From platform.claude.com, API keys. Starts with sk-ant-.",
    ),
    Key(
        "STRIPE_SECRET_KEY",
        "Secret key",
        "Stripe (online payments)",
        help="Stripe, Developers, API keys. sk_test_ while testing, sk_live_ for real payments.",
    ),
    Key(
        "STRIPE_WEBHOOK_SECRET",
        "Webhook signing secret",
        "Stripe (online payments)",
        help="Starts with whsec_. Shown after you add the webhook endpoint listed below.",
    ),
    Key("TOAST_CLIENT_ID", "Client ID", "Toast (menu import)", secret=False),
    Key("TOAST_CLIENT_SECRET", "Client secret", "Toast (menu import)"),
    Key(
        "TOAST_RESTAURANT_GUID",
        "Restaurant GUID",
        "Toast (menu import)",
        secret=False,
        help="The restaurant's GUID from Toast Web, Integrations.",
    ),
    Key(
        "TOAST_MENU_NAME",
        "Menu to import",
        "Toast (menu import)",
        secret=False,
        help="Optional, e.g. Catering. Leave blank to import every menu.",
    ),
    Key(
        "SENDGRID_API_KEY",
        "API key",
        "SendGrid (email)",
        help="SendGrid, Settings, API keys, with Mail Send access. Starts with SG.",
    ),
    Key(
        "DEFAULT_FROM_EMAIL",
        "Send email from",
        "SendGrid (email)",
        secret=False,
        help="An address or domain you have verified in SendGrid.",
    ),
    Key("TWILIO_ACCOUNT_SID", "Account SID", "Twilio (text messages)", secret=False),
    Key("TWILIO_AUTH_TOKEN", "Auth token", "Twilio (text messages)"),
    Key(
        "TWILIO_FROM_NUMBER",
        "From number",
        "Twilio (text messages)",
        secret=False,
        help="Your Twilio number in +1 format, e.g. +16305550100.",
    ),
    Key(
        "PUBLIC_SITE_URL",
        "Site address",
        "Site",
        secret=False,
        help="Used for links in reminder texts and emails, e.g. https://pocusatriver.com",
    ),
]
BY_NAME = {key.name: key for key in KEYS}

# Values that settings.py fills from the environment with a default; a default is not a choice.
DEFAULTS = {
    "DEFAULT_FROM_EMAIL": "events@pocusatriver.com",
    "PUBLIC_SITE_URL": "https://pocusatriver.com",
}


def _fernet():
    from cryptography.fernet import Fernet, MultiFernet

    secrets = [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]
    return MultiFernet(
        [
            Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"integrations:{s}".encode()).digest()))
            for s in secrets
            if s
        ]
    )


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str | None:
    """The saved value, or None if it can't be read (e.g. the secret key changed)."""
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None


def from_environment(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    if name == "PUBLIC_SITE_URL":
        return ""  # settings.SITE_URL always has a value; only a real variable counts
    value = str(getattr(settings, name, "") or "").strip()
    return "" if value == DEFAULTS.get(name) else value


def saved() -> dict[str, str]:
    """Decrypted admin values by name. Unreadable values are left out."""
    from .models import IntegrationSettings

    row = IntegrationSettings.objects.filter(pk=1).only("values").first()
    if not row:
        return {}
    values = {}
    for name, token in (row.values or {}).items():
        value = decrypt(token) if isinstance(token, str) else None
        if value:
            values[name] = value
    return values


def unreadable() -> list[str]:
    from .models import IntegrationSettings

    row = IntegrationSettings.objects.filter(pk=1).only("values").first()
    return [n for n, t in ((row.values if row else None) or {}).items() if decrypt(t) is None]


def get(name: str) -> str:
    """The value to use: the environment variable if set, else the admin's, else ''."""
    return from_environment(name) or saved().get(name, "") or DEFAULTS.get(name, "")


def source(name: str) -> str:
    if from_environment(name):
        return "environment"
    if name in saved():
        return "admin"
    return ""


def site_url() -> str:
    return (get("PUBLIC_SITE_URL") or settings.SITE_URL).rstrip("/")


def store(changes: dict[str, str | None]) -> None:
    """Save values from the admin. None removes a value; an empty string leaves it alone."""
    from .models import IntegrationSettings

    row, _ = IntegrationSettings.objects.get_or_create(pk=1)
    values = dict(row.values or {})
    for name, value in changes.items():
        if name not in BY_NAME:
            continue
        if value is None:
            values.pop(name, None)
        elif value.strip():
            values[name] = encrypt(value.strip())
    row.values = values
    row.save()


def masked(value: str) -> str:
    return f"••••{value[-4:]}" if len(value) > 8 else "••••"


def services_status() -> list[dict]:
    """One row per service for the status table: is it on, and where each value comes from."""
    groups: dict[str, list[Key]] = {}
    for key in KEYS:
        groups.setdefault(key.service, []).append(key)
    required = {
        "Toast (menu import)": ["TOAST_CLIENT_ID", "TOAST_CLIENT_SECRET", "TOAST_RESTAURANT_GUID"],
        "SendGrid (email)": ["SENDGRID_API_KEY"],
        "Site": ["PUBLIC_SITE_URL"],
    }
    rows = []
    for service, keys in groups.items():
        needed = required.get(service, [k.name for k in keys])
        missing = [BY_NAME[n].label for n in needed if not get(n) or get(n) == DEFAULTS.get(n)]
        rows.append({"service": service, "ready": not missing, "missing": missing})
    return rows
