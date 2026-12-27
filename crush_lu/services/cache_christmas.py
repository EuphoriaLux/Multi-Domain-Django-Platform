"""Multilingual Christmas market route and conversation cards for Crush Cache."""

from django.db import transaction
from django.utils.translation import get_language, override

from crush_lu.models import MeetupEvent
from crush_lu.models.crush_cache import (
    CacheChallenge,
    CacheHunt,
    CacheStation,
    CacheTeam,
)

# Proposed meeting points from the four-market prototype. Walk the course
# before the event and adjust the coordinates/radii in the station admin.
# Place, market, latitude, longitude, radius (metres), conversation rounds.
MARKETS = (
    ("Place de Paris", "Niklosmaart", "49.603440", "6.130690", 100, (1, 2)),
    ("Place de la Constitution", "Wantermaart", "49.609253", "6.129324", 100, (3, 4)),
    (
        "Place d’Armes",
        "Lëtzebuerger Chrëschtmaart",
        "49.611260",
        "6.129110",
        100,
        (5, 6),
    ),
    ("Kinnekswiss", "Wanterpark", "49.615170", "6.125840", 100, (7,)),
)

TITLES = {
    "en": "Crush Walk · Four Christmas markets",
    "fr": "Crush Walk · Les quatre marchés de Noël",
    "de": "Crush Walk · Vier Weihnachtsmärkte",
}

DESCRIPTIONS = {
    "en": (
        "Eight players, four markets and seven conversations. Meet your team by the "
        "tree on Place de Paris. After round three, both teams walk together. "
        "You can skip any question. No purchases are needed."
    ),
    "fr": (
        "Huit personnes, quatre marchés et sept rencontres. Retrouvez votre équipe "
        "au pied du sapin de la place de Paris. Après le troisième tour, les deux "
        "équipes avancent ensemble. Vous pouvez passer une question à tout moment. "
        "Aucun achat nécessaire."
    ),
    "de": (
        "Acht Personen, vier Märkte und sieben Begegnungen. Trefft euer Team am "
        "Weihnachtsbaum auf der Place de Paris. Nach der dritten Runde gehen beide "
        "Teams gemeinsam weiter. Ihr könnt jederzeit eine Frage auslassen. "
        "Ihr müsst nichts kaufen."
    ),
}

_HINTS = {
    1: {
        "en": (
            "Meet by the tall Niklosmaart tree on Place de Paris. Stay clear of the "
            "tram tracks. Show your team symbol to find your teammates."
        ),
        "fr": (
            "Retrouvez le grand sapin du Niklosmaart sur la place de Paris. Restez "
            "à l’écart des voies du tram. Montrez votre symbole pour retrouver les "
            "autres membres de votre équipe."
        ),
        "de": (
            "Trefft euch am großen Weihnachtsbaum des Niklosmaart auf der Place "
            "de Paris. Haltet Abstand zu den Tramgleisen. Zeigt euer Teamsymbol, "
            "um die anderen aus eurem Team zu finden."
        ),
    },
    2: {
        "en": (
            "Follow Avenue de la Liberté to Place de Metz. Cross Pont Adolphe and "
            "take Boulevard Roosevelt towards the Gëlle Fra. Stay out of the valley. "
            "Both teams meet here after round three."
        ),
        "fr": (
            "Suivez l’avenue de la Liberté jusqu’à la place de Metz. Traversez le "
            "pont Adolphe puis suivez le boulevard Roosevelt vers la Gëlle Fra. "
            "Ne descendez pas dans la vallée. Les deux équipes se retrouvent ici "
            "après le troisième tour."
        ),
        "de": (
            "Folgt der Avenue de la Liberté bis zur Place de Metz. Überquert die "
            "Pont Adolphe und folgt dem Boulevard Roosevelt zur Gëlle Fra. Bleibt "
            "oben und geht nicht ins Tal. Nach der dritten Runde treffen sich hier "
            "beide Teams."
        ),
    },
    3: {
        "en": (
            "Use the pedestrian crossings and follow Rue Chimay to Place d’Armes. "
            "Find the bandstand with its Christmas decorations."
        ),
        "fr": (
            "Rejoignez la place d’Armes par la rue Chimay en utilisant les passages "
            "piétons. Cherchez le kiosque et son décor de Noël."
        ),
        "de": (
            "Geht über die Rue Chimay zur Place d’Armes und nutzt die "
            "Fußgängerüberwege. Sucht den weihnachtlich geschmückten Musikpavillon."
        ),
    },
    4: {
        "en": (
            "Look for the glowing heart on Avenue Amélie. Follow the lights "
            "towards the Kinnekswiss stalls. Stay together "
            "until the final round and keep off the ice."
        ),
        "fr": (
            "Passez par l’avenue Amélie et repérez le cœur lumineux. Suivez les "
            "illuminations vers les chalets de la Kinnekswiss. Restez ensemble "
            "jusqu’au dernier défi, hors de la glace."
        ),
        "de": (
            "Haltet auf der Avenue Amélie Ausschau nach dem leuchtenden Herz. "
            "Folgt den Lichtern zu den Ständen auf der Kinnekswiss. Bleibt bis "
            "zur letzten Runde zusammen und geht nicht aufs Eis."
        ),
    },
}

