"""Build a coach rehearsal from fictional players and the live Christmas rules."""

from itertools import combinations

from django.utils.translation import gettext

from crush_lu.geo import bearing_deg, haversine_m

from . import cache_attendance, cache_rotations
from .cache_christmas import MARKETS, _language, solo_content, station_hint

_PLAYERS = (
    ("A", "Sophie", "F"),
    ("B", "Thomas", "M"),
    ("C", "Julie", "F"),
    ("D", "Marc", "M"),
    ("E", "Laura", "F"),
    ("F", "Lucas", "M"),
    ("G", "Emma", "F"),
    ("H", "Paul", "M"),
)


def _plans():
    genders = {key: gender for key, _, gender in _PLAYERS}
    seated = {key: index // 4 for index, key in enumerate(genders)}
    teams = (0, 1)
    plans = {}
    for size in (8, 7, 6):
        for ids in combinations(genders, size):
            attending = {key: genders[key] for key in ids}
            assigned = cache_attendance._allocation(attending, teams, seated)
            # Live seats sort by team then membership PK. Original letters
            # stand in for those persistent PKs, including after a team move.
            plans["".join(ids)] = [
                [key for key in ids if assigned[key] == team] for team in teams
            ]
    return plans


def _schedule(size):
    by_market = (
        cache_rotations.SIX_BY_MARKET if size == 6 else cache_rotations.BY_MARKET
    )
    rounds = []
    for market, (place, name, *_) in enumerate(MARKETS, 1):
        hint = station_hint(market, size)
        for number in by_market[market - 1]:
            pairs, solo = cache_rotations._round(number, size)
            rounds.append(
                {
                    "number": number,
                    "market": market,
                    "place": place,
                    "name": name,
                    "hint": hint,
                    "pairs": list(pairs),
                    "solo": solo,
                    "card": cache_rotations._card(number, size),
                    "solo_card": solo_content(number) if solo else None,
                }
            )
    return rounds


def _legs():
    """Simulate a compass fix from the previous market, without phone GPS."""
    origin = (49.602600, 6.131000)  # Fictional start just south of Place de Paris.
    legs = []
    for market in MARKETS:
        target = market[2:4]
        legs.append(
            {
                "distance_m": max(1, round(haversine_m(*origin, *target))),
                "bearing": round(bearing_deg(*origin, *target)) % 360,
            }
        )
        origin = target
    return legs


def build_solo_field(coach_id):
    """Give seat A seven fictional partners and the real four station targets."""
    hints = {
        "en": (
            "Find the tall Niklosmaart tree on Place de Paris. Stay clear of the tram tracks.",
            "Follow Avenue de la Liberté to Place de Metz, cross Pont Adolphe and head towards the Gëlle Fra.",
            "Follow Rue Chimay to the bandstand on Place d’Armes.",
            "Look for the glowing heart on Avenue Amélie and follow the lights to Kinnekswiss.",
        ),
        "fr": (
            "Rejoins le grand sapin du Niklosmaart sur la place de Paris. Reste à l’écart des voies du tram.",
            "Suis l’avenue de la Liberté jusqu’à la place de Metz, traverse le pont Adolphe et avance vers la Gëlle Fra.",
            "Suis la rue Chimay jusqu’au kiosque de la place d’Armes.",
            "Repère le cœur lumineux sur l’avenue Amélie et suis les lumières jusqu’à la Kinnekswiss.",
        ),
        "de": (
            "Suche den großen Weihnachtsbaum des Niklosmaart auf der Place de Paris. Halte Abstand zu den Tramgleisen.",
            "Gehe über die Avenue de la Liberté zur Place de Metz, überquere die Pont Adolphe und gehe zur Gëlle Fra.",
            "Folge der Rue Chimay zum Musikpavillon auf der Place d’Armes.",
            "Suche das leuchtende Herz an der Avenue Amélie und folge den Lichtern zur Kinnekswiss.",
        ),
    }[_language()]
    names = {key: name for key, name, _ in _PLAYERS}
    rounds = _schedule(8)
    for item in rounds:
        pair = next(pair for pair in item["pairs"] if "A" in pair)
        partner = pair.replace("A", "")
        item.update(
            hint=hints[item["market"] - 1],
            partner=partner,
            partner_name=names[partner],
        )
    return {
        **_rules(),
        "storage_key": f"crush-cache:solo:v1:{coach_id}",
        "rounds": rounds,
        "targets": [
            {"lat": float(lat), "lng": float(lng), "radius": radius}
            for _, _, lat, lng, radius, _ in MARKETS
        ],
    }


def build_simulation():
    """Return the rehearsal, including compass legs and the two-team finale.

    Each plan key lists original player IDs in order. Flatten its two teams
    to map the schedule's seat letters A, B, ... to the players present.
    Schedules are keyed by string group size and use the active language.
    """
    return {
        "players": [
            {"id": key, "name": name, "gender": gender}
            for key, name, gender in _PLAYERS
        ],
        "plans": _plans(),
        "schedules": {str(size): _schedule(size) for size in (6, 7, 8)},
        "legs": _legs(),
        **_rules(),
    }


def _rules():
    return {
        "round_seconds": cache_rotations.ROUND_SECONDS,
        "change_seconds": cache_rotations.CHANGE_SECONDS,
        # Mirror cache_rotations.synchronize in Sapin, Étoile order.
        "clues": [
            gettext("I travel from face to face without taking a single step."),
            gettext("People often say cheese to bring me out in a photo."),
        ],
        "answers": [
            "smile",
            "a smile",
            "the smile",
            "sourire",
            "un sourire",
            "le sourire",
            "lächeln",
            "ein lächeln",
            "das lächeln",
            "laecheln",
        ],
    }
