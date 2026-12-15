"""Stock photos for menu items: names map to files that really ship.

Production serves static files through a manifest, so a path to a missing
file fails the whole menu page. These tests keep MenuItem's word list and
the files in power_up/static/atmos/stock/items/ in step.
"""

from pathlib import Path

import pytest

from power_up.atmos.models import MenuItem

STATIC_ROOT = Path(__file__).resolve().parents[2] / "static"


def test_every_listed_photo_file_exists():
    keys = {key for key, _words in MenuItem._STOCK_PHOTO_WORDS}
    missing = [
        key for key in keys if not (STATIC_ROOT / f"atmos/stock/items/{key}.webp").is_file()
    ]
    assert missing == []


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Negroni", "negroni"),
        ("Espresso Martini", "espresso-martini"),
        ("Pilsner, 33cl", "draught-beer"),
        ("Alcohol-Free Lager (0%)", "lager"),
        ("Wheat Beer, 50cl", "wheat-beer"),
        ("Rosé, glass", "rose"),
        ("House Red, glass", "red-wine"),
        ("Crémant, glass", "sparkling"),
        ("Velvet Fizz (0%)", "berry-fizz"),
        ("Croquettes (3 pcs)", "croquettes"),
        ("Chips & Dip", "chips-dip"),
    ],
)
def test_names_pick_the_matching_photo(name, expected):
    assert MenuItem(name=name).stock_photo_path == f"atmos/stock/items/{expected}.webp"


@pytest.mark.parametrize("name", ["Tonic Water", "Bread basket", "Sunset Special", "Redbull"])
def test_unmatched_names_get_no_photo(name):
    # Whole words only: "Redbull" must not pick the red wine photo.
    assert MenuItem(name=name).stock_photo_path == ""
