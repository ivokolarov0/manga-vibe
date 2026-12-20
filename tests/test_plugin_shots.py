"""demo/plugin_shots.py (#510 step 2): the parts that don't need a browser, and the data-plugin marks it looks for."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from tests.conftest import load_file

ROOT = Path(__file__).resolve().parent.parent
shots = load_file("plugin_shots", ROOT / "demo" / "plugin_shots.py")


def write(path: Path, doc: object) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_the_spec_is_checked(tmp_path):
    good = {"plugin": "tracker", "shots": [{"image": "shots/a.png", "page": "#/library"}]}
    assert shots.load_spec(write(tmp_path / "s.json", good))["plugin"] == "tracker"
    (tmp_path.parent / "outside.epub").write_bytes(b"x")  # there, but not in the spec's folder
    for bad, says in [
        ({"shots": good["shots"]}, '"plugin"'),
        ({"plugin": "x", "shots": []}, "1 to 6"),
        ({"plugin": "x", "shots": good["shots"] * 7}, "1 to 6"),
        ({"plugin": "x", "shots": [{"image": "a.png"}]}, '"page"'),
        ({"plugin": "x", "shots": [{"image": "a.gif", "page": "#/"}]}, '"image"'),
        ({"plugin": "x", "shots": [{"image": "../a.png", "page": "#/"}]}, '"image"'),
        ({"plugin": "x", "viewport": [1280], "shots": good["shots"]}, '"viewport"'),
        ({"plugin": "x", "viewport": [1280, True], "shots": good["shots"]}, '"viewport"'),
        ({"plugin": "x", "theme": "Dark", "shots": good["shots"]}, '"theme"'),
        ({"plugin": "x", "settings": [1], "shots": good["shots"]}, '"settings"'),
        ({"plugin": "x", "shots": [{**good["shots"][0], "highlight": ".x"}]}, '"highlight"'),
        ({"plugin": "x", "shots": [{**good["shots"][0], "highlight": [""]}]}, '"highlight"'),
        ({"plugin": "x", "shots": [{**good["shots"][0], "steps": [{"tap": ".x"}]}]}, '"steps"'),
        ({"plugin": "x", "shots": [{**good["shots"][0], "steps": {"click": ".x"}}]}, '"steps"'),
        ({"plugin": "x", "shots": [{**good["shots"][0], "pad": "6"}]}, '"pad"'),
        ({"plugin": "x", "shots": [{**good["shots"][0], "settle": -1}]}, '"settle"'),
        ({"plugin": "x", "books": ["a.epub"], "shots": good["shots"]}, '"books"'),
        ({"plugin": "x", "books": {"Manga/a.epub": "s.json"}, "shots": good["shots"]}, '"books"'),
        ({"plugin": "x", "books": {"Manga/../x/a.epub": "s.json"}, "shots": good["shots"]}, '"books"'),
        ({"plugin": "x", "books": {"C:/x/a.epub": "s.json"}, "shots": good["shots"]}, '"books"'),
        ({"plugin": "x", "books": {"Manga/A/a.epub": "missing.epub"}, "shots": good["shots"]}, '"books"'),
        ({"plugin": "x", "books": {"Manga/What?/a.epub": "s.json"}, "shots": good["shots"]}, '"books"'),
        ({"plugin": "x", "books": {"Manga/A/a.epub": "../outside.epub"}, "shots": good["shots"]}, '"books"'),
    ]:
        with pytest.raises(shots.ShotsError, match=says):
            shots.load_spec(write(tmp_path / "s.json", bad))
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    with pytest.raises(shots.ShotsError, match="Can't read"):
        shots.load_spec(tmp_path / "broken.json")
    fine = {**good, "viewport": [1024, 700], "theme": "light", "settings": {"user": "mina"}}
    fine["books"] = {"Manga/Moon Letters/Moon Letters v01.epub": "s.json"}
    fine["shots"] = [{**good["shots"][0], "highlight": [".a"], "steps": [{"click": ".a", "force": True}], "pad": 2.5}]
    assert shots.load_spec(write(tmp_path / "s.json", fine))["viewport"] == [1024, 700]


@pytest.mark.parametrize(
    "image",
    ["shots/a.png", "a.WEBP", "x_1/b-2.c.png", "shots\\a.png", "/shots/a.png", ".x/a.png", "shots/my shot.png",
     "shots/é.png", "../a.png", "shots//a.png", "a.gif", "s/" + "a" * 200 + ".png", ""],
)  # fmt: skip
def test_the_spec_takes_the_image_paths_the_app_takes(image):
    """The script checks paths by the app's rule (app/plugin_screenshots.py): one the app would drop is refused."""
    from app import plugin_screenshots

    assert shots.image_path_ok(image) == plugin_screenshots.image_path_ok(image)


