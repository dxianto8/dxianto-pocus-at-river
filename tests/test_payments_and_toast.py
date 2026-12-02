"""
Online payments (Stripe Checkout) and the Toast menu import.

Nothing here talks to Stripe or Toast. Webhooks are signed locally with the test secret, so
the real signature check runs; the Stripe and Toast clients are replaced where a call would
leave the machine.
"""

import hashlib
import hmac
import json
import time
import urllib.error
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from bookings import payments, toast
from bookings.models import (
    Booking,
    CateringItem,
    CateringOrder,
    MenuUpload,
    PaymentRequest,
    VenueSettings,
)

pytestmark = pytest.mark.django_db
PASSWORD = "River-Password-2026!"
WEBHOOK_SECRET = "whsec_test_secret"


@pytest.fixture
def online(settings):
    settings.STRIPE_SECRET_KEY = "sk_test_example"
    settings.STRIPE_WEBHOOK_SECRET = WEBHOOK_SECRET
    return settings


@pytest.fixture
def customer():
    return get_user_model().objects.create_user(
        "payer", "payer@example.com", PASSWORD, first_name="Pat"
    )


def make_booking(owner=None, **extra):
    values = {
        "event_date": timezone.localdate() + timedelta(days=60),
        "name": "Pat Payer",
        "email": owner.email if owner else "guest@example.com",
        "phone": "630 555 0100",
        "event_type": "wedding",
        "guest_count": 80,
        "owner": owner,
        **extra,
    }
    return Booking.objects.create(**values)


def make_payment(booking, amount="250.00", **extra):
    return PaymentRequest.objects.create(
        booking=booking, description="Deposit", amount=Decimal(amount), **extra
    )


def signed(event: dict, secret: str = WEBHOOK_SECRET) -> tuple[bytes, str]:
    payload = json.dumps(event).encode()
    stamp = int(time.time())
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, f"t={stamp},v1={digest}"


def checkout_event(payment, *, amount=None, status="paid", kind="checkout.session.completed"):
    return {
        "id": "evt_test_1",
        "object": "event",
        "type": kind,
        "created": int(time.time()),
        "data": {
            "object": {
                "id": "cs_test_1",
                "object": "checkout.session",
                "payment_status": status,
                "amount_total": payment.amount_cents if amount is None else amount,
                "currency": "usd",
                "client_reference_id": str(payment.pk),
                "metadata": {"payment_request": str(payment.pk)},
                "payment_intent": "pi_test_1",
            }
        },
    }


def post_webhook(client, event, secret=WEBHOOK_SECRET):
    payload, header = signed(event, secret)
    return client.post(
        reverse("stripe_webhook"),
        data=payload,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=header,
    )


class FakeSessions:
    def __init__(self, session=None):
        self.created = []
        self.session = session

    def create(self, params):
        self.created.append(params)
        return SimpleNamespace(
            id="cs_test_new", url="https://checkout.stripe.com/c/pay/cs_test_new"
        )

    def retrieve(self, session_id):
        return self.session


def fake_client(monkeypatch, session=None) -> FakeSessions:
    sessions = FakeSessions(session)
    client = SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(sessions=sessions)))
    monkeypatch.setattr(payments, "_client", lambda: client)
    return sessions


# Stripe webhook --------------------------------------------------------------------------------


class TestWebhook:
    def test_a_signed_paid_checkout_marks_the_payment_paid_once(
        self, client, online, customer, mailoutbox
    ):
        payment = make_payment(make_booking(customer))
        response = post_webhook(client, checkout_event(payment))
        assert response.status_code == 200
        payment.refresh_from_db()
        assert payment.status == "paid" and payment.paid_online and payment.paid_at
        assert payment.payment_reference == "pi_test_1"
        receipts = [m for m in mailoutbox if m.to == ["payer@example.com"]]
        assert len(receipts) == 1 and "Receipt" in receipts[0].subject
        assert any(m.to == ["events@pocusatriver.com"] for m in mailoutbox)
        assert "Payment received" in payment.booking.activity.first().text
        # Stripe retries deliveries; a second one changes nothing and sends nothing.
        sent = len(mailoutbox)
        assert post_webhook(client, checkout_event(payment)).status_code == 200
        assert len(mailoutbox) == sent

    def test_a_forged_signature_is_refused(self, client, online, customer):
        payment = make_payment(make_booking(customer))
        response = post_webhook(client, checkout_event(payment), secret="whsec_wrong")
        assert response.status_code == 400
        payment.refresh_from_db()
        assert payment.status == "open"

    def test_without_a_webhook_secret_nothing_is_accepted(self, client, settings, customer):
        settings.STRIPE_SECRET_KEY = "sk_test_example"
        settings.STRIPE_WEBHOOK_SECRET = ""
        payment = make_payment(make_booking(customer))
        assert post_webhook(client, checkout_event(payment)).status_code == 400

    def test_a_different_amount_is_not_marked_paid(self, client, online, customer):
        payment = make_payment(make_booking(customer), amount="250.00")
        assert post_webhook(client, checkout_event(payment, amount=100)).status_code == 200
        payment.refresh_from_db()
        assert payment.status == "open"

    def test_an_unpaid_checkout_waits_for_the_async_success(self, client, online, customer):
        payment = make_payment(make_booking(customer))
        post_webhook(client, checkout_event(payment, status="unpaid"))
        payment.refresh_from_db()
        assert payment.status == "open"
        post_webhook(
            client, checkout_event(payment, kind="checkout.session.async_payment_succeeded")
        )
        payment.refresh_from_db()
        assert payment.status == "paid"

    def test_only_post_is_accepted(self, client, online):
        assert client.get(reverse("stripe_webhook")).status_code == 405


