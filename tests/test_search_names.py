"""What a folder name is searched as: the owner's replacements (app/metadata/names.py)."""

import time

import pytest

from app.db import SessionLocal
from app.metadata import names, service
from app.models import Series
from tests.test_metadata import hana, mock_http  # noqa: F401 - fixtures

URL = "/api/metadata/search-name"


def rule(find, replace="", regex=False):
    return {"find": find, "replace": replace, "regex": regex}


@pytest.fixture
def saved(client):
    def save(*rules):
        return client.put("/api/settings", json={"search_replace": list(rules)})

    yield save
    save()


@pytest.mark.parametrize(
    ("name", "rules", "query", "year"),
    [
        ("Hana_to_Akuma_(2007)", [], "Hana to Akuma", 2007),  # without any rule too
        ("Hana.to.Akuma", [rule(".", " ")], "Hana to Akuma", None),  # not a regular expression
        ("Hana to Akuma COMPLETE", [rule(" complete")], "Hana to Akuma", None),  # capitals don't matter
        ("Hana to Akuma v01-v10", [rule(r"\s*v\d+-v\d+$", "", True)], "Hana to Akuma", None),
        ("Akuma, Hana to", [rule(r"^(.+), (.+)$", r"\2 \1", True)], "Hana to Akuma", None),
        ("a", [rule("a", "b"), rule("b", "c")], "c", None),  # one after the other
        ("x", [rule("x", r"\1")], r"\1", None),  # plain text stays plain
        ("Hana【2007】", [rule("【", "("), rule("】", ")")], "Hana", 2007),  # before the cleaning
        ("Hana", [rule("hana")], "Hana", None),  # nothing would be left
        ("[Oshi no Ko]", [], "Oshi no Ko", None),
        ("[Oshi_no_Ko] (2020) (Digital)", [], "Oshi no Ko", 2020),  # cleaned as any other name
        ("[]", [], "[]", None),
    ],
)
def test_search_name(client, name, rules, query, year):
    assert client.post(URL, json={"name": name, "rules": rules}).json() == {"query": query, "year": year}


@pytest.mark.parametrize(
    "bad",
    [
        rule(""),
        rule("(", "", True),
        rule("a", r"\1", True),  # there's no such group
        rule("a", r"\q", True),
        rule("(a+)+$", "", True),
        rule("(?:a|ab)*c", "", True),
        rule("(a{1,99}b?)*", "", True),
        rule("(a{1,20}){1,20}b", "", True),
        rule("((a{0,20}){0,20}){0,20}b", "", True),
        rule(".*.*.*.*.*x", "", True),  # not inside each other, but too many
        rule("a?" * 40 + "x", "", True),
        rule("(?=.*(?=.*(?=.*(?=.*x))))", "", True),
        rule("(?:){1000000000}", "", True),
        rule("x" * 201),
        {"find": "a", "replace": 5},
        "a",
    ],
)
def test_what_cannot_be_used(client, saved, bad):
    assert saved(bad).status_code == 400
    assert client.post(URL, json={"name": "a", "rules": [bad]}).status_code == 400
    assert client.get("/api/settings").json()["search_replace"] == []


@pytest.mark.parametrize(
    ("bad", "says"),
    [
        (rule("[_]", r"\s", True), r"“\s” can't be used in Replace with: bad escape \s"),
        (rule("a", r"\1", True), r"“\1” can't be used in Replace with: invalid group reference 1"),
        (rule("(", r"\s", True), "“(” isn't a valid regular expression"),
    ],
)
def test_the_message_names_the_wrong_box(client, bad, says):
    assert client.post(URL, json={"name": "a", "rules": [bad]}).json()["detail"].startswith(says)


def test_ordinary_patterns_can_be_used():
    fine = [
        r"^(.+?)\s*-\s*(.+)$",
        r"(?:vol|ch)\.? ?\d+",
        r"[._]+",
        r"(\d{4})",
        r"(foo|bar)?$",
        r"(?<=a)b*",
        r"\bv\d{1,3}\b",
        r"\s*[\[(].*?[\])]\s*",
        r"(?:\s*v\d{1,3}(?:-v?\d{1,3})?)?$",
        r"^(?:the|an?) ",
        r"(ab){2}",
        r"(\()?a(?(1)\)|b)",
    ]
    assert [r["find"] for r in names.clean_rules([rule(p, "", True) for p in fine])] == fine


@pytest.mark.parametrize("pattern", ["^.*.*.*.*x", ".*.*.*x", "^(.+?)(.+?)(.+?)(.+?)x", "a?" * 15 + "x"])
def test_the_slowest_that_can_be_used_end(pattern):
    """Also when an earlier line made the name long."""
    rules = names.clean_rules([rule("b", "a" * 200), rule(pattern, "", True)])
    start = time.monotonic()
    assert names.replaced("b" * 10, rules) == "a" * 200
    assert time.monotonic() - start < 20  # about half a second; hours without the limits


def test_searches_use_the_saved_ones(client, saved, monkeypatch):
    sid = hana(client)
    assert client.get(f"/api/series/{sid}").json()["search_name"] == "Hana to Akuma"
    assert saved(rule("Akuma", "Tenshi")).status_code == 200
    assert client.get(f"/api/series/{sid}").json()["search_name"] == "Hana to Tenshi"

    asked = []
    for p in service.plugins.providers():
        monkeypatch.setattr(p, "search", lambda ctx, query, year=None: asked.append(query) or [])
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        s.match_status = "unmatched"
        assert service.auto_match(db, s) is False
        assert s.folder_name == "Hana to Akuma"  # only searched as something else
        db.rollback()
    assert asked and set(asked) == {"Hana to Tenshi"}
