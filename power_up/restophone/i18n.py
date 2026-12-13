"""Tablet copy for Restophone table kiosks, per language and per venue theme.

The table kiosk is a single screen shown to guests, so its copy lives in one
small dictionary instead of gettext catalogues. A venue picks its language
(``RestophoneVenue.language``) and its theme (``RestophoneVenue.branding``);
a theme may override a few lines to match the venue's tone of voice.

Placeholders in ``{curly}`` braces are filled in by ``kiosk.js``.
"""

from __future__ import annotations

KIOSK_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "incoming_call": "Incoming Call",
        "ringing": "Ringing",
        "ring_sub_handset": "Pick up the red handset & press the button, or tap Answer",
        "ring_sub_browser": "Tap Answer Call to connect",
        "waiting_for": "Waiting for {label} to pick up...",
        "answer": "Answer Call",
        "not_now": "Not Now",
        "cancel_call": "Cancel Call",
        "connected": "Connected",
        "speak_into_handset": "Speak into the red handset",
        "hangup_hint": "Press the handset button or tap below to hang up",
        "hang_up": "Hang Up",
        "connecting_audio": "Connecting audio...",
        "negotiating_audio": "Negotiating audio...",
        "audio_live": "Live audio connected — speak into the handset",
        "spark_eyebrow": "Send a Spark",
        "spark_heading": "Break the Ice",
        "spark_pick": "Pick a prompt",
        "spark_to": "Send a conversation starter to {label}",
        "cancel": "Cancel",
        "connecting": "Connecting...",
        "checking_handset": "Checking handset...",
        "quiet_on": "Quiet Mode: ON",
        "quiet_off": "Quiet Mode: OFF",
        "host_help": "Host Help",
        "seated_at": "You are seated at",
        "connecting_room": "Connecting to the room...",
        "paused_banner": "Calls are paused right now for a host announcement.",
        "room_title": "Tables in the Room",
        "room_tip": "Lift the red handset or tap Ring Table to say hi",
        "room_paused": "Calls paused by host",
        "room_one": "1 table ready to talk · {total} others in room",
        "room_many": "{count} tables ready to talk · {total} others in room",
        "status_available": "Ready to Talk",
        "status_ringing": "Ringing",
        "status_in_call": "On a Call",
        "status_dnd": "Quiet Mode",
        "status_blocked": "Unavailable",
        "status_offline": "Offline",
        "ring_table": "Ring Table",
        "flirt": "Flirt",
        "mic_required": "Microphone permission required to place calls",
        "mic_error": "Microphone error: {message}",
        "audio_failed": "Audio connection failed — ending call",
        "offer_failed": "WebRTC offer failed",
        "call_failed": "Call failed",
        "ended_by_host": "Call ended by host",
        "call_declined": "Call declined",
        "call_ended": "Call ended",
        "call_back": "Call {label}",
        "icebreaker_sent": "Sent icebreaker to {label}",
        "host_notified": "Host notified — someone will come check in",
        "ring_check": "Host triggered a ring check",
        "room_live": "Room live",
        "reconnecting": "Reconnecting...",
        "handset_ready": "Handset ready",
        "plug_handset": "Plug in red handset",
        "safety_note": "Guest requested host assistance",
        "missed_call": "Missed call from {label}",
        "no_answer": "No answer from {label}",
        "mute_mic": "Mute Mic",
        "unmute_mic": "Mic Muted — Unmute",
        "host_help_confirm": "Tap again to confirm",
        "host_help_sent": "Team notified",
    },
    "fr": {
        "incoming_call": "Appel entrant",
        "ringing": "Ça sonne",
        "ring_sub_handset": "Décrochez le combiné rouge et appuyez sur le bouton, ou touchez Répondre",
        "ring_sub_browser": "Touchez Répondre pour décrocher",
        "waiting_for": "On attend que {label} décroche...",
        "answer": "Répondre",
        "not_now": "Pas maintenant",
        "cancel_call": "Annuler l'appel",
        "connected": "En ligne",
        "speak_into_handset": "Parlez dans le combiné rouge",
        "hangup_hint": "Appuyez sur le bouton du combiné ou touchez ci-dessous pour raccrocher",
        "hang_up": "Raccrocher",
        "connecting_audio": "Connexion audio...",
        "negotiating_audio": "Connexion audio...",
        "audio_live": "C'est parti, parlez dans le combiné",
        "spark_eyebrow": "Envoyer un petit mot",
        "spark_heading": "Brisez la glace",
        "spark_pick": "Choisissez une phrase",
        "spark_to": "Envoyer un petit mot à {label}",
        "cancel": "Annuler",
        "connecting": "Connexion...",
        "checking_handset": "Vérification du combiné...",
        "quiet_on": "Mode calme : ON",
        "quiet_off": "Mode calme : OFF",
        "host_help": "Appeler l'équipe",
        "seated_at": "Vous êtes à la",
        "connecting_room": "Connexion à la salle...",
        "paused_banner": "Les appels sont en pause pour une annonce.",
        "room_title": "Les tables de la salle",
        "room_tip": "Décrochez le combiné rouge ou touchez Appeler pour dire bonjour",
        "room_paused": "Appels en pause",
        "room_one": "1 table prête à papoter · {total} autres dans la salle",
        "room_many": "{count} tables prêtes à papoter · {total} autres dans la salle",
        "status_available": "Dispo",
        "status_ringing": "Ça sonne",
        "status_in_call": "En ligne",
        "status_dnd": "Mode calme",
        "status_blocked": "Indisponible",
        "status_offline": "Hors ligne",
        "ring_table": "Appeler",
        "flirt": "Petit mot",
        "mic_required": "Autorisez le micro pour passer un appel",
        "mic_error": "Erreur micro : {message}",
        "audio_failed": "Connexion audio perdue, fin de l'appel",
        "offer_failed": "L'appel n'a pas pu démarrer",
        "call_failed": "Appel impossible",
        "ended_by_host": "Appel terminé par l'équipe",
        "call_declined": "Appel refusé",
        "call_ended": "Appel terminé",
        "call_back": "Rappeler {label}",
        "icebreaker_sent": "Petit mot envoyé à {label}",
        "host_notified": "L'équipe arrive, on vient vous voir",
        "ring_check": "Test de sonnerie par l'équipe",
        "room_live": "Salle en ligne",
        "reconnecting": "Reconnexion...",
        "handset_ready": "Combiné prêt",
        "plug_handset": "Branchez le combiné rouge",
        "safety_note": "Une table demande l'équipe",
        "missed_call": "Appel manqué de {label}",
        "no_answer": "Pas de réponse de {label}",
        "mute_mic": "Couper micro",
        "unmute_mic": "Micro coupé — Réactiver",
        "host_help_confirm": "Toucher encore pour confirmer",
        "host_help_sent": "Équipe prévenue",
    },
}

