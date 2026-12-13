"""Add the DE/FR strings of the profile verification edge-case fixes.

Member copy: DE "du", FR "vous". Coach copy: DE "du", FR "tu".

Two kinds of entries:

* Missing ones are appended as text at the end of the catalogue.
  ``polib.save()`` would rewrap all of it.
* Some strings of the verification flows were in the catalogue but never
  translated: an empty ``msgstr``, or a fuzzy guess copied from another
  string, which gettext ignores. So the WhatsApp code messages, the door's
  "photo mismatch" texts and a few review-page notices were shown in English
  on /de/ and /fr/. Their block is rewritten in place and nothing else in
  the file moves.

An entry that already carries a real translation is left alone.

Run: python scripts/i18n/add_verification_edge_case_translations.py
     python scripts/build_assets.py --no-npm
"""

import re
import sys
from pathlib import Path

import polib

# (msgid / EN, DE, FR)
STRINGS = [
    # --- member: the status page after a coach took them from the call queue
    (
        "%(coach)s will call you to verify your profile",
        "%(coach)s ruft dich an, um dein Profil zu verifizieren",
        "%(coach)s vous appellera pour vérifier votre profil",
    ),
    (
        "A Crush coach will call you to verify your profile",
        "Ein Crush Coach ruft dich an, um dein Profil zu verifizieren",
        "Un coach Crush vous appellera pour vérifier votre profil",
    ),
    (
        "Your Crush coach will get in touch by phone or message to arrange a short call.",
        "Dein Crush Coach meldet sich per Telefon oder Nachricht, um einen kurzen Anruf zu vereinbaren.",
        "Votre coach Crush vous contactera par téléphone ou par message pour convenir d’un court appel.",
    ),
    # --- member: the WhatsApp message prefilled for that coach's Crush number
    (
        "Hi %(coach)s, it's %(member)s from Crush.lu. I'd like to arrange my verification call.",
        "Hallo %(coach)s, hier ist %(member)s von Crush.lu. Ich möchte meinen Verifizierungsanruf vereinbaren.",
        "Bonjour %(coach)s, c’est %(member)s de Crush.lu. J’aimerais convenir de mon appel de vérification.",
    ),
    (
        "Hi, it's %(member)s from Crush.lu. I'd like to arrange my verification call with my coach %(coach)s.",
        "Hallo, hier ist %(member)s von Crush.lu. Ich möchte meinen Verifizierungsanruf mit meinem Coach %(coach)s vereinbaren.",
        "Bonjour, c’est %(member)s de Crush.lu. J’aimerais convenir de mon appel de vérification avec mon coach %(coach)s.",
    ),
    # --- member: Crush Connect after a coach call
    (
        "Verified by a coach call",
        "Durch einen Anruf mit einem Coach verifiziert",
        "Vérifié lors d’un appel avec un coach",
    ),
    (
        "A Crush coach spoke with you and approved your profile, so you can join Crush Connect and the Mix. Taking part in a Crush event unlocks the active Connect journey and up to two new profiles a day, once the other steps are complete.",
        "Ein Crush Coach hat mit dir gesprochen und dein Profil freigegeben, du kannst also Crush Connect und dem Mix beitreten. Die Teilnahme an einem Crush-Event schaltet den aktiven Connect-Weg und bis zu zwei neue Profile pro Tag frei, sobald die übrigen Schritte abgeschlossen sind.",
        "Un coach Crush a parlé avec vous et a approuvé votre profil : vous pouvez donc rejoindre Crush Connect et le Mix. La participation à un événement Crush débloque le parcours Connect actif et jusqu’à deux nouveaux profils par jour, une fois les autres étapes terminées.",
    ),
    (
        "A coach verified you on a call and your card is visible to eligible members. You can receive requests and be considered for private coach curation.",
        "Ein Coach hat dich bei einem Anruf verifiziert, und deine Karte ist für berechtigte Mitglieder sichtbar. Du kannst Anfragen erhalten und für private Coach-Vorschläge berücksichtigt werden.",
        "Un coach a vérifié votre profil lors d’un appel et votre carte est visible pour les membres autorisés. Vous pouvez recevoir des demandes et être présenté dans le cadre de la sélection privée d’un coach.",
    ),
    # --- member: age, Premium coach choice, wizard step 1
    (
        "Crush.lu is for adults only. Your date of birth shows that you are under 18, so your profile cannot be verified.",
        "Crush.lu ist nur für Erwachsene. Laut deinem Geburtsdatum bist du unter 18, deshalb kann dein Profil nicht verifiziert werden.",
        "Crush.lu est réservé aux adultes. D’après votre date de naissance, vous avez moins de 18 ans : votre profil ne peut donc pas être vérifié.",
    ),
    (
        "You cannot choose yourself as your coach.",
        "Du kannst dich nicht selbst als Coach wählen.",
        "Vous ne pouvez pas vous choisir vous-même comme coach.",
    ),
    (
        "Coaches cannot create dating profiles.",
        "Coaches können kein Dating-Profil erstellen.",
        "Les coachs ne peuvent pas créer de profil de rencontre.",
    ),
    (
        "Invalid date format. Please use YYYY-MM-DD",
        "Ungültiges Datumsformat. Bitte verwende JJJJ-MM-TT",
        "Format de date invalide. Veuillez utiliser AAAA-MM-JJ",
    ),
    # --- member: phone verification by WhatsApp (in the catalogue, untranslated)
    (
        "A valid phone number is required",
        "Eine gültige Telefonnummer ist erforderlich",
        "Un numéro de téléphone valide est requis",
    ),
    (
        "WhatsApp verification is currently unavailable.",
        "Die Verifizierung per WhatsApp ist derzeit nicht verfügbar.",
        "La vérification par WhatsApp est actuellement indisponible.",
    ),
    (
        "This number isn't on WhatsApp. Try SMS verification instead.",
        "Diese Nummer ist nicht bei WhatsApp. Versuche stattdessen die Verifizierung per SMS.",
        "Ce numéro n’est pas sur WhatsApp. Essayez plutôt la vérification par SMS.",
    ),
    (
        "Could not send the WhatsApp code. Please try again.",
        "Der WhatsApp-Code konnte nicht gesendet werden. Bitte versuche es erneut.",
        "Impossible d’envoyer le code WhatsApp. Veuillez réessayer.",
    ),
    (
        "Verification code sent to your WhatsApp.",
        "Verifizierungscode an dein WhatsApp gesendet.",
        "Code de vérification envoyé sur votre WhatsApp.",
    ),
    ("Code is required", "Der Code ist erforderlich", "Le code est requis"),
    (
        "Your code has expired. Please request a new one.",
        "Dein Code ist abgelaufen. Bitte fordere einen neuen an.",
        "Votre code a expiré. Veuillez en demander un nouveau.",
    ),
    (
        "Incorrect code. Please try again.",
        "Falscher Code. Bitte versuche es erneut.",
        "Code incorrect. Veuillez réessayer.",
    ),
    # --- member: LuxID connected (in the catalogue with a fuzzy guess)
    (
        "Your LuxID is now connected — you can join Crush Connect.",
        "Deine LuxID ist jetzt verbunden – du kannst Crush Connect beitreten.",
        "Votre LuxID est maintenant connecté — vous pouvez rejoindre Crush Connect.",
    ),
    # --- coach: who may verify whom
    (
        "This member's date of birth says they are under 18. Crush.lu is for adults only: do not verify them, and tell an administrator.",
        "Laut Geburtsdatum ist dieses Mitglied unter 18. Crush.lu ist nur für Erwachsene: Verifiziere das Mitglied nicht und informiere einen Administrator.",
        "D’après sa date de naissance, ce membre a moins de 18 ans. Crush.lu est réservé aux adultes : ne le vérifie pas et préviens un administrateur.",
    ),
    (
        "This member was rejected. Only a coach who sees them at an event, or an administrator, can approve them again.",
        "Dieses Mitglied wurde abgelehnt. Nur ein Coach, der das Mitglied bei einem Event sieht, oder ein Administrator kann es wieder freigeben.",
        "Ce membre a été rejeté. Seul un coach qui le voit lors d’un événement, ou un administrateur, peut l’approuver de nouveau.",
    ),
    (
        "A coach cannot review their own profile.",
        "Ein Coach kann sein eigenes Profil nicht prüfen.",
        "Un coach ne peut pas examiner son propre profil.",
    ),
    (
        "This review is closed.",
        "Diese Prüfung ist abgeschlossen.",
        "Cet examen est clôturé.",
    ),
    # --- coach: the call queue and the call page
    (
        "They become yours for up to three weeks: other coaches see you are on it, and you get the contact tools to arrange the call. If you verify them, you become their coach.",
        "Das Mitglied gehört dann bis zu drei Wochen dir: Andere Coaches sehen, dass du dich kümmerst, und du bekommst die Kontaktwerkzeuge für den Anruf. Wenn du es verifizierst, wirst du sein Coach.",
        "Ce membre devient le tien pendant trois semaines au plus : les autres coachs voient que tu t’en occupes, et tu obtiens les outils de contact pour organiser l’appel. Si tu le vérifies, tu deviens son coach.",
    ),
    (
        "Pick someone else from the call queue. You can take this member over after a week without contact, or three weeks after their coach took them, unless a call time is proposed or booked.",
        "Wähle jemand anderen aus der Anrufliste. Du kannst dieses Mitglied nach einer Woche ohne Kontakt übernehmen oder drei Wochen, nachdem sein Coach es übernommen hat, außer ein Anruftermin ist vorgeschlagen oder gebucht.",
        "Choisis quelqu’un d’autre dans la file d’appels. Tu pourras reprendre ce membre après une semaine sans contact, ou trois semaines après sa prise en charge par son coach, sauf si un créneau d’appel est proposé ou réservé.",
    ),
    (
        "%(name)s is presenting to this member right now.",
        "%(name)s zeigt diesem Mitglied gerade eine Live-Vorstellung.",
        "%(name)s est en pleine présentation en direct avec ce membre.",
    ),
    # --- coach: the review page (the last one was in the catalogue, empty)
    (
        "This member was already verified by another path. The review was saved without changing their verification.",
        "Dieses Mitglied wurde bereits auf einem anderen Weg verifiziert. Die Prüfung wurde gespeichert, ohne die Verifizierung zu ändern.",
        "Ce membre a déjà été vérifié par une autre voie. L’examen a été enregistré sans modifier sa vérification.",
    ),
    (
        "This member was already verified by another path. The rejection review was saved without de-verifying them.",
        "Dieses Mitglied wurde bereits auf einem anderen Weg verifiziert. Die Ablehnung wurde gespeichert, ohne die Verifizierung aufzuheben.",
        "Ce membre a déjà été vérifié par une autre voie. Le rejet a été enregistré sans annuler sa vérification.",
    ),
    (
        "This member was already verified by another path. The revision review was saved without de-verifying them.",
        "Dieses Mitglied wurde bereits auf einem anderen Weg verifiziert. Die Überarbeitungsanfrage wurde gespeichert, ohne die Verifizierung aufzuheben.",
        "Ce membre a déjà été vérifié par une autre voie. La demande de révision a été enregistrée sans annuler sa vérification.",
    ),
    (
        "This submission was closed out — the member now verifies their identity self-serve. It can no longer be reviewed.",
        "Diese Einreichung wurde geschlossen – das Mitglied verifiziert seine Identität jetzt selbst. Sie kann nicht mehr geprüft werden.",
        "Cette soumission a été clôturée — le membre vérifie désormais son identité lui-même. Elle ne peut plus être examinée.",
    ),
    # --- coach: the door
    (
        "Door verification is only open within %(hours)s hours of the event. Use the member's page in the coach panel instead.",
        "Die Verifizierung am Einlass ist nur innerhalb von %(hours)s Stunden vor und nach dem Event möglich. Nutze stattdessen die Seite des Mitglieds im Coach-Panel.",
        "La vérification à l’entrée n’est possible que dans les %(hours)s heures autour de l’événement. Utilise plutôt la page du membre dans le panel coach.",
    ),
    (
        "This account is blocked. Do not check this person in, and tell an administrator.",
        "Dieses Konto ist gesperrt. Checke diese Person nicht ein und informiere einen Administrator.",
        "Ce compte est bloqué. N’enregistre pas cette personne et préviens un administrateur.",
    ),
    (
        "Authentication required.",
        "Anmeldung erforderlich.",
        "Authentification requise.",
    ),
    (
        "Only confirmed or checked-in attendees can have their verification rejected.",
        "Die Verifizierung kann nur bei bestätigten oder eingecheckten Teilnehmern abgelehnt werden.",
        "Seule la vérification de participants confirmés ou enregistrés peut être rejetée.",
    ),
    (
        "This verification has already been rejected.",
        "Diese Verifizierung wurde bereits abgelehnt.",
        "Cette vérification a déjà été rejetée.",
    ),
    (
        "Verification rejected for %(name)s (photo mismatch).",
        "Verifizierung für %(name)s abgelehnt (Foto stimmt nicht überein).",
        "Vérification rejetée pour %(name)s (la photo ne correspond pas).",
    ),
    ("Photo mismatch", "Foto passt nicht", "Photo non conforme"),
    (
        "Reject verification for this attendee? Their profile will be marked unverified due to photo mismatch.",
        "Verifizierung für diese Person ablehnen? Ihr Profil wird als nicht verifiziert markiert, weil das Foto nicht übereinstimmt.",
        "Rejeter la vérification de cette personne ? Son profil sera marqué comme non vérifié, car la photo ne correspond pas.",
    ),
    (
        "Could not reject verification",
        "Verifizierung konnte nicht abgelehnt werden",
        "Impossible de rejeter la vérification",
    ),
    ("Undo check-in", "Check-in rückgängig machen", "Annuler l’enregistrement"),
    ("Print", "Drucken", "Imprimer"),
    ("Reprint Ticket", "Ticket erneut drucken", "Réimprimer le billet"),
    ("Test Bon", "Test-Bon", "Bon de test"),
    ("Printer: ON", "Drucker: AN", "Imprimante : ON"),
    ("Printer: OFF", "Drucker: AUS", "Imprimante : OFF"),
    (
        "Thermal printer active (RawBT)",
        "Thermodrucker aktiv (RawBT)",
        "Imprimante thermique active (RawBT)",
    ),
    (
        "Thermal printer disabled",
        "Thermodrucker deaktiviert",
        "Imprimante thermique désactivée",
    ),
]