# Each card set is shared by all four pairs. Keep the prompts in the same
# order across languages so partners can each read in their own language.
_ROUNDS = {
    1: {
        "en": (
            "Two truths and a lie",
            "Take turns sharing three short holiday stories. Make one up. Your "
            "partner guesses which one. Both of you reveal your lie before you switch partners.",
            (
                "The strangest gift I ever received…",
                "One holiday, I ended up…",
                "The dish I ruined in front of everyone…",
            ),
        ),
        "fr": (
            "Deux vérités et un mensonge",
            "À tour de rôle, racontez trois petites histoires sur vos fêtes de fin "
            "d’année. Inventez-en une. L’autre devine laquelle. Révélez tous les "
            "deux votre mensonge avant de changer de duo.",
            (
                "Le cadeau le plus étrange que j’ai reçu…",
                "Un jour, pendant les fêtes, je me suis retrouvé…",
                "Le plat que j’ai raté devant tout le monde…",
            ),
        ),
        "de": (
            "Zwei Wahrheiten und eine Lüge",
            "Erzählt euch abwechselnd drei kurze Geschichten von den Feiertagen. "
            "Erfindet jeweils eine davon. Die andere Person rät, welche es ist. "
            "Löst beide eure Lüge auf, bevor ihr wechselt.",
            (
                "Das seltsamste Geschenk, das ich je bekommen habe…",
                "An einem Feiertag bin ich einmal hier gelandet…",
                "Das Gericht, das mir vor allen misslungen ist…",
            ),
        ),
    },
    2: {
        "en": (
            "The mystery scent",
            "Pick a scent near the stalls. Give three clues without naming it. "
            "When your partner guesses, share the memory it brings back, then "
            "swap roles. If no scent stands out, describe a decoration instead.",
            (
                "What colour goes with this scent?",
                "Where might you find it?",
                "Who would you share it with?",
            ),
        ),
        "fr": (
            "Le parfum mystère",
            "Chacun repère une odeur près des chalets. Sans la nommer, donnez "
            "trois indices. Dès que votre partenaire devine, racontez le souvenir "
            "associé, puis inversez les rôles. Si vous ne sentez rien, faites "
            "deviner une décoration.",
            (
                "Une couleur qui va avec cette odeur ?",
                "Dans quel endroit la rencontre-t-on ?",
                "Avec qui aimeriez-vous la partager ?",
            ),
        ),
        "de": (
            "Der geheimnisvolle Duft",
            "Sucht euch einen Duft an den Ständen aus. Gebt drei Hinweise, ohne "
            "ihn zu nennen. Erzählt nach dem Raten, woran euch der Duft erinnert, "
            "und tauscht die Rollen. Falls euch kein Duft auffällt, beschreibt "
            "ein Stück Weihnachtsschmuck.",
            (
                "Welche Farbe passt zu diesem Duft?",
                "Wo begegnet er dir?",
                "Mit wem würdest du ihn gerne teilen?",
            ),
        ),
    },
    3: {
        "en": (
            "A Ferris wheel ride",
            "Find the Ferris wheel. For each question, count to three and answer "
            "at the same time. Compare all five answers and talk about the one "
            "that surprised you most. No ride needed.",
            (
                "Mountains or beach?",
                "Mulled wine or hot chocolate?",
                "Movie night or spontaneous night out?",
                "Dogs or cats?",
                "Family holidays or a sunny getaway?",
            ),
        ),
        "fr": (
            "Un tour de grande roue",
            "Repérez la grande roue. Pour chaque question, comptez jusqu’à trois "
            "et répondez en même temps. Comparez vos cinq réponses et discutez "
            "du choix qui vous surprend le plus. Pas besoin de monter dans la roue.",
            (
                "Montagne ou plage ?",
                "Vin chaud ou chocolat chaud ?",
                "Film à la maison ou sortie improvisée ?",
                "Chien ou chat ?",
                "Fêtes en famille ou voyage au soleil ?",
            ),
        ),
        "de": (
            "Eine Runde im Riesenrad",
            "Sucht das Riesenrad. Zählt bei jeder Frage bis drei und antwortet "
            "gleichzeitig. Vergleicht eure fünf Antworten. Welche hat euch am "
            "meisten überrascht? Ihr müsst nicht mitfahren.",
            (
                "Berge oder Strand?",
                "Glühwein oder heiße Schokolade?",
                "Filmabend zu Hause oder spontan ausgehen?",
                "Hund oder Katze?",
                "Feiertage mit der Familie oder ab in die Sonne?",
            ),
        ),
    },
    4: {
        "en": (
            "Christmas for €500",
            "Near the Gëlle Fra, plan a Christmas escape for two with €500 in total. "
            "One picks a place, the other an activity. Pick just one of the three "
            "twists. Agree on travel and costs, then pitch the idea to another "
            "pair in one sentence.",
            (
                "One experience must be free.",
                "No flights. How will you get there?",
                "It snows. What’s your backup plan?",
            ),
        ),
        "fr": (
            "Noël à 500 €",
            "Face à la Gëlle Fra, imaginez une escapade de Noël pour deux avec "
            "500 € au total. L’un choisit la destination, l’autre ajoute une "
            "activité. Choisissez une seule des trois contraintes. Mettez-vous "
            "d’accord sur le trajet et le budget, puis présentez votre idée en "
            "une phrase à un autre duo.",
            (
                "Un des moments du voyage doit être gratuit.",
                "Pas d’avion. Quel trajet choisissez-vous ?",
                "Il neige. Quel est votre plan B ?",
            ),
        ),
        "de": (
            "Weihnachten für 500 €",
            "Plant an der Gëlle Fra einen Weihnachtsausflug für zwei mit insgesamt "
            "500 €. Eine Person wählt das Ziel, die andere eine Aktivität. Wählt "
            "eine der drei Bedingungen aus. Einigt euch auf die Anreise und die "
            "Kosten. Stellt eure Idee einem anderen Duo in einem Satz vor.",
            (
                "Ein Erlebnis muss kostenlos sein.",
                "Ihr dürft nicht fliegen. Wie kommt ihr hin?",
                "Es schneit. Was ist euer Plan B?",
            ),
        ),
    },
    5: {
        "en": (
            "The €10 gift",
            "Describe your ideal Sunday. Browse the Place d’Armes stalls together. "
            "Secretly choose a gift under €10 for each other. Reveal your choices "
            "and explain what you learned about your partner. No purchase needed.",
            (
                "What would remind them of that Sunday?",
                "Which treat might they enjoy?",
                "If everything costs more, invent a handmade gift.",
            ),
        ),
        "fr": (
            "Le cadeau à 10 €",
            "Décrivez chacun votre dimanche idéal. Regardez ensemble les chalets "
            "de la place d’Armes et choisissez en secret un cadeau à moins de 10 € "
            "pour l’autre. Révélez vos choix et expliquez ce que vous avez retenu "
            "de votre partenaire. Aucun achat nécessaire.",
            (
                "Quel objet lui rappellerait ce dimanche ?",
                "Quelle petite gourmandise pourrait lui plaire ?",
                "Si tout est trop cher, imaginez un cadeau fait maison.",
            ),
        ),
        "de": (
            "Das 10-Euro-Geschenk",
            "Beschreibt euch euren idealen Sonntag. Schaut euch gemeinsam die "
            "Stände auf der Place d’Armes an. Sucht heimlich ein Geschenk für "
            "unter 10 € für die andere Person aus. Verratet eure Wahl und was ihr "
            "übereinander erfahren habt. Ihr müsst nichts kaufen.",
            (
                "Was würde die andere Person an diesen Sonntag erinnern?",
                "Welche Leckerei könnte ihr schmecken?",
                "Wenn alles zu teuer ist, denkt euch ein selbst gemachtes Geschenk aus.",
            ),
        ),
    },
    6: {
        "en": (
            "The hidden detail",
            "Secretly choose a detail in the decorations near the bandstand. "
            "Your partner gets three yes-or-no questions. Point out the detail "
            "after three questions, then swap roles.",
            (
                "Does it sparkle?",
                "Is it above our heads?",
                "Can we see more than one?",
            ),
        ),
        "fr": (
            "Le détail caché",
            "Choisissez en secret un détail du décor autour du kiosque. Votre "
            "partenaire dispose de trois questions auxquelles vous répondez par "
            "oui ou non. Montrez ensuite le détail et échangez les rôles.",
            (
                "Est-ce que cela brille ?",
                "Est-ce plus haut que nous ?",
                "Est-ce qu’on en voit plusieurs ?",
            ),
        ),
        "de": (
            "Das versteckte Detail",
            "Sucht euch heimlich ein Detail der Dekoration am Musikpavillon aus. "
            "Die andere Person darf drei Fragen stellen, auf die ihr mit Ja oder "
            "Nein antwortet. Zeigt dann das Detail und tauscht die Rollen.",
            (
                "Glitzert es?",
                "Ist es über unseren Köpfen?",
                "Sieht man mehr als eins davon?",
            ),
        ),
    },
    7: {
        "en": (
            "A heart in three words",
            "Think of the glowing heart along the route. Each choose one word for "
            "tonight. Pick a third together, then make a Christmas wish using all "
            "three. Share your wish with the group before the finale.",
            (
                "For the coming year, we wish you…",
                "If the heart could talk, it would say…",
                "Under the lights of Luxembourg…",
            ),
        ),
        "fr": (
            "Le cœur en trois mots",
            "Pensez au cœur lumineux aperçu en chemin. Chacun choisit un mot pour "
            "cette soirée. Trouvez un troisième mot ensemble, puis composez un "
            "vœu de Noël qui contient les trois. Partagez votre vœu avec le "
            "groupe avant la finale.",
            (
                "Pour l’année qui vient, on vous souhaite…",
                "Si ce cœur pouvait parler, il dirait…",
                "Sous les lumières de Luxembourg…",
            ),
        ),
        "de": (
            "Ein Herz in drei Worten",
            "Denkt an das leuchtende Herz auf dem Weg hierher. Wählt jeweils ein "
            "Wort für diesen Abend und gemeinsam ein drittes. Formuliert einen "
            "Weihnachtswunsch mit allen drei Wörtern und teilt ihn vor dem "
            "Finale mit der Gruppe.",
            (
                "Für das kommende Jahr wünschen wir euch…",
                "Wenn dieses Herz sprechen könnte, würde es sagen…",
                "Unter den Lichtern von Luxemburg…",
            ),
        ),
    },
}