# Theme overrides: a few lines rewritten in the venue's own tone of voice.
THEME_STRINGS: dict[str, dict[str, dict[str, str]]] = {
    "mamashelter": {
        "en": {
            "seated_at": "Mama seated you at",
            "room_title": "Who's in the house tonight?",
            "room_tip": "Lift the red handset and say hi. Mama is watching (kindly).",
            "flirt": "Wink",
            "spark_heading": "Mama's little words",
            "host_help": "Call Mama",
            "host_notified": "Mama is on her way",
            "host_help_sent": "Mama notified",
        },
        "fr": {
            "seated_at": "Mama vous a installés à la",
            "room_title": "Qui est là ce soir ?",
            "room_tip": "Décrochez le combiné rouge et dites bonjour. Mama veille (gentiment).",
            "flirt": "Clin d'œil",
            "spark_heading": "Les petits mots de Mama",
            "host_help": "Appeler Mama",
            "host_notified": "Mama arrive",
            "host_help_sent": "Mama prévenue",
        },
    },
}

DEFAULT_SUBTITLES: dict[str, str] = {
    "en": "Pick a table to start a conversation",
    "fr": "Choisissez une table pour lancer la conversation",
}

DEFAULT_ICEBREAKERS: dict[str, list[str]] = {
    "en": [
        "What brought you out tonight?",
        "Coffee, cocktails, or a surprise?",
        "Best hidden spot in Luxembourg?",
        "Two truths and a lie — you go first!",
        "Pick the next song for the room?",
    ],
    "fr": [
        "Qu'est-ce qui vous amène ce soir ?",
        "Café, cocktail ou surprise ?",
        "Votre coin secret à Luxembourg ?",
        "Deux vérités et un mensonge, à vous !",
        "Vous choisissez la prochaine chanson ?",
    ],
}

THEME_ICEBREAKERS: dict[str, dict[str, list[str]]] = {
    "mamashelter": {
        "en": [
            "Mama says hi. Shall we share a pizza?",
            "Your table looks more fun than ours. Explain.",
            "Cocktail, wine or Mama's surprise?",
            "Two truths and a lie, you go first!",
            "Come say hi at the bar?",
        ],
        "fr": [
            "Mama vous fait coucou. On partage une pizza ?",
            "Votre table a l'air plus drôle que la nôtre. Expliquez.",
            "Cocktail, vin ou surprise de Mama ?",
            "Deux vérités et un mensonge, à vous !",
            "On se retrouve au bar ?",
        ],
    },
}


def kiosk_strings(language: str, theme: str = "") -> dict[str, str]:
    """Return the tablet copy for a language, with the theme's overrides applied."""
    lang = language if language in KIOSK_STRINGS else "en"
    strings = dict(KIOSK_STRINGS[lang])
    strings.update(THEME_STRINGS.get(theme, {}).get(lang, {}))
    return strings


def default_icebreakers(language: str, theme: str = "") -> list[str]:
    lang = language if language in DEFAULT_ICEBREAKERS else "en"
    themed = THEME_ICEBREAKERS.get(theme, {}).get(lang)
    return list(themed or DEFAULT_ICEBREAKERS[lang])