# Payment page ----------------------------------------------------------------------------------


class TestPaymentPage:
    def test_paying_opens_the_hosted_checkout_for_the_exact_amount(
        self, client, online, customer, monkeypatch
    ):
        sessions = fake_client(monkeypatch)
        payment = make_payment(make_booking(customer), amount="1234.56")
        response = client.post(reverse("pay", args=[payment.pk]))
        assert response.status_code == 302
        assert response.url.startswith("https://checkout.stripe.com/")
        params = sessions.created[0]
        assert params["mode"] == "payment"
        assert params["line_items"][0]["price_data"]["unit_amount"] == 123456
        assert params["line_items"][0]["price_data"]["currency"] == "usd"
        assert params["metadata"] == {"payment_request": str(payment.pk)}
        assert params["customer_email"] == "payer@example.com"
        assert "{CHECKOUT_SESSION_ID}" in params["success_url"]
        payment.refresh_from_db()
        assert payment.checkout_session_id == "cs_test_new"

    def test_coming_back_from_checkout_confirms_with_stripe(
        self, client, online, customer, monkeypatch
    ):
        payment = make_payment(make_booking(customer))
        session = checkout_event(payment)["data"]["object"]
        fake_client(monkeypatch, session=session)
        page = client.get(reverse("pay", args=[payment.pk]), {"session_id": "cs_test_1"})
        assert page.status_code == 200
        payment.refresh_from_db()
        assert payment.status == "paid"
        assert "Payment received" in page.content.decode()

    def test_a_session_for_another_payment_is_ignored(self, client, online, customer, monkeypatch):
        payment = make_payment(make_booking(customer))
        other = make_payment(
            make_booking(customer, event_date=timezone.localdate() + timedelta(days=90))
        )
        fake_client(monkeypatch, session=checkout_event(other)["data"]["object"])
        client.get(reverse("pay", args=[payment.pk]), {"session_id": "cs_test_1"})
        payment.refresh_from_db()
        assert payment.status == "open"

    def test_without_keys_the_page_says_invoice_and_offers_no_button(
        self, client, settings, customer
    ):
        settings.STRIPE_SECRET_KEY = ""
        payment = make_payment(make_booking(customer))
        html = client.get(reverse("pay", args=[payment.pk])).content.decode()
        assert "invoice" in html and "securely</button>" not in html
        response = client.post(reverse("pay", args=[payment.pk]))
        assert response.status_code == 200
        assert "not switched on yet" in response.content.decode()

    def test_paid_and_cancelled_requests_cannot_be_paid_again(
        self, client, online, customer, monkeypatch
    ):
        sessions = fake_client(monkeypatch)
        paid = make_payment(make_booking(customer), status="paid", paid_at=timezone.now())
        client.post(reverse("pay", args=[paid.pk]))
        assert sessions.created == []
        assert "Payment received" in client.get(reverse("pay", args=[paid.pk])).content.decode()

    def test_the_page_shows_no_contact_details_to_whoever_has_the_link(self, online, customer):
        payment = make_payment(make_booking(customer))
        html = Client().get(reverse("pay", args=[payment.pk])).content.decode()
        assert "payer@example.com" not in html and "630 555 0100" not in html
        assert "$250.00" in html

    def test_an_unknown_link_is_not_found(self, client):
        assert client.get("/pay/00000000-0000-0000-0000-000000000000/").status_code == 404

    def test_the_amount_must_be_one_the_processor_accepts(self, customer):
        payment = PaymentRequest(
            booking=make_booking(customer), description="Tip", amount=Decimal("0.10")
        )
        with pytest.raises(ValidationError):
            payment.full_clean()
        with pytest.raises(ValidationError):
            PaymentRequest(description="Orphan", amount=Decimal("10")).full_clean()