def _language():
    language = (get_language() or "en").split("-")[0]
    return language if language in TITLES else "en"


def round_content(number):
    """Return one pair's prompts for the given round (1–7)."""
    title, instructions, cards = _ROUNDS[number][_language()]
    return {"title": title, "instructions": instructions, "cards": list(cards)}


_SOLO = {
    "en": (
        "A moment to yourself",
        "Stay near your group. Try this on your own and keep your idea for the next conversation.",
        (
            "Spot a tree decoration and invent a holiday story about how it got there.",
            "Pick a festive scent. What memory does it bring back?",
            "Imagine seeing Luxembourg from the Ferris wheel. Which three places would you point out?",
            "Plan a free winter date starting at the Gëlle Fra. Where would you go next?",
            "Find a gift you could make yourself. Who would you make it for?",
            "Spot a tiny detail on a chalet. Think of three clues to help someone find it.",
            "Choose three words for the coming year. Turn them into a wish to share at the finale.",
        ),
    ),
    "fr": (
        "Un moment pour toi",
        "Reste près du groupe. Relève ce défi en solo et garde ton idée pour la prochaine discussion.",
        (
            "Repère une décoration du sapin et invente une histoire de Noël sur son arrivée ici.",
            "Choisis une odeur de fête. Quel souvenir te rappelle-t-elle ?",
            "Imagine Luxembourg vu de la grande roue. Quels sont les trois endroits que tu montrerais ?",
            "Imagine un rendez-vous d’hiver gratuit au départ de la Gëlle Fra. Où irais-tu ensuite ?",
            "Trouve un cadeau que tu pourrais fabriquer. À qui l’offrirais-tu ?",
            "Repère un petit détail sur un chalet. Imagine trois indices pour le faire deviner.",
            "Choisis trois mots pour l’année à venir. Fais-en un vœu à partager à la finale.",
        ),
    ),
    "de": (
        "Ein Moment für dich",
        "Bleib in der Nähe der Gruppe. Löse die Aufgabe allein und merk dir deine Idee fürs nächste Gespräch.",
        (
            "Such dir einen Baumschmuck aus. Erfinde eine Weihnachtsgeschichte darüber, wie er hierherkam.",
            "Wähle einen weihnachtlichen Duft. Welche Erinnerung weckt er?",
            "Stell dir den Blick vom Riesenrad auf Luxemburg vor. Welche drei Orte würdest du zeigen?",
            "Plane ein kostenloses Winterdate ab der Gëlle Fra. Wohin würdest du als Nächstes gehen?",
            "Finde ein Geschenk, das du selbst basteln könntest. Wem würdest du es schenken?",
            "Entdecke ein kleines Detail an einer Hütte. Denk dir drei Hinweise aus, um es zu finden.",
            "Wähle drei Wörter fürs kommende Jahr. Formuliere daraus einen Wunsch fürs Finale.",
        ),
    ),
}


