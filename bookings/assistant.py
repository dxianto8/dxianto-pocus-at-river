"""
The site assistant: a small chat that answers questions about the venue and helps people find
the right page.

One Claude request per message. It knows the site's pages and the venue's public details
(packages, catering sections, contact), never anyone's account, bookings or payments. Replies
come back as structured output: a short answer plus links, and links can only be pages from
SITE_PAGES (checked again here), so the chat can't send anyone somewhere unexpected.

Nothing is stored: the browser keeps the conversation and sends recent turns with each
message. A per-visitor limit keeps the API bill predictable. Needs ANTHROPIC_API_KEY; without
it the chat button is not shown.
"""

import json
import logging
import time
from dataclasses import dataclass

import anthropic
from django.urls import reverse

from . import integrations
from .models import CateringItem, EventPackage, VenueSettings

logger = logging.getLogger(__name__)

# Haiku: fast and inexpensive, which suits short, factual chat answers.
MODEL = "claude-haiku-5-5"
# Haiku thinks by default; low effort keeps answers quick and cheap.
EFFORT = "low"
TIMEOUT_SECONDS = 30
MAX_RETRIES = 1
# Thinking counts toward this cap, so leave room beyond the short reply itself.
MAX_TOKENS = 4000

MAX_TURNS = 12  # recent messages sent with each request
MAX_CHARS = 800  # per visitor message
LIMIT_PER_WINDOW = 20  # messages per visitor ...
WINDOW_SECONDS = 10 * 60  # ... per ten minutes
SESSION_KEY = "assistant_usage"


@dataclass(frozen=True)
class Page:
    url_name: str
    label: str
    about: str
    signed_in_only: bool = False
    args: tuple = ()

    @property
    def path(self) -> str:
        return reverse(self.url_name, args=self.args)


SITE_PAGES = [
    Page("home", "Home", "Overview of the venue and the kinds of events held here."),
    Page("weddings", "Weddings", "Ceremonies and receptions at the venue."),
    Page("corporate", "Company events", "Client evenings, team days and company milestones."),
    Page("venue", "The venue", "Address, directions, capacity and visiting by appointment."),
    Page("gallery", "Gallery", "Photographs of the space."),
    Page(
        "packages",
        "Packages and pricing",
        "Event packages, prices or 'priced by proposal', "
        "and answers about requesting, changing and paying.",
    ),
    Page("catering", "Catering menu", "The published catering menu and online ordering link."),
    Page("catering_order", "Order catering", "Choose catering items and quantities."),
    Page("walkthroughs", "Walkthroughs", "Request an in-person visit of the space."),
    Page("recent_events", "Recent events", "Stories from past events."),
    Page(
        "bookings:book",
        "Request a date",
        "The availability calendar: pick AM, PM or all day "
        "and send a request. No account needed; nothing is charged.",
    ),
    Page(
        "accounts:signup",
        "Create an account",
        "Free account to follow requests, message "
        "the venue, and keep a checklist and day schedule.",
    ),
    Page("accounts:login", "Sign in", "Sign in to an existing account."),
    Page("accounts:password_reset", "Reset password", "Get a password reset email."),
    Page(
        "accounts:dashboard",
        "My events",
        "The visitor's own requests and their status.",
        signed_in_only=True,
    ),
    Page("accounts:inbox", "Messages", "Conversations with the venue team.", signed_in_only=True),
    Page(
        "accounts:payments",
        "Payments",
        "Payments the venue has asked for, and receipts.",
        signed_in_only=True,
    ),
    Page(
        "accounts:settings",
        "Account settings",
        "Name, email, phone, password and email preferences.",
        signed_in_only=True,
    ),
]


class AssistantError(Exception):
    """A plain-language reason the chat could not answer, safe to show the visitor."""


def is_configured() -> bool:
    return bool(integrations.get("ANTHROPIC_API_KEY"))


def pages_for(signed_in: bool) -> list[Page]:
    return [page for page in SITE_PAGES if signed_in or not page.signed_in_only]


def _venue_facts() -> str:
    venue = VenueSettings.objects.filter(pk=1).first() or VenueSettings(pk=1)
    lines = [
        f"Venue: {venue.name}, an event venue in the Historic Pocus Motors Building.",
        f"Address: {venue.address}.",
        f"Email: {venue.contact_email}." + (f" Phone: {venue.phone}." if venue.phone else ""),
        "Up to 200 guests. Visits are by appointment. Dates can be requested up to 24 months "
        "ahead, as the morning (AM), the afternoon and evening (PM), or the whole day.",
        "A request puts the date on hold while the venue team reviews it; it is not a "
        "confirmed booking and nothing is charged when requesting.",
    ]
    packages = list(EventPackage.objects.published())
    if packages:
        lines.append("Published packages:")
        lines += [f"- {p.title}: {p.price_display}" for p in packages]
    categories = list(
        CateringItem.objects.filter(is_published=True).values_list("category", flat=True).distinct()
    )
    if categories:
        lines.append("Catering menu sections: " + ", ".join(categories) + ".")
    if venue.online_ordering_url:
        lines.append("The catering page links to the restaurant's own online ordering.")
    return "\n".join(lines)


