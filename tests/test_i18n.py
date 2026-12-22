"""The app in other languages (issue #263, app/i18n.py): .po files, t() / tn(), the page's language."""

import json
import os
import re
import shutil

import pytest

from app import config, i18n
from app.plugins import web
from tests.conftest import found


@pytest.fixture(autouse=True)
def fresh_catalogs(languages):
    """The tests' small bg, de and ja (tests/conftest.py); catalog() keeps what it made for a second, so each
    test starts afresh."""
    return languages


# --- the files ----------------------------------------------------------------------------------


def test_messages_pot_is_up_to_date():
    """messages.pot has every text the code marks with t() / tn() / N_(): run `python -m app.i18n` after
    adding or changing one."""
    assert i18n.POT.read_text(encoding="utf-8") == i18n.make_pot(), "run: python -m app.i18n"


def test_the_app_itself_is_only_english():
    """The translations are the languages plugin's (Plugin API 94): a .po put here would never be read."""
    assert [p.name for p in i18n.I18N_DIR.iterdir()] == ["messages.pot"]


def test_a_language_plugins_files_are_brought_up_to_date(tmp_path, capsys):
    """python -m app.i18n <folder>: new texts added empty, the translations kept, messages.pot left alone."""
    before = i18n.POT.read_text(encoding="utf-8")
    assert i18n.main(["new", "fr", str(tmp_path)]) == 0
    po = tmp_path / "fr.po"
    assert i18n.main(["new", "fr", str(tmp_path)]) == 1  # there already
    po.write_text(
        'msgid ""\nmsgstr ""\n"Language: fr\\n"\n\nmsgid "Saved"\nmsgstr "Enregistré"\n\nmsgid "Gone"\nmsgstr "x"\n',
        encoding="utf-8",
    )
    assert i18n.main([str(tmp_path)]) == 0
    assert "1 of" in capsys.readouterr().out
    entries = {e["id"]: e["strs"] for e in i18n.parse_po(po.read_text(encoding="utf-8")) if e["id"]}
    assert entries["Saved"] == {0: "Enregistré"} and entries["Settings"] == {0: ""} and "Gone" not in entries
    assert i18n.main([str(tmp_path / "nowhere")]) == 1
    assert i18n.POT.read_text(encoding="utf-8") == before


def test_no_text_is_marked_twice_as_singular_and_plural():
    found = i18n.extract()
    singular = {mid for mid, pl in found if pl is None}
    plural = {mid for mid, pl in found if pl is not None}
    assert not singular & plural


def test_t_is_not_used_as_a_variable_in_the_markup():
    """t() is a global in the page's Alpine expressions; a loop variable called t (x-for="t in tags") would
    hide it inside that loop."""
    bad = re.compile(r"""x-for="\(?\[?\s*(?:\w+\s*,\s*)*t\s*[,)\]]|x-for="t in |\(t\) =>""")
    for folder in (web.TEMPLATES_DIR, web.TEMPLATES_DIR.parent.parent / "plugins" / "builtin"):
        for path in folder.rglob("*.html"):
            assert not bad.search(path.read_text(encoding="utf-8")), path


# --- reading and translating --------------------------------------------------------------------

PO = r"""msgid ""
msgstr ""
"Language: xx\n"
"Plural-Forms: nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2);\n"

#: app/a.html
msgid "Saved"
msgstr "Gespeichert"

msgid "Say \"hi\"\n"
"twice"
msgstr "Sag \"hallo\"\n"
"zweimal"

msgid "{n} book"
msgid_plural "{n} books"
msgstr[0] "{n} kniga"
msgstr[1] "{n} knigi"
msgstr[2] "{n} knig"

msgid "Untranslated"
msgstr ""
"""


def test_reading_a_po_file():
    cat = i18n.Catalog.from_po("xx", PO)
    assert cat.gettext("Saved") == "Gespeichert"
    assert cat.gettext('Say "hi"\ntwice') == 'Sag "hallo"\nzweimal'
    assert cat.gettext("Untranslated") == "Untranslated"  # falls back to English
    assert cat.gettext("Not there") == "Not there"
    assert [cat.ngettext("{n} book", "{n} books", n) for n in (1, 3, 5, 21)] == [
        "{n} kniga",
        "{n} knigi",
        "{n} knig",
        "{n} kniga",
    ]
    assert cat.ngettext("{n} book", "{n} books", 1.5) == "{n} knigi"  # a fraction: the form of 2
    assert cat.ngettext("{n} chapter", "{n} chapters", 2) == "{n} chapters"  # English for a missing one


