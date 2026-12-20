"""Create the single Christmas beta explicitly, never at import or migration time."""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from crush_lu.models import CrushCoach, MeetupEvent
from crush_lu.models.crush_cache import CacheHunt
from .cache_access import production_scope
from .cache_christmas import MARKETS, setup_christmas_hunt

_TITLES = {
    "fr": "Crush Cache · Les quatre marchés de Noël (BÊTA)",
    "de": "Crush Cache · Vier Weihnachtsmärkte (BETA)",
    "en": "Crush Cache · Four Christmas markets (BETA)",
}

_COPY = {
    "fr": (
        "Et si tu faisais sept rencontres le temps d’une balade de Noël ? "
        "Retrouve ton équipe au pied du grand sapin de la place de Paris. "
        "À huit, vous explorerez quatre marchés de Luxembourg-Ville. "
        "À chaque tour, un nouveau duo et un défi de cinq minutes pour briser la glace. "
        "Tu peux passer une question à tout moment.\n\n"
        "Cette première édition est gratuite et réservée à huit membres vérifiés. "
        "Viens avec un téléphone chargé et une connexion mobile. Ouvre Crush.lu "
        "dans Safari ou Chrome et autorise la localisation pour le parcours. "
        "Aucun achat nécessaire. À la fin, raconte-nous ce qui t’a plu et ce qu’on peut améliorer."
    ),
    "de": (
        "Lerne bei einem Weihnachtsspaziergang sieben neue Menschen kennen. "
        "Triff dein Team am großen Weihnachtsbaum auf der Place de Paris. Zu acht "
        "erkundet ihr vier Märkte in Luxemburg-Stadt. In jeder Runde gibt es ein "
        "neues Gegenüber und eine fünfminütige Aufgabe. Du darfst jede Frage auslassen.\n\n"
        "Die Beta ist kostenlos und auf acht verifizierte Mitglieder begrenzt. "
        "Bring ein geladenes Smartphone mit mobilen Daten mit. Öffne Crush.lu in "
        "Safari oder Chrome und erlaube den Standortzugriff für den Rundgang. "
        "Du musst nichts kaufen. Erzähl uns am Ende, was dir gefallen hat und was wir verbessern können."
    ),
    "en": (
        "Meet seven new people on a Christmas walk. Find your team by the big tree "
        "on Place de Paris. The eight of you will explore four markets in Luxembourg City. "
        "Each round brings a new partner and a five-minute challenge. You can skip any question.\n\n"
        "This free beta is for eight verified members. Bring a charged phone with mobile data. "
        "Open Crush.lu in Safari or Chrome and allow location access for the walk. "
        "No purchases are needed. Afterwards, tell us what you enjoyed and what we could improve."
    ),
}


@transaction.atomic
def prepare_beta(user, starts_at):
    """Return the existing pilot unchanged on retry. Never publish or enrol."""
    if not production_scope() or not (user.is_superuser and user.is_active):
        raise PermissionDenied
    coach = (
        CrushCoach.objects.select_for_update()
        .filter(user=user, user__is_active=True, is_active=True)
        .first()
    )
    if coach is None:
        raise PermissionDenied
    pilot = CacheHunt.objects.filter(production_beta=True).first()
    if pilot:
        return pilot, False
    if starts_at <= timezone.now():
        raise ValidationError(_("Choose a future start time."))
    if MeetupEvent.objects.filter(
        event_type="crush_cache", date_time=starts_at
    ).exists():
        raise ValidationError(_("A Crush Cache event already exists at that time."))

    event = MeetupEvent(
        **{f"title_{lang}": title for lang, title in _TITLES.items()},
        **{f"description_{lang}": description for lang, description in _COPY.items()},
        event_type="crush_cache",
        location="Niklosmaart · Place de Paris",
        address="Place de Paris, L-2314 Luxembourg",
        address_street=MARKETS[0][0],
        address_postcode="2314",
        address_town="Luxembourg",
        canton="Luxembourg",
        latitude=MARKETS[0][2],
        longitude=MARKETS[0][3],
        date_time=starts_at,
        duration_minutes=90,
        registration_deadline=starts_at - timedelta(hours=1),
        registration_fee=0,
        registration_mode=MeetupEvent.REGISTRATION_MODE_DIRECT,
        max_participants=8,
        reserved_premium_seats=0,
        profile_requirement="approved",
        is_published=False,
        is_private_invitation=False,
    )
    event.full_clean()
    event.save()
    event.coaches.add(coach)
    hunt, _created = setup_christmas_hunt(event.pk, coach.pk)
    hunt.production_beta = True
    hunt.save(update_fields=["production_beta"])
    return hunt, True