# Asking for a payment, and seeing it -----------------------------------------------------------


def admin_post_payment_row(admin_client, booking, **row):
    """Add one payment row through the event's admin page, as staff would."""
    change = reverse("admin:bookings_booking_change", args=[booking.pk])
    page = admin_client.get(change)
    data = {}
    for formset in page.context["inline_admin_formsets"]:
        management = formset.formset.management_form
        for name in management.fields:
            data[f"{management.prefix}-{name}"] = management[name].value()
    form = page.context["adminform"].form
    data.update({name: form[name].value() or "" for name in form.fields})
    prefix = next(
        f.formset.prefix
        for f in page.context["inline_admin_formsets"]
        if f.formset.model is PaymentRequest
    )
    data[f"{prefix}-TOTAL_FORMS"] = "1"
    data.update({f"{prefix}-0-{key}": value for key, value in row.items()})
    data[f"{prefix}-0-booking"] = booking.pk
    return admin_client.post(change, data)


class TestRequestingAPayment:
    def test_staff_add_a_deposit_and_the_customer_gets_a_pay_link(
        self, admin_client, online, customer, mailoutbox
    ):
        booking = make_booking(customer)
        response = admin_post_payment_row(
            admin_client, booking, description="Deposit", amount="500.00", status="open"
        )
        assert response.status_code == 302, response.context and response.context.get("errors")
        payment = booking.payment_requests.get()
        email = [m for m in mailoutbox if m.to == ["payer@example.com"]][-1]
        assert "Payment due: Deposit" in email.subject
        assert f"/pay/{payment.pk}/" in email.body and "$500.00" in email.body

    def test_without_keys_the_email_says_an_invoice_follows(
        self, admin_client, settings, customer, mailoutbox
    ):
        settings.STRIPE_SECRET_KEY = ""
        booking = make_booking(customer)
        admin_post_payment_row(
            admin_client, booking, description="Deposit", amount="500.00", status="open"
        )
        email = [m for m in mailoutbox if m.to == ["payer@example.com"]][-1]
        assert "invoice" in email.body and "/pay/" not in email.body

    def test_guests_are_written_to_at_the_email_on_their_request(self, online, mailoutbox):
        from bookings import services

        payment = make_payment(make_booking(None))
        services.payment_requested(payment)
        assert mailoutbox[-1].to == ["guest@example.com"]

    def test_marking_paid_by_hand_records_the_date(self, admin_client, online, customer):
        booking = make_booking(customer)
        admin_post_payment_row(
            admin_client, booking, description="Balance", amount="900.00", status="paid"
        )
        payment = booking.payment_requests.get()
        assert payment.paid_at is not None and not payment.paid_online

    def test_customers_see_their_own_payments_only(self, client, online, customer):
        mine = make_payment(make_booking(customer), amount="300.00")
        other_user = get_user_model().objects.create_user("other", "other@example.com", PASSWORD)
        make_payment(
            make_booking(other_user, event_date=timezone.localdate() + timedelta(days=61)),
            amount="777.00",
        )
        client.force_login(customer)
        html = client.get(reverse("accounts:payments")).content.decode()
        assert "$300.00" in html and "$777.00" not in html
        assert reverse("pay", args=[mine.pk]) in html
        assert "invoice" in html and "Stripe" not in html and "Toast" not in html
        event = client.get(
            reverse("accounts:booking_detail", args=[mine.booking.pk])
        ).content.decode()
        assert "$300.00" in event and reverse("pay", args=[mine.pk]) in event

    def test_catering_orders_can_carry_a_payment_too(self, online, customer):
        order = CateringOrder.objects.create(
            owner=customer,
            name="Pat",
            email="payer@example.com",
            phone="1",
            event_date=timezone.localdate() + timedelta(days=30),
        )
        payment = PaymentRequest.objects.create(
            catering_order=order, description="Catering", amount=Decimal("80")
        )
        assert payment.customer == ("Pat", "payer@example.com")
        assert "Catering for" in payment.event_label


# Toast ------------------------------------------------------------------------------------------

TOAST_MENUS = {
    "restaurantGuid": "guid",
    "menus": [
        {
            "name": "Catering",
            "menuGroups": [
                {
                    "name": "Platters",
                    "menuItems": [
                        {
                            "name": "Grazing board",
                            "description": "Cheese",
                            "price": 12.5,
                            "pricingStrategy": "BASE_PRICE",
                            "sortOrder": 2,
                        },
                        {
                            "name": "Sliders",
                            "description": "",
                            "price": 4,
                            "pricingStrategy": "MENU_SPECIFIC_PRICE",
                            "sortOrder": 1,
                        },
                        {"name": "Seasonal soup", "price": None, "pricingStrategy": "SIZE_PRICE"},
                    ],
                    "menuGroups": [
                        {
                            "name": "Desserts",
                            "menuItems": [
                                {"name": "Cake", "price": 60, "pricingStrategy": "BASE_PRICE"}
                            ],
                        }
                    ],
                }
            ],
        },
        {
            "name": "Bar",
            "menuGroups": [{"name": "Drinks", "menuItems": [{"name": "Soda", "price": 3}]}],
        },
    ],
}