def test_writing_and_reading_back():
    entries = [('Say "hi"\ntwice', None, ["a.html"], {0: "x"}), ("{n} book", "{n} books", [], {0: "a", 1: "b"})]
    text = i18n.render_po({"Language": "xx"}, entries)
    cat = i18n.Catalog.from_po("xx", text)
    assert cat.messages == {'Say "hi"\ntwice': "x", "{n} book": ["a", "b"]}


def test_a_plural_rule_that_is_not_one_is_refused():
    with pytest.raises(ValueError):
        i18n.Catalog("xx", {}, "nplurals=2; plural=__import__('os');")


def test_placeholders():
    assert i18n.fill("Scanning {done} of {total}", {"done": 3, "total": 9}) == "Scanning 3 of 9"
    assert i18n.fill("{missing} stays", {}) == "{missing} stays"


def test_t_and_tn_in_the_current_language():
    with i18n.using("bg"):
        assert i18n.t("Settings") == "Настройки"
        assert i18n.tn("{n} second", "{n} seconds", 5) == "5 секунди"
        assert i18n.t("A text nobody translated") == "A text nobody translated"
    assert i18n.t("Settings") == "Settings"
    with i18n.using("ja"):
        assert i18n.tn("{n} second", "{n} seconds", 5) == "5 秒"


def test_templates_t_escapes_the_text_and_keeps_markup_values():
    """{{ t(text, name=markup|safe) }}: the translation is escaped, a markup value goes in as it is, any
    other value escaped."""
    tpl = web.templates.from_string("""{{ t('a <b> {x} {y}', x='<code>c</code>'|safe, y='<i>') }}""")
    assert tpl.render() == "a &lt;b&gt; <code>c</code> &lt;i&gt;"
    tpl = web.templates.from_string("""<p title="{{ t("Don't show again") }}">""")
    assert tpl.render() == '<p title="Don&#x27;t show again">'


@pytest.mark.parametrize(
    "header, lang",
    [
        ("bg-BG,bg;q=0.9,en;q=0.8", "bg"),
        ("de-AT", "de"),
        ("fr-FR,ja;q=0.5", "ja"),
        ("fr, de;q=0", "en"),  # q=0: not wanted
        ("en;q=0.5, de;q=0.9", "de"),  # by quality, not order
        ("", "en"),
        (None, "en"),
        ("*", "en"),
    ],
)
def test_language_from_the_browser(header, lang):
    assert i18n.match_language(header) == lang


def test_saved_language_wins_unless_the_app_lacks_it():
    assert i18n.pick_language("ja", "de") == "ja"
    assert i18n.pick_language("auto", "de") == "de"
    assert i18n.pick_language("xx", "de") == "de"


