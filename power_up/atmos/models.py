"""Atmos data model — trimmed for the live-clickable pilot slice.

Matches the power_up.crm/onboarding convention: UUID primary keys throughout
(`power_up/crm/models.py`), so a guessed/enumerated URL can't address another
table's data.

**Deliberately deferred from docs/specs/atmos-bar-ordering.md** to get a
vertical slice live quickly — noted here rather than silently dropped:

- `Settlement` (§4.9) — no payment/billing UI in this slice.
- The 2-hour guest window and its warning/expired states (§5) —
  `guest_window_minutes` is kept on `Venue` for later, but nothing enforces
  it yet.
- Rank escalation (§3.3, "Captain" -> "Supreme Overlord") — the alias
  system that actually got built (`power_up.atmos.lore.personas`) is a
  fixed noir catalog with no rank ladder, so `Guest.alias` is stable for
  the life of the guest record, no escalation field.
- `Order.idempotency_key` (§8.2) — double-submit protection matters for a
  real bar on real wifi; skipped for a single-operator demo click-through.

**What this model adds beyond the spec:** `Order.vignette` /
`Order.vignette_source`. The spec's data model (§4.8) has nowhere to store
the chronicle output at all — see docs/specs/atmos-bar-ordering.md for the
gap this closes.
"""

from __future__ import annotations

import re
import secrets
import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone

from power_up.storage import powerup_media_storage, powerup_upload_path

# Mirrors printing.layout.money()'s mapping — kept here too since templates
# can't easily call an imported function, and printing/ deliberately stays
# Django-free (no models import), so the dependency can't run the other way.
_CURRENCY_SYMBOLS = {"EUR": "€", "GBP": "£", "USD": "$"}


def currency_symbol(code: str) -> str:
    """Shared by Venue (live, pre-order display) and Order (the currency
    actually snapshotted at placement) so both render the same way — falls
    back to the bare code (with a trailing space) rather than an ambiguous
    plain number, same as printing.layout.money()."""
    return _CURRENCY_SYMBOLS.get(code, code + " ")