@pytest.fixture
def toast_on(settings):
    settings.TOAST_CLIENT_ID = "client"
    settings.TOAST_CLIENT_SECRET = "secret"
    settings.TOAST_RESTAURANT_GUID = "4721e7a9-b4ae-4fef-9230-b3dae186e0a4"
    settings.TOAST_MENU_NAME = ""
    return settings


class TestToast:
    def test_menus_flatten_into_catering_rows_in_order(self):
        rows = toast.menu_items(TOAST_MENUS)
        assert [(r["category"], r["title"], r["price"]) for r in rows] == [
            ("Platters", "Sliders", Decimal("4.00")),
            ("Platters", "Grazing board", Decimal("12.50")),
            ("Platters", "Seasonal soup", None),  # priced by size: left to quote
            ("Desserts", "Cake", Decimal("60.00")),
            ("Drinks", "Soda", Decimal("3.00")),
        ]
        assert [r["title"] for r in toast.menu_items(TOAST_MENUS, "catering")][-1] == "Cake"

    def test_import_creates_unpublished_drafts_for_review(self, toast_on, monkeypatch):
        monkeypatch.setattr(toast, "fetch_menus", lambda: TOAST_MENUS)
        upload = toast.import_menu()
        assert upload.source == MenuUpload.Source.TOAST and upload.status == MenuUpload.Status.READ
        assert upload.items.count() == 5 and not upload.items.filter(is_published=True).exists()
        assert "1 item is priced by size" in upload.notes
        # Importing again refreshes the drafts instead of adding duplicates.
        toast.import_menu(upload=upload)
        assert upload.items.count() == 5

    def test_not_connected_says_which_settings_are_missing(self, settings):
        settings.TOAST_CLIENT_ID = ""
        with pytest.raises(toast.ToastError, match="client ID, client secret"):
            toast.import_menu()

    def test_rejected_credentials_explain_themselves(self, toast_on, monkeypatch):
        def refuse(*args, **kwargs):
            raise urllib.error.HTTPError("https://x", 401, "Unauthorized", {}, None)

        monkeypatch.setattr(toast.urllib.request, "urlopen", refuse)
        with pytest.raises(toast.ToastError, match="client id and secret"):
            toast.import_menu()

    def test_sign_in_and_menu_requests_follow_toasts_api(self, toast_on, monkeypatch):
        seen = []

        def fake(url, *, data=None, headers=None):
            seen.append((url, data, headers))
            return {"token": {"accessToken": "abc"}} if "authentication" in url else TOAST_MENUS

        monkeypatch.setattr(toast, "_request", fake)
        assert toast.fetch_menus() == TOAST_MENUS
        (login, body, _), (menus, _, headers) = seen
        assert login.endswith("/authentication/v1/authentication/login")
        assert body["userAccessType"] == "TOAST_MACHINE_CLIENT"
        assert menus.endswith("/menus/v2/menus")
        assert headers["Authorization"] == "Bearer abc"
        assert headers["Toast-Restaurant-External-ID"] == toast_on.TOAST_RESTAURANT_GUID

    def test_admin_button_imports_and_opens_the_review(self, admin_client, toast_on, monkeypatch):
        monkeypatch.setattr(toast, "fetch_menus", lambda: TOAST_MENUS)
        listing = admin_client.get(reverse("admin:bookings_menuupload_changelist")).content.decode()
        assert "Import from Toast" in listing
        response = admin_client.post(reverse("admin:bookings_menuupload_import_toast"))
        upload = MenuUpload.objects.get()
        assert response.url == reverse("admin:bookings_menuupload_change", args=[upload.pk])
        assert CateringItem.objects.filter(is_published=False).count() == 5

    def test_admin_shows_toast_is_not_connected(self, admin_client, settings):
        settings.TOAST_CLIENT_ID = ""
        listing = admin_client.get(reverse("admin:bookings_menuupload_changelist")).content.decode()
        assert "Connect Toast" in listing

    def test_catering_page_links_to_online_ordering_when_set(self, client):
        assert "Order online from the kitchen" not in client.get("/catering/").content.decode()
        VenueSettings.objects.filter(pk=1).update(
            online_ordering_url="https://www.toasttab.com/example/v3"
        )
        html = client.get("/catering/").content.decode()
        assert 'href="https://www.toasttab.com/example/v3"' in html
