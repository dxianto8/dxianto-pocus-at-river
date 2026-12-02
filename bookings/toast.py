"""
Toast: bring the restaurant's Toast menu into the catering menu.

Uses Toast's Standard API access (the self-service option for restaurant operators) with the
menus:read scope: sign in with the client id and secret, then read the restaurant's published
menus (menus API V2). The items become draft catering items on a Menu upload, exactly like a
menu read from a file, so staff check them (especially prices) before publishing.

Placing orders in Toast or taking payment through Toast needs a Toast partner integration and
is not attempted here. Set the venue's "online ordering link" to send guests to the
restaurant's own Toast ordering page instead.
"""

import json
import logging
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import integrations
from .models import CateringItem, MenuUpload

logger = logging.getLogger(__name__)

TIMEOUT = 20  # seconds; the admin waits on this
# One price for the item. Size, time-of-day and open prices are left for the team to quote.
FIXED_PRICES = {None, "BASE_PRICE", "MENU_SPECIFIC_PRICE"}


class ToastError(Exception):
    """A plain-language reason the import did not work."""


def is_configured() -> bool:
    names = ["TOAST_CLIENT_ID", "TOAST_CLIENT_SECRET", "TOAST_RESTAURANT_GUID"]
    return all(integrations.get(name) for name in names)


def _request(url: str, *, data: dict | None = None, headers: dict | None = None) -> dict:
    body = json.dumps(data).encode() if data is not None else None
    request = urllib.request.Request(
        url,
        data=body,
        method="POST" if body is not None else "GET",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - fixed host
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        reasons = {
            401: "Toast did not accept the client id and secret. Check TOAST_CLIENT_ID and "
            "TOAST_CLIENT_SECRET.",
            403: "These Toast credentials are not allowed to read menus. Ask Toast to add the "
            "menus:read scope.",
            404: "Toast found no published menu for this restaurant. Check "
            "TOAST_RESTAURANT_GUID and that the menu is published in Toast.",
        }
        raise ToastError(
            reasons.get(error.code, f"Toast answered with an error ({error.code}). Try again.")
        ) from error
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise ToastError("Could not reach Toast just now. Try again in a minute.") from error


def _token() -> str:
    reply = _request(
        f"{settings.TOAST_API_HOST}/authentication/v1/authentication/login",
        data={
            "clientId": integrations.get("TOAST_CLIENT_ID"),
            "clientSecret": integrations.get("TOAST_CLIENT_SECRET"),
            "userAccessType": "TOAST_MACHINE_CLIENT",
        },
    )
    token = (reply.get("token") or {}).get("accessToken")
    if not token:
        raise ToastError("Toast did not return a sign-in token. Check the client id and secret.")
    return token


def fetch_menus() -> dict:
    """The restaurant's published menus, as Toast returns them."""
    return _request(
        f"{settings.TOAST_API_HOST}/menus/v2/menus",
        headers={
            "Authorization": f"Bearer {_token()}",
            "Toast-Restaurant-External-ID": integrations.get("TOAST_RESTAURANT_GUID"),
        },
    )


def menu_items(restaurant: dict, only_menu: str = "") -> list[dict]:
    """
    Flatten Toast's menus into catering rows: one per item, with its group as the category.
    Items Toast prices by size or time of day have no single price, so they are left to quote.
    """
    rows = []

    def walk(group: dict, category: str):
        # Toast's sort order first; items without one keep their place after those with one.
        items = group.get("menuItems") or []
        ordered = sorted(items, key=lambda i: (i.get("sortOrder") is None, i.get("sortOrder") or 0))
        for item in ordered:
            name = (item.get("name") or "").strip()
            if not name:
                continue
            price = None
            fixed = item.get("pricingStrategy") in FIXED_PRICES
            if fixed and item.get("price") is not None:
                try:
                    price = Decimal(str(item["price"])).quantize(Decimal("0.01"))
                except InvalidOperation:
                    price = None
            rows.append(
                {
                    "category": category[:80],
                    "title": name[:120],
                    "description": (item.get("description") or "").strip()[:1000],
                    "price": price,
                }
            )
        for child in group.get("menuGroups") or []:
            walk(child, (child.get("name") or category).strip())

    for menu in restaurant.get("menus") or []:
        if only_menu and (menu.get("name") or "").strip().lower() != only_menu.strip().lower():
            continue
        for group in menu.get("menuGroups") or []:
            walk(group, (group.get("name") or menu.get("name") or "Menu").strip())
    return rows


def import_menu(user=None, upload: MenuUpload | None = None) -> MenuUpload:
    """
    Read the Toast menu into draft catering items. With `upload`, refresh that import's
    drafts; otherwise start a new one. Nothing is published until staff choose to.
    """
    if not is_configured():
        raise ToastError(
            "Toast is not connected. Add the client ID, client secret and restaurant "
            "GUID in Integrations."
        )
    restaurant = fetch_menus()
    menu_name = integrations.get("TOAST_MENU_NAME")
    rows = menu_items(restaurant, menu_name)
    if not rows:
        wanted = f' named "{menu_name}"' if menu_name else ""
        raise ToastError(f"Toast returned no menu items{wanted}.")
    raw = json.dumps(restaurant).encode()
    categories = list(dict.fromkeys(row["category"] for row in rows))
    unpriced = sum(row["price"] is None for row in rows)
    with transaction.atomic():
        if upload is None:
            upload = MenuUpload(
                title=f"Toast menu, {timezone.localdate():%B %-d, %Y}",
                source=MenuUpload.Source.TOAST,
                uploaded_by=user,
            )
        upload.filename = "toast-menus.json"
        upload.content_type = "application/json"
        upload.size = len(raw)
        upload.data = raw
        upload.status = MenuUpload.Status.READ
        upload.error = ""
        upload.notes = (
            f"{unpriced} item{'s are' if unpriced != 1 else ' is'} priced by size or time of day "
            "in Toast; they show as quoted. Check them before publishing."
            if unpriced
            else ""
        )
        upload.read_at = timezone.now()
        upload.save()
        upload.items.filter(is_published=False).delete()
        CateringItem.objects.bulk_create(
            CateringItem(
                source_upload=upload,
                category=row["category"],
                category_order=categories.index(row["category"]) + 1,
                display_order=position,
                title=row["title"],
                description=row["description"],
                price=row["price"],
                is_published=False,
            )
            for position, row in enumerate(rows, start=1)
        )
    return upload
