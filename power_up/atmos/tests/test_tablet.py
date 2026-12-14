"""The table tablet: start screen, table tab, demonstration payment, Bar
Story, and the on-screen staff ticket.

The tablet is the table's own kiosk device, opened by `Table.tablet_token`.
What these tests pin is the boundary around that token: a phone that scanned
the QR must never reach the table's tab or be able to close it.
"""

from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import Client, override_settings

from power_up.atmos.models import (
    Guest,
    MenuCategory,
    MenuItem,
    Order,
    Settlement,
    Tab,
    Table,
    Venue,
)

# Same host + urlconf arrangement as test_kds_print: /atmos/ only resolves
# under the power-up.lu host, and literal paths are used throughout.
pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("_power_up_urls"),
]


@pytest.fixture
def _power_up_urls():
    cache.clear()
    with override_settings(ROOT_URLCONF="azureproject.urls_power_up"):
        yield


@pytest.fixture
def client():
    return Client(HTTP_HOST="power-up.lu")


@pytest.fixture
def bar(db):
    venue = Venue.objects.create(name="Atmos Test Bar", slug="atmos-test")
    table = Table.objects.create(venue=venue, label="4")
    other_table = Table.objects.create(venue=venue, label="9")
    category = MenuCategory.objects.create(venue=venue, name="Drinks")
    spritz = MenuItem.objects.create(
        category=category, name="Spritz", price=Decimal("8.50"), contains_alcohol=True
    )
    water = MenuItem.objects.create(
        category=category, name="Water", price=Decimal("3.00")
    )
    return venue, table, other_table, spritz, water


def _start(client, table):
    return client.post(f"/atmos/tablet/{table.tablet_token}/start/")


def _order(client, item, qty=1):
    """Adds `item` to the cart and sends the round, the way the cart page
    does: with the reviewed total."""
    client.post("/atmos/cart/add/", {"item_id": str(item.id), "quantity": qty})
    total = (item.price * qty).quantize(Decimal("0.01"))
    response = client.post(
        "/atmos/order/place/",
        {"expected_total": str(total), "expected_currency": "EUR"},
    )
    assert response.status_code == 302, response.content[:300]
    return Order.objects.latest("placed_at")


def test_every_table_gets_its_own_tablet_token(bar):
    _venue, table, other_table, *_ = bar
    assert table.tablet_token and other_table.tablet_token
    assert table.tablet_token != other_table.tablet_token
    assert table.tablet_token != table.qr_token


def test_start_screen_then_start_opens_tab_and_menu(client, bar):
    _venue, table, *_ = bar
    response = client.get(f"/atmos/tablet/{table.tablet_token}/")
    assert response.status_code == 200
    assert b"Start ordering" in response.content
    assert not Tab.objects.exists()  # looking at the screen opens nothing

    response = _start(client, table)
    assert response.status_code == 302 and response.url == "/atmos/menu/"
    guest = Guest.objects.get()
    assert guest.tab.table == table and guest.tab.status == "open"

    menu = client.get("/atmos/menu/")
    assert menu.status_code == 200
    assert b"Our tab" in menu.content and b"Bar Story" in menu.content
    # A tablet that already has a party goes straight back to the menu.
    again = client.get(f"/atmos/tablet/{table.tablet_token}/")
    assert again.status_code == 302 and again.url == "/atmos/menu/"


def test_unknown_or_qr_token_is_not_a_tablet(client, bar):
    _venue, table, *_ = bar
    assert client.get("/atmos/tablet/not-a-token/").status_code == 404
    assert client.get(f"/atmos/tablet/{table.qr_token}/").status_code == 404


def test_closed_bar_shows_closed_and_start_opens_nothing(client, bar):
    venue, table, *_ = bar
    venue.service_open = False
    venue.save()
    assert (
        b"taking orders" in client.get(f"/atmos/tablet/{table.tablet_token}/").content
    )
    _start(client, table)
    assert not Guest.objects.exists()


def test_tab_lists_rounds_and_demo_payment_closes_it(client, bar):
    venue, table, _other, spritz, water = bar
    _start(client, table)
    first = _order(client, spritz, 2)
    cancelled = _order(client, water, 1)
    cancelled.transition_to("cancelled")

    tab_page = client.get("/atmos/tab/")
    assert tab_page.status_code == 200
    assert first.short_code.encode() in tab_page.content
    assert tab_page.context["amount_due"] == Decimal("17.00")  # cancelled not charged

    pay_page = client.get("/atmos/tab/pay/")
    assert b"Demonstration" in pay_page.content

    response = client.post("/atmos/tab/pay/", {"method": "card"})
    assert response.status_code == 302 and response.url == "/atmos/tab/paid/"

    settlement = Settlement.objects.get()
    assert settlement.amount == Decimal("17.00")
    assert settlement.method == "card"
    assert settlement.is_demo is True
    assert settlement.venue == venue
    tab = Tab.objects.get()
    assert tab.status == "closed" and tab.closed_at is not None
    assert Guest.objects.get().status == "settled"

    paid = client.get("/atmos/tab/paid/")
    assert paid.status_code == 200
    assert b"Nothing was charged" in paid.content

    # The party is over: the menu sends the tablet back to its start screen,
    # and a new party gets a fresh tab, not the paid one.
    menu = client.get("/atmos/menu/")
    assert menu.status_code == 302
    assert menu.url == f"/atmos/tablet/{table.tablet_token}/"
    _start(client, table)
    assert Tab.objects.filter(table=table).count() == 2
    assert client.get("/atmos/tab/").context["amount_due"] == Decimal("0.00")


