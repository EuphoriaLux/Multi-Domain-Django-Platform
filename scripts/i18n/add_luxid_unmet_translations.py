"""Add the "LuxID members not met yet" strings (EN, DE, FR).

Coach copy: DE "du", FR "tu". The text a member receives: DE "du", FR "vous".
Appends only missing entries: polib.save() would rewrap the whole catalogue.

Run: python scripts/i18n/add_luxid_unmet_translations.py
     python scripts/build_assets.py --no-npm
"""

from pathlib import Path

import polib

# (msgid / EN, DE, FR)
STRINGS = [
    # --- Verification page card
    (
        "LuxID members not met yet",
        "LuxID-Mitglieder ohne Kontakt",
        "Membres LuxID à rencontrer",
    ),
    (
        "Verified with LuxID, but never at an event and not reached on a call yet. Say hello and invite them to an event.",
        "Mit LuxID verifiziert, aber noch nie bei einem Event und noch nicht telefonisch erreicht. Begrüße sie und lade sie zu einem Event ein.",
        "Vérifiés avec LuxID, mais jamais venus à un événement et pas encore joints par téléphone. Souhaite-leur la bienvenue et invite-les à un événement.",
    ),
    ("Already verified", "Schon verifiziert", "Déjà vérifiés"),
    ("Open list", "Liste öffnen", "Ouvrir la liste"),
    # --- list page
    (
        "They are already verified, so this is a welcome call, not a check. A member leaves this list once a coach reaches them or they check in at an event.",
        "Sie sind schon verifiziert. Es geht also um einen Willkommensanruf, nicht um eine Prüfung. Ein Mitglied verschwindet aus der Liste, sobald ein Coach es erreicht oder es bei einem Event eincheckt.",
        "Ces membres sont déjà vérifiés : c'est un appel de bienvenue, pas un contrôle. Un membre quitte la liste dès qu'un coach l'a joint ou qu'il est enregistré à un événement.",
    ),
    (
        "Verified in the last 30 days",
        "In den letzten 30 Tagen verifiziert",
        "Vérifiés ces 30 derniers jours",
    ),
    (
        "Verified %(age)s ago",
        "Vor %(age)s verifiziert",
        "Vérification il y a %(age)s",
    ),
    ("In Crush Connect", "In Crush Connect", "Dans Crush Connect"),
    ("Log what happened", "Ergebnis eintragen", "Noter le résultat"),
    (
        "No verified phone number",
        "Keine bestätigte Telefonnummer",
        "Aucun numéro de téléphone vérifié",
    ),
    (
        "No member matches this view.",
        "Kein Mitglied passt zu dieser Ansicht.",
        "Aucun membre ne correspond à cette vue.",
    ),
    (
        "A coach has met or called every LuxID member.",
        "Alle LuxID-Mitglieder wurden schon getroffen oder angerufen.",
        "Tous les membres LuxID ont déjà été rencontrés ou appelés.",
    ),
    # --- after logging
    (
        "This member is no longer on the list.",
        "Dieses Mitglied steht nicht mehr auf der Liste.",
        "Ce membre n'est plus sur la liste.",
    ),
    (
        "Call with %(name)s logged. They are off this list now.",
        "Anruf mit %(name)s gespeichert. Das Mitglied steht jetzt nicht mehr auf der Liste.",
        "Appel avec %(name)s enregistré. Ce membre n'est plus sur la liste.",
    ),
    # --- the text the member receives
    (
        "Hi %(first_name)s, this is %(coach_name)s from Crush.lu. I'm one of our coaches and would love to say hello on a short call and tell you about our next events. When would suit you?",
        "Hallo %(first_name)s, hier ist %(coach_name)s von Crush.lu. Ich gehöre zum Coach-Team und würde dich gern bei einem kurzen Anruf kennenlernen und dir von unseren nächsten Events erzählen. Wann passt es dir?",
        "Bonjour %(first_name)s, ici %(coach_name)s de Crush.lu. Je fais partie de nos coachs et j'aimerais faire votre connaissance lors d'un court appel et vous parler de nos prochains événements. Quel moment vous conviendrait ?",
    ),
]

# (msgid, msgid_plural, {language: (singular, plural)})
PLURALS = [
    (
        "%(n)s new in the last 30 days",
        "%(n)s new in the last 30 days",
        {
            "en": ("%(n)s new in the last 30 days", "%(n)s new in the last 30 days"),
            "de": (
                "%(n)s neu in den letzten 30 Tagen",
                "%(n)s neu in den letzten 30 Tagen",
            ),
            "fr": (
                "%(n)s nouveau ces 30 derniers jours",
                "%(n)s nouveaux ces 30 derniers jours",
            ),
        },
    ),
    (
        "%(counter)s member, most recently verified first",
        "%(counter)s members, most recently verified first",
        {
            "en": (
                "%(counter)s member, most recently verified first",
                "%(counter)s members, most recently verified first",
            ),
            "de": (
                "%(counter)s Mitglied, zuletzt verifizierte zuerst",
                "%(counter)s Mitglieder, zuletzt verifizierte zuerst",
            ),
            "fr": (
                "%(counter)s membre, vérifications les plus récentes en premier",
                "%(counter)s membres, vérifications les plus récentes en premier",
            ),
        },
    ),
]


def main():
    root = Path(__file__).resolve().parents[2]
    for language, index in (("en", 0), ("de", 1), ("fr", 2)):
        path = root / "crush_lu" / "locale" / language / "LC_MESSAGES/django.po"
        source = path.read_text(encoding="utf-8")
        po = polib.pofile(path)
        entries = [polib.POEntry(msgid=row[0], msgstr=row[index]) for row in STRINGS]
        entries += [
            polib.POEntry(
                msgid=msgid,
                msgid_plural=msgid_plural,
                msgstr_plural=dict(enumerate(forms[language])),
            )
            for msgid, msgid_plural, forms in PLURALS
        ]
        additions = []
        for entry in entries:
            existing = po.find(entry.msgid)
            if existing is None:
                additions.append(str(entry).strip())
            elif "fuzzy" in existing.flags or not (
                existing.msgstr or existing.msgstr_plural
            ):
                print(f"  {language}: needs a look: {entry.msgid[:50]!r}")
        if additions:
            result = source.rstrip() + "\n\n" + "\n\n".join(additions) + "\n"
            path.write_text(result, encoding="utf-8", newline="\n")
        print(f"{language}: {len(additions)} of {len(entries)} strings added")


if __name__ == "__main__":
    main()
