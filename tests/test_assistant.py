"""The site assistant. Claude is replaced by a stand-in; nothing leaves the machine."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from bookings import assistant
from bookings.models import Booking

pytestmark = pytest.mark.django_db


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")


def reply(payload: dict, stop="end_turn"):
    return SimpleNamespace(
        stop_reason=stop, content=[SimpleNamespace(type="text", text=json.dumps(payload))]
    )


@pytest.fixture
def calls(monkeypatch, key):
    """Record what would be sent to Claude, and answer with a fixed reply."""
    seen = []

    def fake(system, messages, schema):
        seen.append({"system": system, "messages": messages, "schema": schema})
        return reply(
            {
                "reply": "Pick a date on the calendar.",
                "links": [
                    {"path": "/book/", "label": "Request a date"},
                    {"path": "https://evil.example/", "label": "Elsewhere"},
                    {"path": "/book/", "label": "Duplicate"},
                ],
            }
        )

    monkeypatch.setattr(assistant, "_request", fake)
    return seen


def ask(client, messages, page="/"):
    return client.post(
        reverse("assistant"),
        data=json.dumps({"messages": messages, "page": page}),
        content_type="application/json",
    )


def test_answers_with_links_to_this_site_only(client, calls):
    response = ask(client, [{"role": "user", "content": "Is June 5 free?"}], page="/catering/")
    assert response.status_code == 200
    data = response.json()
    assert data["reply"] == "Pick a date on the calendar."
    assert data["links"] == [{"path": "/book/", "label": "Request a date"}]
    sent = calls[0]
    assert sent["messages"][-1]["content"].startswith("Is June 5 free?")
    assert "/catering/" in sent["messages"][-1]["content"]
    # The model can only choose paths from the site's page list.
    paths = sent["schema"]["properties"]["links"]["items"]["properties"]["path"]["enum"]
    assert "/book/" in paths and "/account/" not in paths


def test_signed_in_visitors_also_get_account_pages(client, calls):
    user = get_user_model().objects.create_user("chat", "chat@example.com", "River-Pass-2026!")
    client.force_login(user)
    ask(client, [{"role": "user", "content": "Where are my events?"}])
    paths = calls[0]["schema"]["properties"]["links"]["items"]["properties"]["path"]["enum"]
    assert "/account/" in paths and "/account/payments/" in paths
    assert "signed in" in calls[0]["system"]


def test_prompt_holds_public_venue_facts_but_no_personal_data(client, calls):
    Booking.objects.create(
        event_date=timezone.localdate() + timedelta(days=30),
        name="Private Person",
        email="private@example.com",
        phone="630 555 0199",
        event_type="wedding",
        guest_count=40,
    )
    ask(client, [{"role": "user", "content": "Hi"}])
    system = calls[0]["system"]
    assert "100 S. River Street" in system and "Up to 200 guests" in system
    assert "Private Person" not in system and "private@example.com" not in system


def test_history_is_trimmed_and_must_end_with_a_question(client, calls):
    long = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(31)]
    ask(client, long)
    sent = calls[-1]["messages"]
    assert len(sent) <= assistant.MAX_TURNS and sent[0]["role"] == "user"
    assert ask(client, [{"role": "assistant", "content": "Hello"}]).status_code == 400
    assert ask(client, "not a list").status_code == 400
    over = ask(client, [{"role": "user", "content": "x" * 5000}])
    assert over.status_code == 200
    assert len(calls[-1]["messages"][-1]["content"].split("\n\n")[0]) == assistant.MAX_CHARS


def test_each_visitor_is_limited(client, calls):
    for _ in range(assistant.LIMIT_PER_WINDOW):
        assert ask(client, [{"role": "user", "content": "Hi"}]).status_code == 200
    blocked = ask(client, [{"role": "user", "content": "Hi"}])
    assert blocked.status_code == 400 and "try again in a few minutes" in blocked.json()["error"]
    # Another visitor is unaffected.
    assert ask(Client(), [{"role": "user", "content": "Hi"}]).status_code == 200


def test_a_declined_answer_is_polite(client, monkeypatch, key):
    monkeypatch.setattr(
        assistant, "_request", lambda *a: reply({"reply": "", "links": []}, stop="refusal")
    )
    data = ask(client, [{"role": "user", "content": "Hi"}]).json()
    assert "venue team" in data["reply"] and data["links"] == []


def test_api_trouble_is_explained_not_raised(client, monkeypatch, key):
    import anthropic
    import httpx2

    def fail(*args):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        raise anthropic.APIConnectionError(request=request)

    monkeypatch.setattr(assistant, "_request", fail)
    response = ask(client, [{"role": "user", "content": "Hi"}])
    assert response.status_code == 400 and "try again" in response.json()["error"]


def test_without_a_key_there_is_no_button_and_no_answer(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert b"data-assistant" not in client.get("/").content
    assert ask(client, [{"role": "user", "content": "Hi"}]).status_code == 400


def test_with_a_key_the_button_is_on_public_and_account_pages(client, key):
    assert b"data-assistant" in client.get("/").content
    user = get_user_model().objects.create_user("chat2", "c2@example.com", "River-Pass-2026!")
    client.force_login(user)
    assert b"data-assistant" in client.get("/account/").content


def test_requests_from_other_sites_are_refused(key, calls):
    response = Client(enforce_csrf_checks=True).post(
        reverse("assistant"),
        data=json.dumps({"messages": [{"role": "user", "content": "Hi"}]}),
        content_type="application/json",
    )
    assert response.status_code == 403
    assert calls == []


def test_the_request_uses_haiku_with_structured_output_and_no_fallbacks(monkeypatch, key):
    """Haiku 5.5 rejects a fallbacks list, so the request must not send one."""
    import anthropic

    sent = {}

    class FakeMessages:
        def create(self, **kwargs):
            sent.update(kwargs)
            return reply({"reply": "Hello", "links": []})

    class FakeClient:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    assert (
        assistant.answer([{"role": "user", "content": "Hi"}], signed_in=False)["reply"] == "Hello"
    )
    assert sent["model"] == "claude-haiku-5-5"
    assert "fallbacks" not in sent and "betas" not in sent
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["output_config"]["effort"] == "low"
    assert "temperature" not in sent