class Venue(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    slug = models.SlugField(unique=True)
    address = models.CharField(max_length=255, blank=True, default="")
    currency = models.CharField(max_length=3, default="EUR")
    service_open = models.BooleanField(
        default=True, help_text="Master switch — off means no ordering anywhere."
    )
    guest_window_minutes = models.PositiveSmallIntegerField(
        default=120, help_text="Reserved for the window mechanic (not yet enforced)."
    )
    # `Order.objects.filter(venue=venue).count() + 1` used to derive the
    # next order_number — but OrderAdmin allows deleting orders, and a
    # deleted row moves the count backwards, so a later order can reuse an
    # already-issued short_code. A monotonic counter, incremented under the
    # same venue-row lock _create_order_atomic already holds, can't go
    # backwards regardless of what gets deleted afterward.
    next_order_number = models.PositiveIntegerField(default=1)
    bar_story_enabled = models.BooleanField(
        default=True,
        help_text=(
            "Show the Bar Story section (tonight's shared story, one chapter "
            "per round) next to the order system."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def currency_symbol(self) -> str:
        """Guest-facing menu/cart templates hardcoded '€' until this existed
        — the ticket already went through printing.layout.money(), so a
        non-EUR venue would show one currency while ordering and get a
        different one on the printed ticket."""
        return currency_symbol(self.currency)


class Table(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    venue = models.ForeignKey(Venue, related_name="tables", on_delete=models.CASCADE)
    label = models.CharField(max_length=32)
    qr_token = models.CharField(max_length=22, unique=True, db_index=True)
    # The table's own tablet (the Restophone kiosk device) opens
    # /atmos/tablet/<tablet_token>/. Deliberately a second secret, not the
    # qr_token: the QR is printed on a sticker anyone at the table can
    # photograph, while the tablet can open the whole table's tab and settle
    # it. Null only for rows that predate the field until their first save.
    tablet_token = models.CharField(
        max_length=22, unique=True, null=True, blank=True, editable=False
    )
    seats = models.PositiveSmallIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["venue", "label"], name="uniq_table_label_per_venue"
            ),
        ]
        ordering = ["label"]

    def __str__(self) -> str:
        return f"{self.venue.name} — Table {self.label}"

    def clean(self):
        super().clean()
        # The KDS renders `order.tab.table.label` LIVE, while an already-
        # issued short_code and its chronicle event bake the placement-time
        # label directly into their text — the two would silently diverge
        # the moment a table with active history gets renamed (an order for
        # "4" starts showing under a "9" badge on the KDS, delivered to the
        # wrong table). Once a table has any tabs at all, its label is
        # frozen; deactivate and create a new table instead of renaming one
        # with history. Runs on both the standalone TableAdmin and the
        # VenueAdmin inline — full_clean() is called for each inline row.
        if self.pk is not None:
            original_label = (
                Table.objects.filter(pk=self.pk).values_list("label", flat=True).first()
            )
            if (
                original_label is not None
                and original_label != self.label
                and self.tabs.exists()
            ):
                raise ValidationError(
                    {
                        "label": (
                            "Cannot rename a table that already has tabs — the KDS, "
                            "issued short codes, and chronicle events all bake in the "
                            "old label. Deactivate this table and create a new one "
                            "instead."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        if not self.qr_token:
            # secrets.token_urlsafe(16) per spec §4.3 — the QR encodes this,
            # never the PK, so a leaked sticker can be rotated independently
            # of order history.
            self.qr_token = secrets.token_urlsafe(16)
        if not self.tablet_token:
            self.tablet_token = secrets.token_urlsafe(16)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = [*update_fields, "tablet_token"]
        super().save(*args, **kwargs)


class MenuCategory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    venue = models.ForeignKey(
        Venue, related_name="menu_categories", on_delete=models.CASCADE
    )
    # The stock photos that ship with the app (power_up/static/atmos/stock/).
    # A fixed list on purpose: production serves static files through a
    # manifest, where a path to a file that does not exist fails the whole
    # page, so the menu may only ever point at files that are really there.
    PHOTO_CHOICES = [
        ("cocktails", "Cocktails"),
        ("beer_wine", "Beer and wine"),
        ("soft", "Soft drinks and alcohol-free"),
        ("coffee", "Coffee and tea"),
        ("snacks", "Snacks and food"),
        ("bar", "The bar (general)"),
    ]
    # Lower-case words in a category name that pick its photo when staff
    # left the field on "choose for me". First match wins.
    _PHOTO_KEYWORDS = [
        (
            "soft",
            ("soft", "0%", "alcohol-free", "sans alcool", "juice", "jus", "water"),
        ),
        ("coffee", ("coffee", "café", "cafe", "tea", "thé", "kaffee", "hot")),
        ("cocktails", ("cocktail", "spirit", "long drink", "shot", "gin", "rum")),
        (
            "beer_wine",
            ("beer", "bière", "biere", "bier", "wine", "vin", "wein", "crémant"),
        ),
        ("snacks", ("snack", "food", "bite", "plate", "planche", "tapas", "essen")),
    ]

    name = models.CharField(max_length=120)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_visible = models.BooleanField(default=True)
    photo = models.CharField(
        max_length=12,
        choices=PHOTO_CHOICES,
        blank=True,
        default="",
        help_text="Photo shown above this group on the menu. Empty: chosen from the name.",
    )

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name_plural = "menu categories"

    def __str__(self) -> str:
        return self.name

    @property
    def photo_key(self) -> str:
        if self.photo:
            return self.photo
        name = self.name.lower()
        for key, words in self._PHOTO_KEYWORDS:
            if any(word in name for word in words):
                return key
        return "bar"

    @property
    def photo_static_path(self) -> str:
        """Path for the static tag. Always one of the shipped files."""
        return f"atmos/stock/cat-{self.photo_key.replace('_', '-')}.jpg"


class MenuItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category = models.ForeignKey(
        MenuCategory, related_name="items", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=160)
    description = models.TextField(blank=True, default="")
    # A negative price has no legitimate meaning here (it would let a guest
    # be *paid* to order, and corrupt total_amount/settlement records) —
    # enforced at both the admin-form level (validator) and the DB level
    # (CheckConstraint below), so a non-admin write path can't bypass it.
    price = models.DecimalField(
        max_digits=7, decimal_places=2, validators=[MinValueValidator(Decimal("0"))]
    )
    image = models.ImageField(
        upload_to=powerup_upload_path("atmos/menu"),
        storage=powerup_media_storage,
        blank=True,
        null=True,
    )
    is_available = models.BooleanField(default=True, help_text="The 86-button.")
    contains_alcohol = models.BooleanField(default=False)
    allergens = models.CharField(max_length=255, blank=True, default="")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(price__gte=0), name="menuitem_price_non_negative"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    # The item photos that ship with the app (power_up/static/atmos/stock/items/).
    # Shown when staff have not uploaded a photo of their own. Same rule as
    # MenuCategory.PHOTO_CHOICES: a fixed list of files that really exist,
    # because production's static manifest fails the page on a missing one.
    # Whole words in the lower-cased item name, first match wins, so the
    # specific drinks come before the generic ones ("espresso martini"
    # before anything else, "pils" before "lager", "lager" before "beer").
    _STOCK_PHOTO_WORDS = [
        ("espresso-martini", ("espresso martini",)),
        ("old-fashioned", ("old fashioned",)),
        ("smoky-mezcalita", ("mezcal", "mezcalita")),
        ("whiskey-sour", ("sour",)),
        ("french-75", ("french 75",)),
        ("basil-smash", ("smash", "basil")),
        ("negroni", ("negroni",)),
        ("spritz", ("spritz", "aperol")),
        ("mule", ("mule",)),
        ("berry-fizz", ("fizz", "mocktail", "virgin")),
        ("ipa", ("ipa",)),
        ("wheat-beer", ("wheat", "weizen", "weissbier", "blanche")),
        ("draught-beer", ("pils", "pilsner", "draught", "draft")),
        ("lager", ("lager",)),
        ("draught-beer", ("beer", "bière", "biere", "bier")),
        ("sparkling", ("crémant", "cremant", "champagne", "prosecco", "cava", "sparkling")),
        ("rose", ("rosé", "rose")),
        ("red-wine", ("red", "rouge", "rotwein")),
        ("white-wine", ("white", "blanc", "weisswein")),
        ("nuts", ("nuts", "peanuts", "almonds")),
        ("olives", ("olives", "olive")),
        ("charcuterie", ("charcuterie", "planche")),
        ("cheese-board", ("cheese", "fromage", "käse")),
        ("patatas-bravas", ("bravas", "potatoes", "fries", "frites")),
        ("croquettes", ("croquettes", "croquette", "kroketten")),
        ("chips-dip", ("chips", "nachos", "crisps", "dip")),
    ]

    @property
    def stock_photo_path(self) -> str:
        """Static path of a shipped photo matching the name, or "" for none."""
        name = self.name.lower()
        for key, words in self._STOCK_PHOTO_WORDS:
            for word in words:
                if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", name):
                    return f"atmos/stock/items/{key}.webp"
        return ""


class Tab(models.Model):
    STATUS_CHOICES = [("open", "Open"), ("closed", "Closed")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    table = models.ForeignKey(Table, related_name="tabs", on_delete=models.CASCADE)
    venue = models.ForeignKey(Venue, related_name="tabs", on_delete=models.CASCADE)
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default="open")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["table"],
                condition=Q(status="open"),
                name="uniq_open_tab_per_table",
            ),
        ]

    def __str__(self) -> str:
        return f"Tab for {self.table} ({self.status})"

    @property
    def amount_due(self) -> Decimal:
        """Everything ordered on this tab that the bar did not cancel."""
        total = self.orders.exclude(status="cancelled").aggregate(
            total=models.Sum("total_amount")
        )["total"]
        return (total or Decimal("0.00")).quantize(Decimal("0.01"))

    def clean(self):
        super().clean()
        # `save()` below only ever handles the open->closed direction (it
        # stamps closed_at, settles guests). Nothing resets closed_at,
        # restores opened_at, or reactivates settled guests for the reverse
        # transition, so admin staff flipping a closed tab's status back to
        # "open" would leave a tab that's simultaneously "open" (accepting
        # new scans/guests/orders) and still carrying its old closed_at and
        # settled guest history — the next scan of this table would attach
        # a fresh service to what looks like a still-open previous one.
        # Reopening isn't a supported transition; scanning the table again
        # creates a genuinely fresh tab instead.
        if self.pk is not None:
            original_status = (
                Tab.objects.filter(pk=self.pk).values_list("status", flat=True).first()
            )
            if original_status == "closed" and self.status == "open":
                raise ValidationError(
                    {
                        "status": (
                            "Cannot reopen a closed tab — scan the table again to "
                            "start a fresh one."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        # `venue` is denormalised for staff queries (see Guest's comment on
        # the same tradeoff) — it must never be independently settable, or
        # the default admin lets staff pick a table at venue A and a venue
        # field pointing at B: a scan of A's QR reuses that tab and serves
        # B's menu, creating guests and orders under the wrong venue's KDS.
        # Always derive it, so the two can't diverge regardless of what's
        # submitted.
        self.venue_id = self.table.venue_id
        current = (
            Tab.objects.filter(pk=self.pk).values_list("status", "closed_at").first()
            if self.pk is not None
            else None
        )
        was_open = current is not None and current[0] == "open"
        just_closed = was_open and self.status == "closed"
        if self.status == "closed" and self.closed_at is None:
            if just_closed:
                # No other writer touches this field (checked repo-wide) —
                # every normal open->closed transition used to leave it NULL
                # forever, making visit-duration/closure-time records
                # inaccurate. Stamp it in the same save() as the transition
                # rather than a follow-up query.
                self.closed_at = timezone.now()
            elif current is not None and current[1] is not None:
                # This instance was loaded before a CONCURRENT save already
                # closed the same tab and stamped closed_at — its own
                # closed_at is still None from that earlier read. Without
                # this, the plain super().save() below would overwrite the
                # real timestamp with NULL. Adopt what's already committed
                # instead of clobbering it.
                self.closed_at = current[1]
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = [*update_fields, "closed_at"]
        super().save(*args, **kwargs)
        if just_closed:
            # join.html tells guests "we only keep this for tonight" — but
            # tab closure is the natural end of that promise, not the
            # cutoff-based purge_stale_guest_names command (which is
            # dry-run by default, has no scheduled invocation on this
            # platform, and only fires after guest_window_minutes has
            # passed regardless of whether the tab already closed). Purge
            # EVERY guest on this tab, not just status="active" ones —
            # GuestAdmin lets staff mark a guest "removed"/"settled" (e.g.
            # ejecting someone) before the tab itself closes, and that
            # guest's display_name/alias_snapshot must not survive close-of-
            # night just because it already left the "active" bucket.
            with transaction.atomic():
                # Same broadened selection purge_stale_guest_names.py uses
                # (see its own comment for the exact race this covers):
                # deliberately NOT a bare `exclude(display_name="")` — a
                # guest whose display_name already reads "" (staff cleared
                # it, or an earlier purge already ran) can still carry a
                # leftover personal `Order.alias_snapshot` from a race where
                # a placement committed `guest.display` just after that
                # clear. Excluding on the (already-cleared) field alone
                # would leave that leftover snapshot untouched forever.
                stale_guests = list(
                    self.guests.filter(
                        Q(display_name__gt="")
                        | (
                            Q(orders__isnull=False)
                            & ~Q(orders__alias_snapshot=F("alias"))
                        )
                    ).distinct()
                )
                # purge_display_name() resets each stale guest's order
                # snapshots to its alias before clearing display_name — see
                # its own docstring for why that order matters. One save()
                # per named guest instead of a set-based update; fine for
                # the handful of guests a single tab has.
                for guest in stale_guests:
                    guest.purge_display_name()
                # `uniq_active_alias_per_venue` treats every `status="active"`
                # guest as occupying its alias, with no link to whether the
                # guest's own tab is still open. Without this, a closed
                # tab's still-active guests keep reserving their personas
                # indefinitely — the catalog slowly starves across service
                # nights, and joins eventually fail once it's crowded
                # enough that the bounded collision-retry in guest_join
                # can't find a free one. Guests already removed/settled
                # keep their existing status/settled_at — only the name
                # purge above applies to them.
                self.guests.filter(status="active").update(
                    status="settled", settled_at=timezone.now()
                )


class Guest(models.Model):
    STATUS_CHOICES = [
        ("active", "Active"),
        ("settled", "Settled"),
        ("removed", "Removed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tab = models.ForeignKey(Tab, related_name="guests", on_delete=models.CASCADE)
    # Denormalised so uniqueness can be enforced with a plain DB constraint —
    # Django can't constrain across the tab -> venue join (spec §4.7).
    venue = models.ForeignKey(Venue, related_name="guests", on_delete=models.CASCADE)
    alias = models.CharField(
        max_length=32, help_text="The rolled noir persona. The delivery key."
    )
    display_name = models.CharField(max_length=20, blank=True, default="")
    joined_at = models.DateTimeField(auto_now_add=True)
    last_activity_at = models.DateTimeField(auto_now=True)
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default="active")
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["venue", "alias"],
                condition=Q(status="active"),
                name="uniq_active_alias_per_venue",
            ),
        ]
        ordering = ["joined_at"]

    def __str__(self) -> str:
        return self.display

    def save(self, *args, **kwargs):
        # Same reasoning as Tab.save() above: GuestAdmin exposes `tab` and
        # this denormalised `venue` as independent fields with no
        # cross-check, so a guest at venue-A's tab with venue set to B would
        # get a cookie serving B's menu while its orders (and KDS delivery)
        # stay tied to A's tab. Always derive it.
        self.venue_id = self.tab.venue_id
        super().save(*args, **kwargs)

    @property
    def display(self) -> str:
        """What staff see and shout — spec §3.7."""
        return self.display_name or self.alias

    def purge_display_name(self) -> int:
        """Resets this guest's own `Order.alias_snapshot` copies back to
        `alias` and clears `display_name` — the "erase this guest's typed
        personal name everywhere" step shared by `Tab.save()`'s tab-close
        purge and `purge_stale_guest_names`'s cutoff-based sweep. Order
        snapshots are reset BEFORE clearing display_name, or a typed name
        still only living in `alias_snapshot` would be left as the sole
        remaining copy of something we're about to promise is gone.

        Caller owns whatever locking/atomicity it needs around this (e.g.
        `select_for_update()` — see `purge_stale_guest_names`). Returns the
        number of `Order` rows whose `alias_snapshot` was reset.
        """
        order_count = self.orders.exclude(alias_snapshot=self.alias).update(
            alias_snapshot=self.alias
        )
        if self.display_name:
            self.display_name = ""
            self.save(update_fields=["display_name"])
        return order_count


class Order(models.Model):
    STATUS_CHOICES = [
        ("placed", "Placed"),
        ("accepted", "Accepted"),
        ("preparing", "Preparing"),
        ("served", "Served"),
        ("cancelled", "Cancelled"),
    ]
    # spec §4.10 — validated here, not the view.
    _TRANSITIONS = {
        "placed": {"accepted", "cancelled"},
        "accepted": {"preparing", "cancelled"},
        "preparing": {"served", "cancelled"},
        "served": set(),
        "cancelled": set(),
    }
    _TIMESTAMP_FIELD = {
        "accepted": "accepted_at",
        "served": "served_at",
        "cancelled": "cancelled_at",
    }

    # The guest-facing progress rail. "cancelled" is deliberately absent: it is
    # not a stage the order passes through, it replaces the rail entirely.
    # Labels are guest copy, not STATUS_CHOICES — the bar says "Mixing", the
    # model says "preparing".
    PROGRESS_STAGES = [
        ("placed", "Placed"),
        ("accepted", "Accepted"),
        ("preparing", "Mixing"),
        ("served", "Served"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    guest = models.ForeignKey(Guest, related_name="orders", on_delete=models.CASCADE)
    tab = models.ForeignKey(Tab, related_name="orders", on_delete=models.CASCADE)
    venue = models.ForeignKey(Venue, related_name="orders", on_delete=models.CASCADE)
    # 12, not 8: "T" + table.label[:3] + "-" + order_number formatted `:02d`
    # (a *minimum* width, not a cap) needs room for order_number to grow
    # past 3 digits over a venue's lifetime without truncating/erroring —
    # 1 + 3 + 1 + up to 4 digits = 9 already exceeded the old max_length=8.
    short_code = models.CharField(max_length=12, db_index=True)
    alias_snapshot = models.CharField(max_length=32)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="placed")
    note = models.TextField(blank=True, default="")
    placed_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    served_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    total_amount = models.DecimalField(
        max_digits=9, decimal_places=2, default=Decimal("0.00")
    )
    # Snapshotted at placement time, same reasoning as every other *_snapshot
    # field on this model: total_amount/unit_price_snapshot are numbers taken
    # at order time, but the ticket used to re-render with the *live*
    # Venue.currency. Staff changing a venue's currency later would silently
    # turn a historical €12.00 order into a $12.00 receipt.
    currency = models.CharField(max_length=3, default="EUR")

    # Not in the spec's §4.8 table — see the module docstring. Populated by
    # power_up.atmos.lore.engine.generate_vignette() at placement time.
    vignette = models.TextField(blank=True, default="")
    vignette_source = models.CharField(max_length=16, blank=True, default="")

    class Meta:
        ordering = ["-placed_at"]
        indexes = [models.Index(fields=["venue", "status", "placed_at"])]

    @property
    def progress(self):
        """The rail as data: ``[{"label", "state"}, ...]``.

        ``state`` is ``done``, ``now``, ``end`` or ``""``. Derived once because
        order_status.html used to restate the same four comparisons twice — for
        the segments and again for their labels — so a change to the sequence
        had to land in eight places and the two halves could silently disagree
        about which stage was current.
        """
        names = [name for name, _ in self.PROGRESS_STAGES]
        last = len(names) - 1
        try:
            current = names.index(self.status)
        except ValueError:
            # cancelled, or any status that is not on the rail
            current = -1

        stages = []
        for index, (_name, label) in enumerate(self.PROGRESS_STAGES):
            if index < current:
                state = "done"
            elif index == current:
                state = "end" if index == last else "now"
            else:
                state = ""
            stages.append({"label": label, "state": state})
        return stages

    def __str__(self) -> str:
        return f"{self.short_code} — {self.alias_snapshot}"

    @property
    def contains_alcohol(self) -> bool:
        """Spec §8.5: flag alcohol-containing orders so staff check at
        delivery. Reads each OrderItem's own snapshot, not the live
        MenuItem — staff editing or repurposing a menu item after an order
        is placed must not silently add or clear the warning on an order
        already in flight. Callers should `.prefetch_related("items")`
        first — this still works without it, just at N+1 query cost."""
        return any(i.contains_alcohol_snapshot for i in self.items.all())

    @property
    def currency_symbol(self) -> str:
        """The symbol for `self.currency` — the placement-time snapshot, not
        whatever `self.venue.currency` reads today."""
        return currency_symbol(self.currency)

    def transition_to(self, new_status: str) -> None:
        allowed = self._TRANSITIONS.get(self.status, set())
        if new_status not in allowed:
            raise ValidationError(
                f"Cannot move an order from '{self.status}' to '{new_status}'."
            )
        self.status = new_status
        stamp_field = self._TIMESTAMP_FIELD.get(new_status)
        if stamp_field:
            setattr(self, stamp_field, timezone.now())
        self.save(update_fields=["status", stamp_field] if stamp_field else ["status"])


class OrderItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, related_name="items", on_delete=models.CASCADE)
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT)
    name_snapshot = models.CharField(max_length=160)
    unit_price_snapshot = models.DecimalField(max_digits=7, decimal_places=2)
    # Snapshotted at placement time — see Order.contains_alcohol's docstring
    # for why this can't just read menu_item.contains_alcohol live.
    contains_alcohol_snapshot = models.BooleanField(default=False)
    quantity = models.PositiveSmallIntegerField(default=1)
    note = models.CharField(max_length=160, blank=True, default="")
    line_total = models.DecimalField(max_digits=9, decimal_places=2)

    def save(self, *args, **kwargs):
        self.line_total = (self.unit_price_snapshot * self.quantity).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.quantity}x {self.name_snapshot}"


class Settlement(models.Model):
    """How a tab was paid, recorded when the table's tablet closes it.

    Demonstration only for now: no payment provider is called and no money
    moves. `is_demo` is stored on every row so that once a real provider is
    wired in, the demonstration rows can never be mistaken for takings.
    """

    METHOD_CHOICES = [
        ("card", "Card on the tablet"),
        ("counter", "At the counter"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tab = models.OneToOneField(Tab, related_name="settlement", on_delete=models.CASCADE)
    venue = models.ForeignKey(
        Venue, related_name="settlements", on_delete=models.CASCADE
    )
    method = models.CharField(max_length=8, choices=METHOD_CHOICES)
    amount = models.DecimalField(max_digits=9, decimal_places=2)
    currency = models.CharField(max_length=3, default="EUR")
    is_demo = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        demo = " (demo)" if self.is_demo else ""
        return f"{self.tab.table} — {self.amount} {self.currency}{demo}"

    def save(self, *args, **kwargs):
        self.venue_id = self.tab.venue_id
        super().save(*args, **kwargs)

    @property
    def currency_symbol(self) -> str:
        return currency_symbol(self.currency)