def solo_content(number):
    title, instructions, prompts = _SOLO[_language()]
    return {
        "title": title,
        "instructions": instructions,
        "cards": [prompts[number - 1]],
    }


def station_hint(number, size=8):
    """Return the pedestrian directions to one market (1–4)."""
    if size == 6 and number in (1, 2):
        language = _language()
        together = {
            "en": "Both teams stay together from the first round.",
            "fr": "Les deux équipes restent ensemble dès le premier tour.",
            "de": "Beide Teams bleiben ab der ersten Runde zusammen.",
        }
        directions = _HINTS[number][language]
        if number == 2:
            directions = directions.rsplit(". ", 1)[0] + "."
        return f"{directions} {together[language]}"
    return _HINTS[number][_language()]


class ChristmasSetupUnavailable(ValueError):
    """The event or coach is not eligible to set up a Christmas walk."""


def can_host_christmas_walk(event):
    return (
        event.event_type == "crush_cache"
        and not event.is_cancelled
        and event.max_participants == 8
    )


def _create_stations(hunt):
    for order, (place, market, lat, lng, radius, rounds) in enumerate(MARKETS, 1):
        translations = {}
        questions = {number: {} for number in rounds}
        for language in TITLES:
            with override(language):
                translations[f"name_{language}"] = f"{place} · {market}"
                translations[f"intro_text_{language}"] = station_hint(order)
                for number in rounds:
                    content = round_content(number)
                    prompt = f"{content['title']}\n\n{content['instructions']}"
                    questions[number][f"question_{language}"] = prompt

        station = CacheStation.objects.create(
            hunt=hunt,
            order=order,
            latitude=lat,
            longitude=lng,
            radius_meters=radius,
            unlock_mode="gps",
            **translations,
        )
        for challenge_order, number in enumerate(rounds, 1):
            CacheChallenge.objects.create(
                station=station,
                challenge_order=challenge_order,
                challenge_type="open_text",
                correct_answer="",
                points_awarded=0,
                **questions[number],
            )


