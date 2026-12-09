"""Admin, Integrations: keys entered in the admin, stored encrypted, used everywhere."""

from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.test import override_settings
from django.urls import reverse

from bookings import assistant, integration_checks, integrations, payments, toast
from bookings.models import IntegrationSettings

pytestmark = pytest.mark.django_db

PAGE = "/admin/bookings/integrationsettings/1/change/"
ALL = [key.name for key in integrations.KEYS]


@pytest.fixture(autouse=True)
def no_environment(monkeypatch, settings):
    """Start with nothing set in the environment, so only admin values count."""
    for name in ALL:
        monkeypatch.delenv(name, raising=False)
        if hasattr(settings, name):
            setattr(settings, name, integrations.DEFAULTS.get(name, ""))


def form_data(**values):
    data = {name.lower(): "" for name in ALL}
    data.update({k.lower(): v for k, v in values.items()})
    data["_save"] = "Save keys"
    return data


def test_values_are_encrypted_at_rest_and_read_back():
    integrations.store({"STRIPE_SECRET_KEY": "sk_test_secret123456"})
    raw = IntegrationSettings.objects.get().values["STRIPE_SECRET_KEY"]
    assert "sk_test" not in raw
    assert integrations.get("STRIPE_SECRET_KEY") == "sk_test_secret123456"
    assert integrations.source("STRIPE_SECRET_KEY") == "admin"
    assert payments.is_configured()


