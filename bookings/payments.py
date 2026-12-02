"""
Online payments through Stripe Checkout.

The customer pays on Stripe's own hosted page, so card details never reach this site. A
payment counts as paid only when Stripe says so: either through a webhook whose signature is
checked with STRIPE_WEBHOOK_SECRET, or by asking Stripe about the session when the customer
comes back. Both paths go through mark_paid(), which checks the amount and can run twice
safely.

Nothing here runs until STRIPE_SECRET_KEY is set. Without it, payment requests still exist
and the customer is told the team will invoice them.
"""

import logging

import stripe
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from . import integrations, services
from .models import PaymentRequest

logger = logging.getLogger(__name__)

PAID_EVENTS = {"checkout.session.completed", "checkout.session.async_payment_succeeded"}


class PaymentError(Exception):
    """Something the customer should see in plain words, e.g. the processor is unreachable."""


def is_configured() -> bool:
    return bool(integrations.get("STRIPE_SECRET_KEY"))


def webhook_configured() -> bool:
    return bool(integrations.get("STRIPE_WEBHOOK_SECRET"))


def _client() -> stripe.StripeClient:
    return stripe.StripeClient(integrations.get("STRIPE_SECRET_KEY"))


def _absolute(request, path: str) -> str:
    return request.build_absolute_uri(path) if request else f"{integrations.site_url()}{path}"


def payment_url(payment: PaymentRequest, request=None) -> str:
    return _absolute(request, reverse("pay", args=[payment.pk]))


def start_checkout(payment: PaymentRequest, request) -> str:
    """Create a hosted checkout page for this payment and return its address."""
    if not is_configured():
        raise PaymentError("Online payment is not switched on yet.")
    if not payment.is_open:
        raise PaymentError("This payment is no longer open.")
    _, email = payment.customer
    page = reverse("pay", args=[payment.pk])
    params = {
        "mode": "payment",
        "line_items": [
            {
                "quantity": 1,
                "price_data": {
                    "currency": "usd",
                    "unit_amount": payment.amount_cents,
                    "product_data": {
                        "name": f"{services._venue().name}: {payment.description}"[:250],
                        "description": payment.event_label[:250] or payment.description,
                    },
                },
            }
        ],
        "client_reference_id": str(payment.pk),
        "metadata": {"payment_request": str(payment.pk)},
        "payment_intent_data": {"metadata": {"payment_request": str(payment.pk)}},
        "success_url": _absolute(request, page) + "?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": _absolute(request, page) + "?cancelled=1",
    }
    if email:
        params["customer_email"] = email
    try:
        session = _client().v1.checkout.sessions.create(params)
    except stripe.StripeError as error:
        logger.warning("Could not start checkout for %s: %s", payment.pk, error)
        raise PaymentError(
            "We could not open the payment page just now. Please try again in a minute."
        ) from error
    PaymentRequest.objects.filter(pk=payment.pk).update(checkout_session_id=session.id)
    return session.url


def mark_paid(session, request=None) -> PaymentRequest | None:
    """
    Record a checkout session as paid if it really is, for the amount asked. Returns the
    payment when it was marked paid by this call, otherwise None.
    """
    session = _plain(session)
    metadata = session.get("metadata") or {}
    payment_id = metadata.get("payment_request") or session.get("client_reference_id")
    if not payment_id or session.get("payment_status") != "paid":
        return None
    with transaction.atomic():
        payment = (
            PaymentRequest.objects.select_for_update().filter(pk=payment_id).first()
            if _is_uuid(payment_id)
            else None
        )
        if payment is None or payment.status == PaymentRequest.Status.PAID:
            return None
        if session.get("amount_total") != payment.amount_cents or (
            (session.get("currency") or "").lower() != "usd"
        ):
            logger.error(
                "Checkout %s paid %s %s, but payment %s asks for %s USD cents; not marked paid.",
                session.get("id"),
                session.get("amount_total"),
                session.get("currency"),
                payment.pk,
                payment.amount_cents,
            )
            return None
        payment.status = PaymentRequest.Status.PAID
        payment.paid_at = timezone.now()
        payment.paid_online = True
        payment.checkout_session_id = session.get("id") or payment.checkout_session_id
        payment.payment_reference = str(session.get("payment_intent") or "")[:255]
        payment.save(
            update_fields=[
                "status",
                "paid_at",
                "paid_online",
                "checkout_session_id",
                "payment_reference",
            ]
        )
    services.payment_received(payment, request)
    return payment


def confirm_return(payment: PaymentRequest, session_id: str, request=None) -> None:
    """When the customer comes back from checkout, ask Stripe directly whether they paid."""
    if not is_configured() or not session_id or payment.status == PaymentRequest.Status.PAID:
        return
    try:
        session = _client().v1.checkout.sessions.retrieve(session_id)
    except stripe.StripeError as error:
        logger.warning("Could not check checkout %s: %s", session_id, error)
        return
    if (_plain(session).get("metadata") or {}).get("payment_request") == str(payment.pk):
        mark_paid(session, request)


def handle_webhook(payload: bytes, signature: str | None, request=None) -> bool:
    """
    Check the webhook really came from Stripe, then act on it. Returns False when the
    signature or body is not valid, which the view answers with 400.
    """
    if not webhook_configured():
        return False
    try:
        client = stripe.StripeClient(integrations.get("STRIPE_SECRET_KEY") or "unused")
        event = client.construct_event(
            payload, signature, integrations.get("STRIPE_WEBHOOK_SECRET")
        )
    except (ValueError, stripe.SignatureVerificationError):
        return False
    if event.type in PAID_EVENTS:
        mark_paid(event.data.object, request)
    return True


def _plain(obj) -> dict:
    """Stripe's objects are not dicts in recent versions; read them as plain dicts."""
    return obj.to_dict() if hasattr(obj, "to_dict") else dict(obj)


def _is_uuid(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True