def test_a_plugins_own_file_adds_texts_but_does_not_change_the_apps(tmp_path, monkeypatch):
    po = tmp_path / "bg.po"
    po.write_text(
        'msgid "Hello from a plugin"\nmsgstr "Здравей от добавка"\n\nmsgid "Settings"\nmsgstr "Something else"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(i18n, "plugin_po_files", lambda lang: [po] if lang == "bg" else [])
    cat = i18n.catalog("bg")
    assert cat.gettext("Hello from a plugin") == "Здравей от добавка"
    assert cat.gettext("Settings") == "Настройки"
    # English has no file of its own: a plugin's English texts are its msgids anyway
    assert i18n.catalog("en").gettext("Hello from a plugin") == "Hello from a plugin"


def test_catalogs_are_kept_and_made_again_when_a_file_changes(tmp_path, monkeypatch):
    po = tmp_path / "de.po"
    po.write_text('msgid "Hello from a plugin"\nmsgstr "Hallo"\n', encoding="utf-8")
    monkeypatch.setattr(i18n, "plugin_po_files", lambda lang: [po] if lang == "de" else [])
    first = i18n.catalog("de")
    assert i18n.catalog("de") is first  # t() doesn't make it again for every text
    assert i18n.catalog("en") is i18n.catalog("en")
    po.write_text('msgid "Hello from a plugin"\nmsgstr "Servus"\n', encoding="utf-8")
    os.utime(po, ns=(po.stat().st_atime_ns, po.stat().st_mtime_ns + 10**9))
    monkeypatch.setattr(i18n, "RECHECK_SECONDS", 0)  # (the files are looked at again each second)
    assert i18n.catalog("de").gettext("Hello from a plugin") == "Servus"


def test_a_plugins_broken_file_is_logged_once_and_the_others_still_count(tmp_path, monkeypatch, caplog):
    good, bad = tmp_path / "good.po", tmp_path / "bad.po"
    good.write_text('msgid "Hello from a plugin"\nmsgstr "Hallo"\n', encoding="utf-8")
    bad.write_text('msgid "broken\n', encoding="utf-8")
    monkeypatch.setattr(i18n, "plugin_po_files", lambda lang: [bad, good] if lang == "de" else [])
    monkeypatch.setattr(i18n, "RECHECK_SECONDS", 0)
    with caplog.at_level("ERROR", logger="mangavibe.i18n"):
        for _ in range(5):
            i18n.forget()
            assert i18n.catalog("de").gettext("Hello from a plugin") == "Hallo"
    assert len([r for r in caplog.records if "could not be read" in r.getMessage()]) == 1


# --- language plugins (Plugin API 94): `languages` and i18n/<lang>.po -----------------------------

LANGUAGE_PLUGIN = """from app.plugins import Plugin


class Words(Plugin):
    id = "{id}"
    name = "Words"
    languages = {languages}
"""


@pytest.fixture
def language_plugin(client, monkeypatch):
    """Makes a folder plugin with an i18n/<lang>.po for each text given, and loads it; gone afterwards."""
    monkeypatch.undo()  # the plugins' real files, not the tests' (the languages fixture)
    made = []

    def make(plugin_id, languages, **saved):
        folder = config.DATA_DIR / "plugins" / plugin_id.replace("-", "_")
        (folder / "i18n").mkdir(parents=True)
        made.append(folder)
        (folder / "__init__.py").write_text(LANGUAGE_PLUGIN.format(id=plugin_id, languages=languages), encoding="utf-8")
        for lang, word in saved.items():
            text = f'msgid "Saved"\nmsgstr "{word}"\n' if word else 'msgid "broken\n'
            (folder / "i18n" / f"{lang}.po").write_text(text, encoding="utf-8")
        client.post("/api/plugins/reload")

    yield make
    for folder in made:
        shutil.rmtree(folder)
    client.post("/api/plugins/reload")


def test_a_language_plugin_adds_the_languages_it_names(client, language_plugin):
    assert i18n.languages() == ["en"]
    # it (Italian) isn't in `languages`, there's no file for es, and English is the code itself
    language_plugin("words-test", ["fr", "pt-BR", "es", "en"], fr="Enregistré", pt_BR="Salvo", it="Salvato", en="Kept")
    assert i18n.languages() == ["en", "fr", "pt-BR"]
    assert i18n.catalog("fr").gettext("Saved") == "Enregistré"
    assert i18n.catalog("pt-BR").gettext("Saved") == "Salvo"
    assert client.get("/", headers={"Accept-Language": "fr"}).headers["content-language"] == "fr"
    # switched off, they go with it
    client.put("/api/plugins/words-test", json={"enabled": False})
    assert i18n.languages() == ["en"]
    assert client.get("/", headers={"Accept-Language": "fr"}).headers["content-language"] == "en"
    client.put("/api/plugins/words-test", json={"enabled": True})
    assert i18n.languages() == ["en", "fr", "pt-BR"]


def test_a_language_plugins_words_win_over_another_plugins(language_plugin):
    language_plugin("a-other-test", [], fr="Autre")  # loaded first, but fr isn't its language
    assert "fr" not in i18n.languages()
    language_plugin("words-test", ["fr"], fr="Enregistré")
    assert i18n.catalog("fr").gettext("Saved") == "Enregistré"


def test_a_language_plugins_broken_file_adds_no_language(language_plugin):
    language_plugin("words-test", ["fr", "es"], fr="", es="Guardado")
    assert i18n.languages() == ["en", "es"]


# --- the owner's own translations (#508): translations/<lang>.po in the data folder -------------


@pytest.fixture
def own(tmp_path, monkeypatch):
    """An empty translations folder of the owner's, looked at again on every call."""
    folder = tmp_path / "translations"
    folder.mkdir()
    monkeypatch.setattr(i18n.config, "TRANSLATIONS_DIR", folder)
    monkeypatch.setattr(i18n, "RECHECK_SECONDS", 0)
    i18n.forget()
    return folder


FR = """msgid ""
msgstr ""
"Language: fr\\n"
"Plural-Forms: nplurals=2; plural=(n > 1);\\n"

msgid "Saved"
msgstr "Enregistré"

msgid "{n} series"
msgid_plural "{n} series"
msgstr[0] "{n} série"
msgstr[1] "{n} séries"
"""


def test_an_owners_file_adds_a_language(own):
    assert "fr" not in i18n.languages()
    (own / "fr.po").write_text(FR, encoding="utf-8")
    assert i18n.languages() == ["en", "bg", "de", "fr", "ja"]
    assert i18n.match_language("fr-FR,fr;q=0.9") == "fr"
    assert i18n.pick_language("fr", None) == "fr"
    cat = i18n.catalog("fr")
    assert cat.gettext("Saved") == "Enregistré"
    assert cat.gettext("Settings") == "Settings"  # not translated: English
    assert cat.ngettext("{n} series", "{n} series", 0) == "{n} série"  # its own plural rule: 0 is singular
    # names that aren't languages (the page's <html lang> and the browser's Intl would refuse them)
    for name in ("notes", "de-x", "fr_"):
        (own / f"{name}.po").write_text(FR, encoding="utf-8")
    assert i18n.languages() == ["en", "bg", "de", "fr", "ja"]


def test_an_owners_file_name_is_written_as_a_language_code(own):
    """pt_BR.po is the language pt-BR (the browser's way, and a code Intl takes); DE.po is the app's de, once."""
    (own / "pt_BR.po").write_text('msgid "Saved"\nmsgstr "Salvo"\n', encoding="utf-8")
    (own / "pt-BR.po").write_text('msgid "Saved"\nmsgstr "Other"\n', encoding="utf-8")
    (own / "DE.po").write_text('msgid "Saved"\nmsgstr "Meins"\n', encoding="utf-8")
    assert i18n.languages() == ["en", "bg", "de", "ja", "pt-BR"]
    assert i18n.match_language("pt-BR,pt;q=0.9") == "pt-BR"
    assert i18n.catalog("pt-BR").gettext("Saved") == "Other"  # pt-BR.po sorts before pt_BR.po
    assert i18n.catalog("de").gettext("Saved") == "Meins"
    assert i18n.header_fields(i18n.parse_po(i18n.template("pt_BR")))["Language"] == "pt-BR"


def test_an_owners_words_win_over_the_apps_and_empty_ones_keep_the_apps(own):
    (own / "de.po").write_text(
        'msgid "Saved"\nmsgstr "Abgespeichert"\n\nmsgid "Settings"\nmsgstr ""\n\n'
        'msgid "{n} series"\nmsgid_plural "{n} series"\nmsgstr[0] "{n} Reihe"\nmsgstr[1] "{n} Reihen"\n',
        encoding="utf-8",
    )
    assert i18n.languages().count("de") == 1
    cat = i18n.catalog("de")
    assert cat.gettext("Saved") == "Abgespeichert"
    assert cat.gettext("Settings") == "Einstellungen"  # left empty: the app's
    assert cat.ngettext("{n} series", "{n} series", 3) == "{n} Reihen"


def test_the_apps_plural_rule_wins_and_plurals_that_dont_fit_it_are_left_out(own, languages):
    """bg has two forms; an owner's bg.po with three would give the wrong one, so its plurals are left out."""
    (own / "bg.po").write_text(
        'msgid ""\nmsgstr ""\n"Plural-Forms: nplurals=3; plural=(n==1 ? 0 : n<5 ? 1 : 2);\\n"\n\n'
        'msgid "{n} series"\nmsgid_plural "{n} series"\nmsgstr[0] "a"\nmsgstr[1] "b"\nmsgstr[2] "c"\n\n'
        'msgid "Saved"\nmsgstr "Готово"\n',
        encoding="utf-8",
    )
    app = i18n.Catalog.from_po("bg", languages["bg"].read_text(encoding="utf-8"))
    cat = i18n.catalog("bg")
    assert (cat.nplurals, cat.plural_expr) == (app.nplurals, app.plural_expr)
    assert cat.ngettext("{n} series", "{n} series", 3) == app.ngettext("{n} series", "{n} series", 3)
    assert cat.gettext("Saved") == "Готово"
    # the template fills in what the app uses: the app's plural, not the owner's cut down to two forms
    tpl = i18n.Catalog.from_po("bg", i18n.template("bg"))
    assert tpl.messages["{n} series"] == app.messages["{n} series"]
    assert tpl.gettext("Saved") == "Готово"


def test_an_owners_file_saved_again_and_again_keeps_one_copy(own):
    po = own / "de.po"
    for i in range(5):
        po.write_text(f'msgid "Saved"\nmsgstr "V{i}"\n', encoding="utf-8")
        os.utime(po, ns=(po.stat().st_atime_ns, 10**18 + i * 10**9))
        assert i18n.catalog("de").gettext("Saved") == f"V{i}"
    assert len([k for k in i18n._cache if k[0] == str(po)]) == 1


def test_an_owners_file_wins_over_a_plugins_and_plugins_still_only_fill_gaps(own, tmp_path, monkeypatch):
    plugin = tmp_path / "plugin-de.po"
    plugin.write_text(
        'msgid "Saved"\nmsgstr "Plugin"\n\nmsgid "Settings"\nmsgstr "Plugin"\n\n'
        'msgid "Hello from a plugin"\nmsgstr "Hallo"\n',
        encoding="utf-8",
    )
    (own / "de.po").write_text('msgid "Saved"\nmsgstr "Meins"\n', encoding="utf-8")
    monkeypatch.setattr(i18n, "plugin_po_files", lambda lang: [plugin] if lang in ("de", "fr") else [])
    cat = i18n.catalog("de")
    assert (cat.gettext("Saved"), cat.gettext("Settings"), cat.gettext("Hello from a plugin")) == (
        "Meins",
        "Einstellungen",
        "Hallo",
    )
    # a plugin's file adds no language
    assert "fr" not in i18n.languages()


def test_an_owners_broken_file_is_logged_once_and_left_out(own, caplog):
    (own / "de.po").write_text('msgid "broken\n', encoding="utf-8")
    (own / "fr.po").write_text('msgid "broken\n', encoding="utf-8")
    with caplog.at_level("ERROR", logger="mangavibe.i18n"):
        for _ in range(3):
            i18n.forget()
            assert "fr" not in i18n.languages() and "de" in i18n.languages()
            assert i18n.catalog("de").gettext("Settings") == "Einstellungen"
    logged = [r for r in caplog.records if "could not be read" in r.getMessage()]
    assert len(logged) == 2  # once each


def test_an_owners_file_is_picked_up_and_changes_without_a_restart(own):
    assert i18n.catalog("de").gettext("Saved") == "Gespeichert"
    po = own / "de.po"
    po.write_text('msgid "Saved"\nmsgstr "Eins"\n', encoding="utf-8")
    assert i18n.catalog("de").gettext("Saved") == "Eins"
    po.write_text('msgid "Saved"\nmsgstr "Zwei"\n', encoding="utf-8")
    os.utime(po, ns=(po.stat().st_atime_ns, po.stat().st_mtime_ns + 10**9))
    assert i18n.catalog("de").gettext("Saved") == "Zwei"
    po.unlink()
    assert i18n.catalog("de").gettext("Saved") == "Gespeichert"


def test_template_has_every_text_with_the_translations_filled_in(own, languages):
    pot = i18n.parse_po(i18n.POT.read_text(encoding="utf-8"))
    ids = {e["id"] for e in pot if e["id"]}
    assert i18n.template() == i18n.POT.read_text(encoding="utf-8")
    # a new language: every text, none translated
    fr = i18n.parse_po(i18n.template("fr"))
    assert {e["id"] for e in fr if e["id"]} == ids
    assert i18n.header_fields(fr)["Language"] == "fr"
    assert not i18n.Catalog.from_po("fr", i18n.template("fr")).messages
    # one the app has, with the owner's words over the app's
    (own / "de.po").write_text('msgid "Saved"\nmsgstr "Meins"\n', encoding="utf-8")
    de = i18n.Catalog.from_po("de", i18n.template("de"))
    assert de.gettext("Saved") == "Meins" and de.gettext("Settings") == "Einstellungen"
    app = i18n.Catalog.from_po("de", languages["de"].read_text(encoding="utf-8"))
    assert de.plural_expr == app.plural_expr
    with pytest.raises(ValueError):
        i18n.template("../secret")


def test_template_download(client):
    r = client.get("/api/translations/template?lang=de")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == 'attachment; filename="de.po"'
    assert 'msgid "Saved"\nmsgstr "Gespeichert"' in r.text
    r = client.get("/api/translations/template")
    assert 'filename="messages.pot"' in r.headers["content-disposition"]
    assert client.get("/api/translations/template?lang=x/y").status_code == 400


def test_a_request_that_translates_nothing_doesnt_look_up_the_language(client, monkeypatch):
    from app import main

    asked = []
    real = main.request_language
    monkeypatch.setattr(main, "request_language", lambda request: asked.append(1) or real(request))
    assert client.get("/api/scan/status").status_code == 200
    assert asked == []
    r = client.get("/api/series/999999", headers={"Accept-Language": "de"})  # a 404's message is translated
    assert r.status_code == 404 and asked == [1]


# --- the page -----------------------------------------------------------------------------------


def test_page_in_the_browsers_language(client):
    r = client.get("/", headers={"Accept-Language": "bg-BG,bg;q=0.9"})
    assert r.headers["content-language"] == "bg"
    page = r.text
    assert '<html lang="bg"' in page
    assert "Търсене в библиотеката" in page  # the search box, drawn on the server
    # Settings' menu (a plugin's settings_pages label) and the texts for t() in the browser
    pages = json.loads(found(r"window\.MV_SETTINGS_PAGES = (.*?);\n", page)[1])
    assert {"Изглед", "Добавки"} <= {p["label"] for p in pages}
    texts = json.loads(found(r"window\.MV_I18N = (.*?);  //", page)[1])
    assert texts["lang"] == "bg" and texts["messages"]["Saved"] == "Запазено"
    assert texts["languages"] == ["en", "bg", "de", "ja"]


def test_page_in_english_by_default(client):
    page = client.get("/", headers={"Accept-Language": "fr"}).text
    assert '<html lang="en"' in page and "Search your library" in page


def test_the_server_answers_in_the_language_of_the_person_asking(client):
    """Every request runs in the person's language (the Language middleware, app/main.py): error messages,
    book labels and what plugins say."""
    de = {"Accept-Language": "de-DE"}
    r = client.get("/api/series/999999", headers=de)
    assert r.status_code == 404 and r.json()["detail"] == "Serie nicht gefunden"
    assert client.get("/api/series/999999").json()["detail"] == "Series not found"
    series = client.get("/api/series?q=Hana", headers=de).json()["items"][0]
    labels = [b["label"] for b in client.get(f"/api/series/{series['id']}/books", headers=de).json()]
    assert "Bd. 1 Kap. 1" in labels, labels
    plugins = {p["id"]: p for p in client.get("/api/plugins", headers={"Accept-Language": "bg"}).json()["plugins"]}
    assert plugins["book-labels"]["name"] == "Имена на книгите"
    assert plugins["book-labels"]["permissions"] == ["Чете номерата на книгите; не се свързва никъде"]


def test_error_messages_and_plugin_texts_are_found_in_python():
    """python -m app.i18n reads Python with ast: HTTPException messages (also split over lines) and the
    built-in plugins' names, descriptions and permissions are in messages.pot."""
    found = i18n.extract()
    assert ("Only an admin can do this", None) in found
    assert ("Book labels", None) in found
    assert (
        "Calls books by their numbers (Vol 3, Ch 12-14, Extra 2) instead of their file names. Built in.",
        None,
    ) in found
    assert ("Vol {n}", None) in found


def test_saved_language_is_each_persons_own(client):
    try:
        client.put("/api/settings", json={"language": "de"})
        assert client.get("/api/settings").json()["language"] == "de"
        page = client.get("/", headers={"Accept-Language": "bg"}).text
        assert '<html lang="de"' in page and "Bibliothek durchsuchen" in page
    finally:
        client.put("/api/settings", json={"language": "auto"})