def test_environment_wins_over_the_admin(monkeypatch):
    integrations.store({"ANTHROPIC_API_KEY": "sk-ant-from-admin"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-railway")
    assert integrations.get("ANTHROPIC_API_KEY") == "sk-ant-from-railway"
    assert integrations.source("ANTHROPIC_API_KEY") == "environment"


def test_a_changed_secret_key_makes_saved_values_unreadable_not_broken(settings):
    integrations.store({"SENDGRID_API_KEY": "SG.before-the-change"})
    old = settings.SECRET_KEY
    settings.SECRET_KEY = "a-completely-different-secret-key-for-this-test"
    assert integrations.get("SENDGRID_API_KEY") == ""
    assert integrations.unreadable() == ["SENDGRID_API_KEY"]
    settings.SECRET_KEY_FALLBACKS = [old]
    assert integrations.get("SENDGRID_API_KEY") == "SG.before-the-change"


def test_only_superusers_see_the_page(client, admin_client):
    staff = get_user_model().objects.create_user("staff", "s@example.com", "x", is_staff=True)
    client.force_login(staff)
    assert client.get(PAGE).status_code in (302, 403)
    assert admin_client.get(reverse("admin:bookings_integrationsettings_changelist")).url == PAGE
    assert admin_client.get(PAGE).status_code == 200


def test_saving_keys_turns_services_on_without_showing_secrets_again(admin_client):
    response = admin_client.post(
        PAGE,
        form_data(
            ANTHROPIC_API_KEY="sk-ant-abcdefgh1234",
            STRIPE_SECRET_KEY="sk_test_abcdefgh5678",
            STRIPE_WEBHOOK_SECRET="whsec_abcdefgh9012",
            TOAST_CLIENT_ID="toast-id",
            TOAST_CLIENT_SECRET="toast-secret-value",
            TOAST_RESTAURANT_GUID="guid-1",
            PUBLIC_SITE_URL="https://pocusatriver.com",
        ),
    )
    assert response.status_code == 302
    assert assistant.is_configured() and payments.webhook_configured() and toast.is_configured()
    page = admin_client.get(PAGE).content.decode()
    assert "sk-ant-abcdefgh1234" not in page and "toast-secret-value" not in page
    assert "••••1234" in page  # only the last four characters
    assert 'value="toast-id"' in page  # IDs aren't secret, so they're shown
    assert "/payments/stripe/webhook/" in page
    assert b"data-assistant" in admin_client.get("/venue/").content


def test_a_blank_box_keeps_a_saved_secret_and_remove_clears_it(admin_client):
    integrations.store({"STRIPE_SECRET_KEY": "sk_test_keepme123456"})
    admin_client.post(PAGE, form_data())
    assert integrations.get("STRIPE_SECRET_KEY") == "sk_test_keepme123456"
    admin_client.post(PAGE, {**form_data(), "remove_stripe_secret_key": "on"})
    assert integrations.get("STRIPE_SECRET_KEY") == ""
    assert not payments.is_configured()


def test_values_set_in_the_environment_are_locked_in_the_form(admin_client, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_from_railway9")
    page = admin_client.get(PAGE).content.decode()
    assert "Set as a Railway or Vercel variable" in page
    admin_client.post(PAGE, form_data(STRIPE_SECRET_KEY="sk_test_ignored"))
    assert "STRIPE_SECRET_KEY" not in integrations.saved()


def test_obvious_mistakes_are_caught(admin_client):
    response = admin_client.post(
        PAGE, form_data(PUBLIC_SITE_URL="pocusatriver.com", TWILIO_FROM_NUMBER="6305550100")
    )
    assert response.status_code == 200
    page = response.content.decode()
    assert "Start with https://" in page and "+1 format" in page


def test_links_in_texts_and_emails_use_the_saved_site_address():
    integrations.store({"PUBLIC_SITE_URL": "https://example.org/"})
    assert integrations.site_url() == "https://example.org"


def test_email_goes_through_sendgrid_once_its_key_is_saved():
    integrations.store(
        {"SENDGRID_API_KEY": "SG.saved-in-admin", "DEFAULT_FROM_EMAIL": "hello@example.org"}
    )
    response = MagicMock()
    response.__enter__.return_value.status = 202
    config = {"default": {"BACKEND": "bookings.email_backend.SiteBackend"}}
    with (
        override_settings(MAILERS=config),
        patch("bookings.email_backend.urlopen", return_value=response) as api,
    ):
        from django.conf import settings

        assert send_mail("Hi", "Body", settings.DEFAULT_FROM_EMAIL, ["guest@example.com"]) == 1
    sent = api.call_args.args[0]
    assert sent.headers["Authorization"] == "Bearer SG.saved-in-admin"
    assert b"hello@example.org" in sent.data


class TestChecks:
    def test_nothing_set_means_every_check_is_skipped(self):
        results = integration_checks.run_all()
        assert [r.ok for r in results] == [None] * len(results)

    def test_claude_key_is_checked_with_a_read_only_request(self, monkeypatch):
        import anthropic

        integrations.store({"ANTHROPIC_API_KEY": "sk-ant-checkme"})
        seen = {}

        class FakeClient:
            def __init__(self, **kwargs):
                seen.update(kwargs)
                self.models = MagicMock()

        monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
        result = integration_checks.check_claude()
        assert result.ok and seen["api_key"] == "sk-ant-checkme"

    def test_stripe_reports_a_missing_webhook_secret(self, monkeypatch):
        import stripe

        integrations.store({"STRIPE_SECRET_KEY": "sk_test_checkme1234"})
        monkeypatch.setattr(stripe, "StripeClient", MagicMock())
        result = integration_checks.check_stripe()
        assert result.ok is False and "webhook signing secret" in result.message
        integrations.store({"STRIPE_WEBHOOK_SECRET": "whsec_ok"})
        result = integration_checks.check_stripe()
        assert result.ok and "test mode" in result.message

    def test_sendgrid_needs_mail_send_access(self, monkeypatch):
        integrations.store({"SENDGRID_API_KEY": "SG.checkme"})
        monkeypatch.setattr(integration_checks, "_get", lambda *a: {"scopes": ["user.profile"]})
        assert "Mail Send" in integration_checks.check_sendgrid().message
        monkeypatch.setattr(integration_checks, "_get", lambda *a: {"scopes": ["mail.send"]})
        assert integration_checks.check_sendgrid().ok

    def test_check_button_shows_results_on_the_page(self, admin_client):
        response = admin_client.post(reverse("admin:bookings_integrationsettings_check"))
        assert response.url == PAGE
        page = admin_client.get(PAGE).content.decode()
        assert "Connection check" in page and "Skipped" in page
        assert (
            admin_client.get(reverse("admin:bookings_integrationsettings_check")).status_code == 403
        )