PLACEHOLDER = re.compile(r"%\(\w+\)s")


def _block(msgid, msgstr):
    return f'msgid "{polib.escape(msgid)}"\nmsgstr "{polib.escape(msgstr)}"'


def _rewritten(lines, entry, msgstr):
    """The entry's lines with the fuzzy mark gone and ``msgstr`` filled in.

    Returns ``(first, last, new_lines)``: the block is the run of non-blank
    lines around ``entry.linenum``. Reference comments and the ``msgid``
    lines are kept exactly as they are.
    """
    first = entry.linenum - 1
    while first > 0 and lines[first - 1].strip():
        first -= 1
    last = entry.linenum - 1
    while last + 1 < len(lines) and lines[last + 1].strip():
        last += 1
    kept = []
    for line in lines[first : last + 1]:
        if line.startswith("#|"):
            continue  # the string the fuzzy guess was copied from
        if line.startswith("#,"):
            flags = [f.strip() for f in line[2:].split(",") if f.strip() != "fuzzy"]
            if flags:
                kept.append("#, " + ", ".join(flags))
            continue
        if line.startswith("msgstr"):
            break
        kept.append(line)
    kept.append(f'msgstr "{polib.escape(msgstr)}"')
    return first, last, kept


def _update(path, index):
    source = path.read_text(encoding="utf-8")
    po = polib.pofile(str(path))
    lines = source.split("\n")
    additions, rewrites, kept_existing = [], [], 0
    for row in STRINGS:
        msgid, msgstr = row[0], row[index]
        if set(PLACEHOLDER.findall(msgid)) != set(PLACEHOLDER.findall(msgstr)):
            raise SystemExit(f"placeholders differ: {msgid!r} / {msgstr!r}")
        entry = po.find(msgid)
        if entry is None:
            additions.append(_block(msgid, msgstr))
        elif not entry.msgstr or "fuzzy" in entry.flags:
            rewrites.append(_rewritten(lines, entry, msgstr))
        else:
            kept_existing += 1
    # Bottom-up, so the line numbers of the blocks still to do stay valid.
    for first, last, new_lines in sorted(rewrites, reverse=True):
        lines[first : last + 1] = new_lines
    result = "\n".join(lines)
    if additions:
        result = result.rstrip() + "\n\n" + "\n\n".join(additions) + "\n"
    if result != source:
        path.write_text(result, encoding="utf-8", newline="\n")
    return len(additions), len(rewrites), kept_existing


def _verify(path, index):
    """Every string is in the catalogue once, translated, and not fuzzy."""
    po = polib.pofile(str(path))
    problems = []
    for row in STRINGS:
        found = [e for e in po if e.msgid == row[0] and not e.obsolete]
        if len(found) != 1:
            problems.append(f"{len(found)} entries for {row[0][:60]!r}")
        elif not found[0].msgstr or "fuzzy" in found[0].flags:
            problems.append(f"still untranslated: {row[0][:60]!r}")
    return problems


def main():
    root = Path(__file__).resolve().parents[2]
    failed = False
    for language, index in (("de", 1), ("fr", 2)):
        path = root / "crush_lu" / "locale" / language / "LC_MESSAGES" / "django.po"
        added, rewritten, kept = _update(path, index)
        print(
            f"{language}: {added} added, {rewritten} filled in, "
            f"{kept} already translated, of {len(STRINGS)}"
        )
        for problem in _verify(path, index):
            failed = True
            print(f"  {language}: {problem}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