def test_invalid_payment_method_changes_nothing(client, bar):
    _venue, table, _other, spritz, _water = bar
    _start(client, table)
    _order(client, spritz)
    client.post("/atmos/tab/pay/", {"method": "bitcoin"})
    assert not Settlement.objects.exists()
    assert Tab.objects.get().status == "open"


def test_leaving_an_empty_tab_frees_the_table_without_a_settlement(client, bar):
    _venue, table, *_ = bar
    _start(client, table)
    client.post("/atmos/tab/pay/", {"method": "counter"})
    assert Tab.objects.get().status == "closed"
    assert not Settlement.objects.exists()
    assert b"free again" in client.get("/atmos/tab/paid/").content


def test_phone_guest_cannot_see_or_close_the_table_tab(client, bar):
    """A guest who joined by QR at the same table is not the tablet."""
    _venue, table, _other, spritz, _water = bar
    tablet = Client(HTTP_HOST="power-up.lu")
    _start(tablet, table)
    _order(tablet, spritz)

    client.get(f"/atmos/t/{table.qr_token}/")
    client.post("/atmos/join/", {"rolled_alias": ""})
    assert Guest.objects.filter(tab__table=table).count() == 2

    assert b"Scan the code" in client.get("/atmos/tab/").content
    client.post("/atmos/tab/pay/", {"method": "card"})
    assert Tab.objects.get().status == "open"
    assert not Settlement.objects.exists()
    assert b"Our tab" not in client.get("/atmos/menu/").content


def test_tablet_session_cannot_act_on_another_tables_guest(client, bar):
    """The tablet marker alone is not enough: it must match the guest's own
    table. Here the browser holds table 9's tablet marker but a guest cookie
    from table 4."""
    _venue, table, other_table, spritz, _water = bar
    _start(client, table)
    _order(client, spritz)
    session = client.session
    session["atmos_tablet_token"] = other_table.tablet_token
    session.save()

    response = client.post("/atmos/tab/pay/", {"method": "card"})
    assert response.status_code == 302
    assert response.url == f"/atmos/tablet/{other_table.tablet_token}/"
    assert Tab.objects.get(table=table).status == "open"


def test_bar_story_shows_every_tables_chapters_by_persona_only(client, bar):
    venue, table, other_table, spritz, water = bar
    _start(client, table)
    own = _order(client, water)
    assert own.vignette  # the deterministic fallback always writes a line

    other = Client(HTTP_HOST="power-up.lu")
    _start(other, other_table)
    theirs = _order(other, spritz)
    # A typed personal name must never reach another table's screen.
    Order.objects.filter(pk=theirs.pk).update(alias_snapshot="Jean Dupont")

    page = client.get("/atmos/story/")
    assert page.status_code == 200
    assert len(page.context["chapters"]) == 2
    assert page.context["crew_count"] == 2 and page.context["own_count"] == 1
    assert theirs.guest.alias.encode() in page.content
    assert b"Jean Dupont" not in page.content
    assert page.context["mission"]

    venue.bar_story_enabled = False
    venue.save()
    assert client.get("/atmos/story/").status_code == 302
    assert b"Bar Story" not in client.get("/atmos/menu/").content


def test_staff_ticket_is_staff_only_and_shows_the_ticket(client, bar):
    _venue, table, _other, spritz, _water = bar
    _start(client, table)
    order = _order(client, spritz)

    anonymous = Client(HTTP_HOST="power-up.lu")
    assert anonymous.get(f"/atmos/staff/order/{order.pk}/ticket/").status_code == 302

    staff = get_user_model().objects.create_user(
        username="barkeeper", email="bar@example.com", password="x", is_staff=True
    )
    staff.user_permissions.add(Permission.objects.get(codename="view_order"))
    anonymous.force_login(staff)
    response = anonymous.get(f"/atmos/staff/order/{order.pk}/ticket/")
    assert response.status_code == 200
    assert order.short_code.encode() in response.content
    assert b"Spritz" in response.content


def test_rotating_the_tablet_token_cuts_the_old_tablet_off(client, bar):
    _venue, table, _other, spritz, _water = bar
    _start(client, table)
    _order(client, spritz)
    table.tablet_token = None
    table.save()
    assert table.tablet_token

    assert b"Scan the code" in client.get("/atmos/tab/").content
    client.post("/atmos/tab/pay/", {"method": "card"})
    assert Tab.objects.get().status == "open"


def test_menu_is_grouped_with_a_shipped_photo_per_group(client, bar):
    """Every group points at a photo file that really ships with the app:
    production serves static files through a manifest, where one missing
    file fails the whole menu page."""
    from pathlib import Path

    from django.conf import settings

    venue, table, *_ = bar
    empty = MenuCategory.objects.create(venue=venue, name="Kitchen (closed)")
    wine = MenuCategory.objects.create(venue=venue, name="Vins & Crémants")
    MenuItem.objects.create(category=wine, name="Riesling", price=Decimal("6.00"))
    _start(client, table)

    page = client.get("/atmos/menu/")
    names = [section["category"].name for section in page.context["sections"]]
    assert names == ["Drinks", "Vins & Crémants"]  # nothing to order, no group
    assert empty.name.encode() not in page.content
    assert f'href="#cat-{wine.id}"'.encode() in page.content
    assert b"cat-beer-wine.jpg" in page.content  # picked from the name

    stock = Path(settings.BASE_DIR) / "power_up" / "static" / "atmos" / "stock"
    keys = [key for key, _label in MenuCategory.PHOTO_CHOICES]
    for key in keys:
        category = MenuCategory(name="x", photo=key)
        assert (stock / Path(category.photo_static_path).name).is_file(), key
    assert MenuCategory(name="Something else").photo_key == "bar"
    for name in ("hero-bar.jpg", "story.jpg"):
        assert (stock / name).is_file()