def test_pages_name_the_demo_s_series_and_books():
    series, books = {"Starlight Courier": 3}, {"Starlight Courier": [10, 11, 12]}
    assert shots.fill_page("#/series/{series:Starlight Courier}", series, books) == "#/series/3"
    assert shots.fill_page("#/read/{book:Starlight Courier:2}", series, books) == "#/read/11"
    assert shots.fill_page("#/library", series, books) == "#/library"
    with pytest.raises(shots.ShotsError, match="no series"):
        shots.fill_page("#/series/{series:Nope}", series, books)
    with pytest.raises(shots.ShotsError, match="no book"):
        shots.fill_page("#/read/{book:Starlight Courier:4}", series, books)


def test_rectangles_become_the_highlight():
    size = (1000, 500)
    # padded by 10, in percent of the window
    assert shots.to_highlight([[100, 100, 200, 50]], size, pad=10) == [{"x": 9.0, "y": 18.0, "w": 22.0, "h": 14.0}]
    # cut to the window; one inside another, a copy and an empty one are left out; top to bottom
    out = shots.to_highlight(
        [[900, 450, 300, 300], [0, 0, 400, 100], [10, 10, 50, 20], [0, 0, 400, 100], [2000, 10, 5, 5]], size, pad=0
    )
    assert out == [{"x": 0.0, "y": 0.0, "w": 40.0, "h": 20.0}, {"x": 90.0, "y": 90.0, "w": 10.0, "h": 10.0}]
    many = [[i * 100, 0, 50, 50] for i in range(10)]
    assert len(shots.to_highlight(many, size, pad=0)) == shots.MAX_BOXES


def test_the_picture_is_kept_under_1_mb():
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(buf, "PNG")
    png = buf.getvalue()
    assert shots.picture(png, "a.png") == png
    assert shots.picture(png, "a.webp")[8:12] == b"WEBP"
    with pytest.raises(shots.ShotsError, match=r"name it \.webp"):
        shots.picture(png + b"\0" * shots.MAX_IMAGE, "a.png")


def test_the_plugins_json_entry_gets_the_screenshots(tmp_path):
    index = write(
        tmp_path / "plugins.json", {"name": "Mine", "plugins": [{"id": "a"}, {"id": "tracker", "repo": "x/y"}]}
    )
    found = [{"image": "shots/a.png", "caption": "Hi", "highlight": [{"x": 1, "y": 2, "w": 3, "h": 4}]}]
    shots.update_index(index, "tracker", found)
    doc = json.loads(index.read_text(encoding="utf-8"))
    assert doc["plugins"][1] == {"id": "tracker", "repo": "x/y", "screenshots": found} and doc["plugins"][0] == {
        "id": "a"
    }
    with pytest.raises(shots.ShotsError, match="no plugin"):
        shots.update_index(index, "nobody", found)
    assert "Screenshot('shots/a.png', N_('Hi'), [{'x': 1" in shots.as_python(found)
    # with the spec at the repo's top, a folder plugin's class gets paths from its own folder
    moved = [{**s, "image": "my_plugin/" + s["image"]} for s in found]
    assert "Screenshot('shots/a.png'" in shots.as_python(moved, "my_plugin/")


def test_the_screenshots_list_is_one_the_app_takes():
    from app import plugin_screenshots

    found = [
        {"image": "shots/a.png", "caption": "Hi", "highlight": shots.to_highlight([[10, 10, 100, 40]], (1280, 800))}
    ]
    assert plugin_screenshots.clean(found) == found


@pytest.mark.parametrize(
    ("path", "mark"),
    [
        ("app/plugins/builtin/series_page/templates/views/series.html", ':data-plugin="c.plugin"'),  # dropdowns
        ("app/plugins/builtin/series_page/templates/views/series.html", ':data-plugin="a.plugin"'),  # Plugin tools
        ("app/plugins/builtin/series_page/templates/views/series.html", ':data-plugin="g.plugin"'),  # book labels
        ("app/plugins/builtin/home_page/templates/views/home.html", ':data-plugin="sec.plugin || null"'),  # Home rows
        ("app/web/templates/views/settings.html", ':data-plugin="pid || null"'),  # Settings pages
        ("app/web/static/js/reader.js", 'data-panel="plugin:${esc(p.id)}" data-plugin="${esc(p.id)}"'),  # its row
        ("app/web/static/js/reader.js", 'data-act="${i}" data-plugin="${esc(p.id)}"'),  # its buttons
        ("app/web/static/js/reader.js", 'data-ov="${esc(p.id)}" data-plugin="${esc(p.id)}"'),  # its overlay switch
        (
            "app/web/static/js/reader.js",
            'class="ov-box ov-${esc(l.plugin)} ${cls(b.cls)}" data-plugin="${esc(l.plugin)}"',
        ),
        ("app/plugins/web.py", 'class="plugin-ui" data-plugin='),  # everything in the page's slots
    ],
)
def test_what_a_plugin_adds_is_marked(path, mark):
    """The screenshot script outlines [data-plugin="<id>"]: the app marks what each plugin adds."""
    assert mark in (ROOT / path).read_text(encoding="utf-8")
