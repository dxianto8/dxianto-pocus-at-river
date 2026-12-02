"""
"Check connections" in the admin: one small, read-only request per service to confirm the
saved keys work. Nothing is charged, sent or changed.
"""

import base64
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import integrations

logger = logging.getLogger(__name__)
TIMEOUT = 10


@dataclass
class Result:
    service: str
    ok: bool | None  # None: not set up, so not checked
    message: str


def _get(url: str, headers: dict) -> dict:
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read() or b"{}")


def check_claude() -> Result:
    service = "Claude"
    key = integrations.get("ANTHROPIC_API_KEY")
    if not key:
        return Result(service, None, "No API key yet. The chat button and menu reading stay off.")
    import anthropic

    from .assistant import MODEL

    try:
        anthropic.Anthropic(api_key=key, timeout=TIMEOUT, max_retries=0).models.retrieve(MODEL)
    except anthropic.AuthenticationError:
        return Result(service, False, "The API key was not accepted. Check it was copied whole.")
    except anthropic.PermissionDeniedError:
        return Result(service, False, "The key works but can't use the chat model.")
    except anthropic.APIConnectionError:
        return Result(service, False, "Could not reach Claude. Try again in a minute.")
    except anthropic.APIStatusError as error:
        return Result(service, False, f"Claude answered with an error ({error.status_code}).")
    return Result(service, True, "Connected. The chat button and menu reading are on.")


def check_stripe() -> Result:
    service = "Stripe"
    key = integrations.get("STRIPE_SECRET_KEY")
    if not key:
        return Result(service, None, "No secret key yet. Payments are by invoice.")
    import stripe

    mode = "test mode" if key.startswith(("sk_test_", "rk_test_")) else "live mode"
    try:
        stripe.StripeClient(key, max_network_retries=0).v1.balance.retrieve()
    except stripe.AuthenticationError:
        return Result(service, False, "The secret key was not accepted.")
    except stripe.PermissionError:
        return Result(service, False, "The key is restricted and can't read the account.")
    except stripe.StripeError as error:
        return Result(service, False, f"Stripe answered with an error: {error.user_message}")
    webhook = integrations.get("STRIPE_WEBHOOK_SECRET")
    if not webhook:
        return Result(
            service,
            False,
            f"Key works ({mode}), but the webhook signing secret is missing, so payments "
            "can't be marked paid automatically.",
        )
    if not webhook.startswith("whsec_"):
        return Result(service, False, "The webhook signing secret should start with whsec_.")
    return Result(service, True, f"Connected ({mode}). Online payment links are on.")


def check_toast() -> Result:
    service = "Toast"
    from . import toast

    if not toast.is_configured():
        return Result(service, None, "Not connected. Menus can still be uploaded as files.")
    try:
        items = toast.menu_items(toast.fetch_menus(), integrations.get("TOAST_MENU_NAME"))
    except toast.ToastError as error:
        return Result(service, False, str(error))
    return Result(service, True, f"Connected. {len(items)} menu items are ready to import.")


def check_sendgrid() -> Result:
    service = "SendGrid"
    key = integrations.get("SENDGRID_API_KEY")
    if not key:
        return Result(service, None, "No API key yet. Email isn't sent through SendGrid.")
    try:
        scopes = _get("https://api.sendgrid.com/v3/scopes", {"Authorization": f"Bearer {key}"}).get(
            "scopes", []
        )
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return Result(service, False, "The API key was not accepted.")
        return Result(service, False, f"SendGrid answered with an error ({error.code}).")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return Result(service, False, "Could not reach SendGrid. Try again in a minute.")
    if "mail.send" not in scopes:
        return Result(service, False, "The key works but doesn't have Mail Send access.")
    sender = integrations.get("DEFAULT_FROM_EMAIL")
    return Result(
        service, True, f"Connected. Email is sent from {sender} (it must be verified in SendGrid)."
    )


def check_twilio() -> Result:
    service = "Twilio"
    sid = integrations.get("TWILIO_ACCOUNT_SID")
    token = integrations.get("TWILIO_AUTH_TOKEN")
    if not (sid and token):
        return Result(service, None, "Not set up. Text messages stay off.")
    auth = base64.b64encode(f"{sid}:{token}".encode()).decode()
    try:
        _get(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json",
            {"Authorization": f"Basic {auth}"},
        )
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 404):
            return Result(service, False, "The account SID and auth token were not accepted.")
        return Result(service, False, f"Twilio answered with an error ({error.code}).")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return Result(service, False, "Could not reach Twilio. Try again in a minute.")
    if not integrations.get("TWILIO_FROM_NUMBER"):
        return Result(service, False, "Account works, but the from number is missing.")
    return Result(service, True, "Connected. Text messages can be sent.")


CHECKS = [check_claude, check_stripe, check_toast, check_sendgrid, check_twilio]


def run_all() -> list[Result]:
    results = []
    for check in CHECKS:
        try:
            results.append(check())
        except Exception:  # noqa: BLE001 - one broken check shouldn't hide the others
            logger.exception("Integration check failed")
            results.append(Result(check.__name__[6:].title(), False, "The check itself failed."))
    return results
