"""Add the DE/FR strings of "leaving never bans, staff decisions stay" (D7).

Verification review of 2026-12-13, finding M15: the page a member lands on
after deleting their profile, the way back, the notices on the deletion
pages, the public "Data deletion" page and the privacy policy lines about the
fingerprints kept for members the team had suspended or not approved.

Member copy: DE "du", FR "vous". The privacy policy speaks to the reader as
"Sie" in German, like the rest of that page.

Missing entries are appended as text at the end of the catalogue
(``polib.save()`` would rewrap all of it); an entry that is there but empty
or fuzzy is rewritten in place. An entry that already carries a real
translation is left alone.

Run: python scripts/i18n/add_return_after_deletion_translations.py
     python scripts/build_assets.py --no-npm
"""

import re
import sys
from pathlib import Path

import polib

# (msgid / EN, DE, FR)
STRINGS = [
    # --- the page after a member deleted their own profile
    (
        "You left Crush.lu",
        "Du hast Crush.lu verlassen",
        "Vous avez quitté Crush.lu",
    ),
    (
        "You deleted your Crush.lu profile. Your profile, your photos and your event history are gone. Your login account still exists.",
        "Du hast dein Crush.lu-Profil gelöscht. Dein Profil, deine Fotos und deine Event-Historie sind gelöscht. Dein Login-Konto besteht weiterhin.",
        "Vous avez supprimé votre profil Crush.lu. Votre profil, vos photos et votre historique d’événements ont été supprimés. Votre compte de connexion existe toujours.",
    ),
    (
        "Want to come back?",
        "Möchtest du zurückkommen?",
        "Envie de revenir ?",
    ),
    (
        "You are welcome back at any time. You start again with a new profile, and it has to be verified again.",
        "Du kannst jederzeit zurückkommen. Du beginnst mit einem neuen Profil, das erneut verifiziert werden muss.",
        "Vous pouvez revenir quand vous le souhaitez. Vous recommencez avec un nouveau profil, qui devra être vérifié à nouveau.",
    ),
    (
        "Our team did not approve your earlier profile. That decision still applies if you come back.",
        "Unser Team hat dein früheres Profil nicht genehmigt. Diese Entscheidung gilt weiterhin, wenn du zurückkommst.",
        "Notre équipe n’a pas approuvé votre profil précédent. Cette décision reste valable si vous revenez.",
    ),
    (
        "Come back to Crush.lu",
        "Zu Crush.lu zurückkehren",
        "Revenir sur Crush.lu",
    ),
    (
        "Delete my login account too",
        "Auch mein Login-Konto löschen",
        "Supprimer aussi mon compte de connexion",
    ),
    (
        "Welcome back! Your earlier profile was deleted, so you start again with a new one.",
        "Willkommen zurück! Dein früheres Profil wurde gelöscht, du beginnst also mit einem neuen.",
        "Bon retour ! Votre profil précédent a été supprimé, vous recommencez donc avec un nouveau.",
    ),
    # --- a deletion that stopped half-way
    (
        "Your deletion is not finished",
        "Deine Löschung ist noch nicht abgeschlossen",
        "Votre suppression n’est pas terminée",
    ),
    (
        "Part of your Crush.lu data could not be deleted yet. Until the deletion is complete, this account cannot be used for anything else.",
        "Ein Teil deiner Crush.lu-Daten konnte noch nicht gelöscht werden. Bis die Löschung abgeschlossen ist, kann dieses Konto für nichts anderes verwendet werden.",
        "Une partie de vos données Crush.lu n’a pas encore pu être supprimée. Tant que la suppression n’est pas terminée, ce compte ne peut servir à rien d’autre.",
    ),
    (
        "Finish the deletion",
        "Löschung abschließen",
        "Terminer la suppression",
    ),
    # --- an account recognised as a banned member's
    (
        "Our team suspended an earlier account that used the same email address, phone number or LuxID. That decision also applies to this account.",
        "Unser Team hat ein früheres Konto gesperrt, das dieselbe E-Mail-Adresse, Telefonnummer oder LuxID verwendet hat. Diese Entscheidung gilt auch für dieses Konto.",
        "Notre équipe a suspendu un compte précédent qui utilisait la même adresse e-mail, le même numéro de téléphone ou le même LuxID. Cette décision s’applique aussi à ce compte.",
    ),
    (
        "Download or delete my data",
        "Meine Daten herunterladen oder löschen",
        "Télécharger ou supprimer mes données",
    ),
    # --- the deletion pages
    (
        "Your Crush.lu profile and its data have been permanently deleted.",
        "Dein Crush.lu-Profil und seine Daten wurden endgültig gelöscht.",
        "Votre profil Crush.lu et ses données ont été définitivement supprimés.",
    ),
    (
        "Does not ban you: you can come back later and start again with a new, unverified profile",
        "Sperrt dich nicht: Du kannst später zurückkommen und mit einem neuen, nicht verifizierten Profil neu beginnen",
        "Ne vous bannit pas : vous pourrez revenir plus tard et recommencer avec un nouveau profil, non vérifié",
    ),
    (
        "Are you absolutely sure? Your profile and its data cannot be restored.",
        "Bist du absolut sicher? Dein Profil und seine Daten können nicht wiederhergestellt werden.",
        "Êtes-vous absolument sûr(e) ? Votre profil et ses données ne pourront pas être restaurés.",
    ),
    (
        "Are you sure? Your profile and its data cannot be restored.",
        "Bist du sicher? Dein Profil und seine Daten können nicht wiederhergestellt werden.",
        "Êtes-vous sûr(e) ? Votre profil et ses données ne pourront pas être restaurés.",
    ),
    (
        "Warning: This cannot be undone.",
        "Warnung: Dies kann nicht rückgängig gemacht werden.",
        "Attention : cette action est irréversible.",
    ),
    (
        "You can come back later, and start again with a new, unverified profile.",
        "Du kannst später zurückkommen und mit einem neuen, nicht verifizierten Profil neu beginnen.",
        "Vous pourrez revenir plus tard et recommencer avec un nouveau profil, non vérifié.",
    ),
    (
        "Our team suspended your account or did not approve your profile. That decision stays in place after the deletion: we keep a coded fingerprint of your verified email address, your verified phone number and your LuxID. Nobody can read them back from it. It only lets us recognise them if they are used to sign up again.",
        "Unser Team hat dein Konto gesperrt oder dein Profil nicht genehmigt. Diese Entscheidung bleibt nach der Löschung bestehen: Wir bewahren einen kodierten Fingerabdruck deiner verifizierten E-Mail-Adresse, deiner verifizierten Telefonnummer und deiner LuxID auf. Niemand kann diese Angaben daraus wieder auslesen. Er dient nur dazu, sie wiederzuerkennen, wenn sie für eine erneute Registrierung verwendet werden.",
        "Notre équipe a suspendu votre compte ou n’a pas approuvé votre profil. Cette décision reste en vigueur après la suppression : nous conservons une empreinte codée de votre adresse e-mail vérifiée, de votre numéro de téléphone vérifié et de votre LuxID. Personne ne peut retrouver ces informations à partir de cette empreinte. Elle sert uniquement à les reconnaître si elles sont utilisées pour une nouvelle inscription.",
    ),
    # --- privacy policy (German: "Sie", like the rest of that page)
    (
        "Decisions kept after a deletion: if our team suspended your account or did not approve your profile, and you then delete your profile or your account, we keep that decision together with a coded fingerprint (a keyed hash) of your account, of the email address and the phone number you had verified, and of your LuxID identifier. We cannot read them back from the fingerprint. It is only used to recognise them if they are used to sign up again, so that the decision still applies. Nothing of this kind is kept when a member simply leaves.",
        "Nach einer Löschung aufbewahrte Entscheidungen: Wenn unser Team Ihr Konto gesperrt oder Ihr Profil nicht genehmigt hat und Sie anschließend Ihr Profil oder Ihr Konto löschen, bewahren wir diese Entscheidung zusammen mit einem kodierten Fingerabdruck (einem schlüsselbasierten Hashwert) Ihres Kontos, der von Ihnen verifizierten E-Mail-Adresse und Telefonnummer sowie Ihrer LuxID-Kennung auf. Aus dem Fingerabdruck können wir diese Angaben nicht wieder auslesen. Er dient ausschließlich dazu, sie wiederzuerkennen, wenn sie für eine erneute Registrierung verwendet werden, damit die Entscheidung weiterhin gilt. Wenn ein Mitglied einfach geht, wird nichts dergleichen aufbewahrt.",
        "Décisions conservées après une suppression : si notre équipe a suspendu votre compte ou n’a pas approuvé votre profil et que vous supprimez ensuite votre profil ou votre compte, nous conservons cette décision avec une empreinte codée (un hachage à clé) de votre compte, de l’adresse e-mail et du numéro de téléphone que vous aviez vérifiés, ainsi que de votre identifiant LuxID. Nous ne pouvons pas retrouver ces informations à partir de l’empreinte. Elle sert uniquement à les reconnaître si elles sont utilisées pour une nouvelle inscription, afin que la décision continue de s’appliquer. Rien de tel n’est conservé lorsqu’un membre s’en va simplement.",
    ),
    (
        "Keeping a suspension or a profile refusal in force after a deletion",
        "Aufrechterhaltung einer Sperre oder einer Profilablehnung nach einer Löschung",
        "Maintien d’une suspension ou d’un refus de profil après une suppression",
    ),
    (
        "Coded fingerprints of the account, verified email address, verified phone number and LuxID identifier",
        "Kodierte Fingerabdrücke des Kontos, der verifizierten E-Mail-Adresse, der verifizierten Telefonnummer und der LuxID-Kennung",
        "Empreintes codées du compte, de l’adresse e-mail vérifiée, du numéro de téléphone vérifié et de l’identifiant LuxID",
    ),
    (
        "Coded fingerprints kept after a suspended or refused member deletes",
        "Kodierte Fingerabdrücke, die nach der Löschung durch ein gesperrtes oder abgelehntes Mitglied aufbewahrt werden",
        "Empreintes codées conservées après la suppression par un membre suspendu ou refusé",
    ),
    (
        "3 years after the deletion",
        "3 Jahre nach der Löschung",
        "3 ans après la suppression",
    ),
    # --- the public "Data deletion" page (what is kept, coming back)
    (
        "Decisions of Our Team:",
        "Entscheidungen unseres Teams:",
        "Décisions de notre équipe :",
    ),
    (
        "If our team suspended your account or did not approve your profile, we keep that decision for 3 years with a coded fingerprint of your account, your verified email address, your verified phone number and your LuxID identifier, so that it still applies if you sign up again",
        "Wenn unser Team dein Konto gesperrt oder dein Profil nicht genehmigt hat, bewahren wir diese Entscheidung 3 Jahre lang zusammen mit einem kodierten Fingerabdruck deines Kontos, deiner verifizierten E-Mail-Adresse, deiner verifizierten Telefonnummer und deiner LuxID-Kennung auf, damit sie weiterhin gilt, wenn du dich erneut registrierst",
        "Si notre équipe a suspendu votre compte ou n’a pas approuvé votre profil, nous conservons cette décision pendant 3 ans avec une empreinte codée de votre compte, de votre adresse e-mail vérifiée, de votre numéro de téléphone vérifié et de votre identifiant LuxID, afin qu’elle continue de s’appliquer si vous vous réinscrivez",
    ),
    (
        "Create a new account (you can use the same email address again)",
        "Ein neues Konto erstellen (du kannst dieselbe E-Mail-Adresse wieder verwenden)",
        "Créer un nouveau compte (vous pouvez réutiliser la même adresse e-mail)",
    ),
    (
        "If our team had suspended your account or had not approved your profile, that decision still applies to a new account.",
        "Wenn unser Team dein Konto gesperrt oder dein Profil nicht genehmigt hatte, gilt diese Entscheidung auch für ein neues Konto.",
        "Si notre équipe avait suspendu votre compte ou n’avait pas approuvé votre profil, cette décision s’applique aussi à un nouveau compte.",
    ),
    # --- the legal pages as version 2.2 (German: "Sie" on these pages)
    (
        "Last Updated: December 13, 2026",
        "Zuletzt aktualisiert: 13. Dezember 2026",
        "Dernière mise à jour : 13 décembre 2026",
    ),
    (
        "Version 2.2",
        "Version 2.2",
        "Version 2.2",
    ),
    (
        "This Privacy Policy applies to Version 2.2 of our terms. Your consent records reference this version number for traceability.",
        "Diese Datenschutzrichtlinie gilt für Version 2.2 unserer Bedingungen. Ihre Einwilligungsdatensätze referenzieren diese Versionsnummer zur Nachverfolgbarkeit.",
        "Cette politique de confidentialité s'applique à la version 2.2 de nos conditions. Vos enregistrements de consentement font référence à ce numéro de version pour la traçabilité.",
    ),
    (
        "Each consent is recorded with your IP address, timestamp, and the version of these Terms you accepted. This version is 2.2.",
        "Jede Einwilligung wird mit Ihrer IP-Adresse, einem Zeitstempel und der Version dieser Nutzungsbedingungen, die Sie akzeptiert haben, aufgezeichnet. Diese Version ist 2.2.",
        "Chaque consentement est enregistré avec votre adresse IP, un horodatage et la version de ces conditions que vous avez acceptée. Cette version est la 2.2.",
    ),
    # --- crush-admin (shown in English there; translated for completeness)
    (
        "Shut out of Crush.lu: banned by the team, or the member deleted their own profile (see the reason)",
        "Von Crush.lu ausgeschlossen: vom Team gesperrt, oder das Mitglied hat sein eigenes Profil gelöscht (siehe Grund)",
        "Exclu de Crush.lu : banni par l’équipe, ou le membre a supprimé son propre profil (voir le motif)",
    ),
    (
        "Returned after a ban",
        "Nach einer Sperre zurückgekehrt",
        "Revenu après un bannissement",
    ),
    (
        "Banned by the team",
        "Vom Team gesperrt",
        "Banni par l’équipe",
    ),
    (
        "Profile rejected by the team",
        "Profil vom Team abgelehnt",
        "Profil refusé par l’équipe",
    ),
    (
        "Return block",
        "Rückkehrsperre",
        "Blocage au retour",
    ),
    (
        "Return blocks",
        "Rückkehrsperren",
        "Blocages au retour",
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
