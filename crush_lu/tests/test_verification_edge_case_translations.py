"""The verification texts reach German and French readers translated.

Verification review of 2026-12-13, finding L24. Several strings of the
verification flows were in the catalogues with an empty or a fuzzy
``msgstr``, which gettext ignores: the WhatsApp code messages, the door's
"photo mismatch" texts and a few review-page notices were shown in English
on /de/ and /fr/. This guards them, and the strings the fixes added, against
going back to English.

The list lives in ``scripts/i18n/add_verification_edge_case_translations.py``.
"""

import importlib.util
from pathlib import Path

import polib
import pytest
from django.utils import translation
from django.utils.translation import gettext

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "i18n" / "add_verification_edge_case_translations.py"
LANGUAGES = (("de", 1), ("fr", 2))


def _strings():
    spec = importlib.util.spec_from_file_location("_verification_i18n", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.STRINGS


@pytest.mark.parametrize("language,index", LANGUAGES)
def test_every_string_is_translated_in_the_catalogue(language, index):
    catalogue = polib.pofile(
        str(REPO_ROOT / "crush_lu" / "locale" / language / "LC_MESSAGES" / "django.po")
    )
    problems = []
    for row in _strings():
        entries = [e for e in catalogue if e.msgid == row[0] and not e.obsolete]
        if len(entries) != 1:
            problems.append(f"{len(entries)} entries: {row[0]!r}")
        elif "fuzzy" in entries[0].flags or entries[0].msgstr != row[index]:
            problems.append(f"not translated as listed: {row[0]!r}")
    assert (
        problems == []
    ), f"[{language}] run scripts/i18n/add_verification_edge_case_translations.py"


@pytest.mark.parametrize("language,index", LANGUAGES)
def test_the_compiled_catalogue_serves_them(language, index):
    """A .po edited without rebuilding the .mo would still show English."""
    with translation.override(language):
        english = [row[0] for row in _strings() if gettext(row[0]) != row[index]]
    assert (
        english == []
    ), f"[{language}] rebuild with: python scripts/build_assets.py --no-npm"


@pytest.mark.parametrize("language,index", LANGUAGES)
def test_placeholders_survive_translation(language, index):
    import re

    placeholder = re.compile(r"%\(\w+\)s")
    for row in _strings():
        assert set(placeholder.findall(row[0])) == set(
            placeholder.findall(row[index])
        ), row[0]


def test_french_keeps_the_register_of_each_audience():
    """Member copy says "vous", coach copy says "tu" (STYLE: coach register)."""
    by_msgid = {row[0]: row[2] for row in _strings()}
    member = by_msgid["Your code has expired. Please request a new one."]
    coach = by_msgid[
        "This account is blocked. Do not check this person in, and tell an "
        "administrator."
    ]
    assert "Votre" in member and "Veuillez" in member
    assert "préviens" in coach and "Veuillez" not in coach