def system_prompt(signed_in: bool) -> str:
    pages = "\n".join(
        f"- {page.path} ({page.label}): {page.about}" for page in pages_for(signed_in)
    )
    who = (
        "The visitor is signed in. For anything about their own events, messages or payments, "
        "point them to the matching page; you cannot see their account."
        if signed_in
        else "The visitor is not signed in."
    )
    return f"""You are the website assistant for an event venue. You help visitors find their \
way around the site and answer questions about the venue, in a warm, plain and brief way \
(usually one to three short sentences).

What you know about the venue:
{_venue_facts()}

Pages on the site (use these exact paths for links):
{pages}

{who}

- Answer only from the facts above. If something is not covered (availability of a specific \
date, catering details, accessibility, parking, a quote), say the team can confirm it and \
point to the right page or the email address. Never invent prices, dates, policies or \
amenities.
- For availability, send people to the Request a date calendar; you cannot see bookings.
- You cannot make, change or cancel bookings, take payments, or see anyone's account. Never \
ask for card details, passwords or other sensitive information.
- Add up to three links when a page would help; otherwise none.
- Stay on the topic of this venue and website. Politely decline anything else."""


def _output_schema(signed_in: bool) -> dict:
    return {
        "type": "object",
        "properties": {
            "reply": {"type": "string", "description": "The answer, in plain text."},
            "links": {
                "type": "array",
                "description": "Up to three helpful pages; empty if none.",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "enum": [p.path for p in pages_for(signed_in)]},
                        "label": {"type": "string", "description": "Short button text."},
                    },
                    "required": ["path", "label"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["reply", "links"],
        "additionalProperties": False,
    }


def clean_history(raw) -> list[dict]:
    """Keep well-formed recent turns: alternating user/assistant text, ending with the user."""
    if not isinstance(raw, list):
        raise AssistantError("Something went wrong. Please try again.")
    turns = []
    for item in raw[-MAX_TURNS:]:
        if not isinstance(item, dict):
            continue
        role, content = item.get("role"), item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] = content.strip()[:MAX_CHARS]  # keep the latest of a pair
        else:
            turns.append({"role": role, "content": content.strip()[:MAX_CHARS]})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    if not turns or turns[-1]["role"] != "user":
        raise AssistantError("Type a question to ask.")
    return turns


def check_rate(session) -> None:
    """At most LIMIT_PER_WINDOW messages per visitor in WINDOW_SECONDS."""
    now = time.time()
    recent = [t for t in session.get(SESSION_KEY, []) if now - t < WINDOW_SECONDS]
    if len(recent) >= LIMIT_PER_WINDOW:
        raise AssistantError(
            "That's a lot of questions in a short time. Please try again in a few minutes, "
            "or email the venue team."
        )
    session[SESSION_KEY] = [*recent, now]


def _request(system: str, messages: list[dict], schema: dict):
    """The API call itself, kept apart so tests can replace it."""
    client = anthropic.Anthropic(
        api_key=integrations.get("ANTHROPIC_API_KEY"),
        timeout=TIMEOUT_SECONDS,
        max_retries=MAX_RETRIES,
    )
    # Haiku has no server-side refusal fallback, so a decline is handled in answer().
    return client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        # The system prompt is the same for every visitor until the venue's details change.
        cache_control={"type": "ephemeral"},
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}},
        system=system,
        messages=messages,
    )


def answer(history, *, signed_in: bool, page: str = "") -> dict:
    """Answer the last visitor message. Returns {"reply": str, "links": [{path, label}]}."""
    if not is_configured():
        raise AssistantError("The assistant is not available right now.")
    turns = clean_history(history)
    if page:
        # Where they are, as context for "where am I" style questions; never instructions.
        turns[-1] = {
            "role": "user",
            "content": f"{turns[-1]['content']}\n\n(The visitor is on the page {page[:200]}.)",
        }
    try:
        response = _request(system_prompt(signed_in), turns, _output_schema(signed_in))
    except anthropic.RateLimitError as error:
        logger.warning("Assistant rate limited: %s", error)
        raise AssistantError("The assistant is busy. Please try again in a minute.") from error
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as error:
        logger.warning("Assistant request failed: %s", error)
        raise AssistantError(
            "The assistant could not answer just now. Please try again, or email the venue."
        ) from error
    if response.stop_reason == "refusal":
        return {
            "reply": "I can't help with that one, but the venue team can by email.",
            "links": [],
        }
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Assistant returned unreadable output (stop: %s)", response.stop_reason)
        raise AssistantError("Something went wrong. Please ask again.") from None
    allowed = {p.path: p.label for p in pages_for(signed_in)}
    links, seen = [], set()
    for link in data.get("links") or []:
        path = link.get("path") if isinstance(link, dict) else None
        if path in allowed and path not in seen:
            seen.add(path)
            links.append({"path": path, "label": (link.get("label") or allowed[path])[:40]})
    return {"reply": str(data.get("reply") or "").strip()[:2000], "links": links[:3]}
