"""What each setting can be (app/api/setting_rules.py, #552)."""

import re
from pathlib import Path

import pytest

from app.api.setting_rules import RULES, SettingError, checked
from app.api.system import DEFAULT_SETTINGS, PERSONAL_SETTINGS

JS = Path(__file__).resolve().parent.parent / "app" / "web" / "static" / "js"


def test_every_setting_has_a_rule_and_its_default_passes(client):
    assert set(RULES) == set(DEFAULT_SETTINGS) >= PERSONAL_SETTINGS
    default = dict(DEFAULT_SETTINGS, home_layout={"order": [], "hidden": []})
    assert checked(DEFAULT_SETTINGS) == default


@pytest.mark.parametrize("key", list(DEFAULT_SETTINGS))
def test_a_wrong_value_is_refused_and_named(client, key):
    before = client.get("/api/settings").json()
    odd = [None, "no such value", -7, [7]]
    if key != "home_layout":  # an object is what that one is
        odd.append({"a": 1})
    for bad in odd:
        # one that's fine with it isn't saved either
        body = {"theme": "light", "title_language": "native", key: bad}
        r = client.put("/api/settings", json=body)
        assert r.status_code == 400, (key, bad)
        named = {
            "reader_autohide": "Hide controls after",
            "home_layout": "Home page rows",
            "metadata_order": "Metadata sources' order",
            "reader_keys": "Keyboard shortcuts",
            "search_replace": "Replace before searching",
        }.get(key, key)
        assert r.json()["detail"].startswith(named + ":")
    assert client.get("/api/settings").json() == before


def test_numbers_and_switches():
    assert checked({"preload": "8", "grid_columns": 6.0, "card_width": "auto"}) == {
        "preload": 8,
        "grid_columns": 6,
        "card_width": "auto",
    }
    assert type(checked({"grid_columns": 6.0})["grid_columns"]) is int
    assert checked({"match_threshold": 0}) == {"match_threshold": 0}
    # true isn't 1, nor "true" true; a number nobody can write isn't one
    for bad in (
        {"reader_scroll_speed": True},
        {"auto_match": 1},
        {"auto_match": "true"},
        {"match_threshold": 101},
        {"match_threshold": 90.5},
        {"match_threshold": float("nan")},
        {"shelf_eye": float("inf")},
        {"preload": 10**400},
        {"overlay_opacity": False},
    ):
        with pytest.raises(SettingError):
            checked(bad)


def test_the_choices_settings_offers_can_be_saved():
    """Every choice of a dropdown in Settings (SETTING_ROWS in settings-parts.js) passes, as save() sends it."""
    rows = (JS / "settings-parts.js").read_text(encoding="utf-8")
    rows = rows[rows.index("const SETTING_ROWS = {") : rows.index("const PERSONAL_PAGES")]
    seen = 0
    for row in re.split(r"\{ key: ", rows)[1:]:
        key = row[1 : row.index('"', 1)]
        m = re.search(r"options: \[(\[.*)", row)
        for value in re.findall(r'\["([\w-]+)", ', m[1]) if m else []:
            assert checked({key: int(value) if value.isdigit() else value}), (key, value)
            seen += 1
    assert seen > 60
    common = (JS / "common.js").read_text(encoding="utf-8")
    lists = {
        "library_page_size": "PAGE_SIZES",
        "grid_columns": "GRID_COLUMNS",
        "card_width": "CARD_WIDTHS",
        "reader_autohide": "AUTOHIDE_STEPS",
    }
    for key, name in lists.items():
        m = re.search(rf"const {name} = \[([^\]]+)\]", common)
        assert m is not None
        for n in m[1].split(","):
            checked({key: float(n)})