@transaction.atomic
def setup_christmas_hunt(event_id, coach_id):
    """Create the draft once. Return (hunt, created) without editing existing data."""
    try:
        event = MeetupEvent.objects.select_for_update().get(pk=event_id)
    except MeetupEvent.DoesNotExist as exc:
        raise ChristmasSetupUnavailable("Event not found.") from exc

    if not can_host_christmas_walk(event):
        raise ChristmasSetupUnavailable(
            "Choose a non-cancelled eight-seat Crush Cache event."
        )

    # The creator can see the team map and control the hunt. Verify the
    # assignment inside the transaction, even on a repeated form submission.
    coach = (
        event.coaches.select_for_update()
        .filter(pk=coach_id, is_active=True, user__is_active=True)
        .first()
    )
    if not coach:
        raise ChristmasSetupUnavailable(
            "Choose an active coach assigned to this event."
        )

    # A one-to-one constraint covers races with other creation paths such as
    # the admin. Keep any existing hunt, team codes and field adjustments.
    hunt, created = CacheHunt.objects.get_or_create(
        event=event,
        defaults={
            "created_by_id": coach.user_id,
            "status": "draft",
            "navigation_mode": "compass",
            "rotation_mode": True,
            "team_size_max": 4,
            "allow_self_join": False,
            **{f"title_{lang}": title for lang, title in TITLES.items()},
            **{f"description_{lang}": text for lang, text in DESCRIPTIONS.items()},
        },
    )
    if created:
        _create_stations(hunt)
        CacheTeam.objects.create(hunt=hunt, name="Sapin", color="#22c55e")
        CacheTeam.objects.create(hunt=hunt, name="Étoile", color="#eab308")
    return hunt, created
