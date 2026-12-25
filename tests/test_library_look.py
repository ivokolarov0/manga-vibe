"""A library's own picture, colour and icon (#608): app/library_pictures.py, app/plugins/builtin/libraries/look.py."""

import io
import re
import shutil
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, text

from app import backup, library_pictures
from app.db import MIGRATIONS, SessionLocal
from app.main import app
from app.models import Series, Shelf
from tests.conftest import pixel, png
from tests.test_accounts import A, accounts_on  # noqa: F401 - a fixture
from tests.test_backup import _wait_for_scan, export, import_
from tests.test_shelves import L, comics, move, names, shelf_named  # noqa: F401 - a fixture

LOOK = {
    Shelf.picture: None,
    Shelf.picture_series_id: None,
    Shelf.picture_version: None,
    Shelf.color: None,
    Shelf.icon: None,
}


def forget():
    with SessionLocal() as db:
        db.query(Shelf).update(LOOK)
        db.commit()
    shutil.rmtree(library_pictures.folder(), ignore_errors=True)


@pytest.fixture(autouse=True)
def as_new(client):
    forget()
    yield
    forget()


def upload(client, shelf_id, data=None):
    data = png((200, 0, 0), (1600, 1200)) if data is None else data
    return client.post(f"{L}/shelves/{shelf_id}/picture", files={"file": ("x.png", data, "image/png")})


def patch(client, shelf_id, **body):
    return client.patch(f"{L}/shelves/{shelf_id}", json=body)


def tile(client, shelf_id):
    """The library's card on Home."""
    row = next(s for s in client.get("/api/home").json()["sections"] if s["id"] == "libraries:libraries")
    return next(i for i in row["items"] if int(i["id"]) == shelf_id)


def test_as_it_comes(client):
    s = shelf_named(client, "manga")
    assert (s["color"], s["icon"]) == (None, None)
    assert s["look"] == {"picture": "random", "picture_series": None, "own": False}
    assert tile(client, s["id"])["image"].startswith("/api/series/")
    assert client.get(f"{L}/shelves/{s['id']}/picture").status_code == 404


def test_an_own_picture_is_cut_to_the_card_and_made_smaller(client):
    sid = shelf_named(client, "manga")["id"]
    assert upload(client, sid).status_code == 200
    url = tile(client, sid)["image"]
    assert url.startswith(f"{L}/shelves/{sid}/picture?v=")
    assert client.get(f"{L}/shelves/{sid}/card").json() == {"image": url}
    r = client.get(url)
    im = Image.open(io.BytesIO(r.content))
    assert (im.format, im.size) == ("WEBP", (960, 540)) and pixel(im, (5, 5))[0] > 180
    assert client.get(url, headers={"If-None-Match": r.headers["etag"]}).status_code == 304

    # another one has another address, and the old file goes
    upload(client, sid, png((0, 0, 200), (160, 400)))
    assert tile(client, sid)["image"] != url and len(library_pictures.files()) == 1
    small = Image.open(io.BytesIO(client.get(tile(client, sid)["image"]).content))
    assert small.size == (160, 90)  # never made bigger


def test_only_real_pictures(client):
    sid = shelf_named(client, "manga")["id"]
    for bad in (b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", png((1, 2, 3))[:200], b"x" * (10 * 1024 * 1024 + 1)):
        assert upload(client, sid, bad).status_code == 400
    assert library_pictures.files() == [] and shelf_named(client, "manga")["look"]["picture"] == "random"
    assert patch(client, sid, picture="own").status_code == 400  # none uploaded


def test_a_huge_upload_is_refused_before_its_stored(client):
    """By UploadSizeLimit (app/main.py), as the posters' are; the books' spines and covers too."""
    sid, huge = shelf_named(client, "manga")["id"], b"x" * (11 * 1024 * 1024)
    assert upload(client, sid, huge).status_code == 413
    for path in ("spine", "cover"):
        r = client.post(f"/api/books/1/{path}", files={"file": ("x.png", huge, "image/png")})
        assert r.status_code == 413, path


def test_an_own_picture_stays_while_another_is_picked(client):
    sid = shelf_named(client, "manga")["id"]
    upload(client, sid)
    assert patch(client, sid, picture="random").status_code == 200
    s = shelf_named(client, "manga")
    assert s["look"]["picture"] == "random" and s["look"]["own"]
    assert tile(client, sid)["image"].startswith("/api/series/")
    assert patch(client, sid, picture="own").status_code == 200
    assert "/picture?v=" in tile(client, sid)["image"]
    # its file is gone (e.g. only the database was put back): a random cover
    shutil.rmtree(library_pictures.folder())
    assert tile(client, sid)["image"].startswith("/api/series/")
    assert shelf_named(client, "manga")["look"] == {"picture": "random", "picture_series": None, "own": False}


def test_one_series_until_it_leaves_the_library(client, comics):
    lib, other = shelf_named(client, "comics")["id"], shelf_named(client, "manga")["id"]
    one = names(client, shelf=lib)["Comic One"]
    assert patch(client, lib, picture="series", picture_series=one).status_code == 200
    s = shelf_named(client, "comics")
    assert s["look"]["picture"] == "series" and s["look"]["picture_series"] == {"id": one, "title": "Comic One"}
    assert all(tile(client, lib)["image"].startswith(f"/api/series/{one}/poster") for _ in range(8))

    move(client, one, other)
    assert not tile(client, lib)["image"].startswith(f"/api/series/{one}/")
    assert shelf_named(client, "comics")["look"]["picture"] == "random"
    # not one of another library, nor one that isn't there
    assert patch(client, lib, picture="series", picture_series=one).status_code == 400
    assert patch(client, lib, picture="series", picture_series=999999).status_code == 400
    assert patch(client, lib, picture="series").status_code == 400


def test_a_deleted_series_is_forgotten(client):
    """A later series can get its id: that one wasn't picked."""
    with SessionLocal() as db:
        shelf = db.query(Shelf).filter(Shelf.name == "manga").one()
        folder = db.query(Series.library_id).limit(1).scalar()
        gone = Series(library_id=folder, folder_name="Gone", folder_path="Gone", sort_title="gone")
        db.add(gone)
        db.flush()
        shelf.picture, shelf.picture_series_id = "series", gone.id
        db.commit()
        db.query(Series).filter(Series.id == gone.id).delete()
        db.commit()
        db.refresh(shelf)
        assert shelf.picture_series_id is None


def test_colour_and_icon(client):
    sid = shelf_named(client, "manga")["id"]
    assert patch(client, sid, color="#AABBCC", icon="heart").status_code == 200
    s = shelf_named(client, "manga")
    assert (s["color"], s["icon"]) == ("#aabbcc", "heart")
    for bad in ({"color": "red"}, {"color": "#fff;}"}, {"color": "#aabbcc\n"}, {"icon": "nope"}, {"picture": "nope"}):
        assert patch(client, sid, **bad).status_code in (400, 422), bad
    patch(client, sid, color="auto", icon="none")
    s = shelf_named(client, "manga")
    assert (s["color"], s["icon"]) == (None, None)


def test_every_icon_is_in_the_page(client):
    from app.plugins.builtin.libraries import look

    page = client.get("/").text
    script = (Path(look.__file__).parent / "libraries.js").read_text(encoding="utf-8")
    for icon in look.ICONS:
        assert f'id="i-{icon}"' in page and f'["{icon}", MV.t(' in script


def test_the_picture_buttons_arent_disabled_before_an_upload():
    """Alpine makes an undefined `a.b` or `a[b.c]` "" and so `disabled`: the binding has to be a real boolean."""
    from app.plugins.builtin.libraries import look

    page = (Path(look.__file__).parent / "settings.html").read_text(encoding="utf-8")
    bound = re.findall(r':disabled="([^"]*)"', page)
    assert bound and all(b.startswith("!") for b in bound), bound


def test_a_locked_librarys_picture_isnt_given_out(client, comics):
    lib = shelf_named(client, "comics")["id"]
    upload(client, lib)
    url = tile(client, lib)["image"]
    client.put(f"{L}/shelves/{lib}/password", json={"password": "secret"})
    etag = client.get(url).headers["etag"]  # this browser is unlocked
    assert "no-cache" in client.get(url).headers["cache-control"]  # asked again each time: it may be locked by then
    client.post(f"{L}/shelves/lock")
    assert tile(client, lib)["image"] == "" and tile(client, lib)["icon"] == "lock"
    assert client.get(url).status_code == 404
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 404
    assert shelf_named(client, "comics")["look"] is None
    assert client.get(f"{L}/shelves/{lib}/card").status_code == 403
    assert upload(client, lib).status_code == 403
    assert patch(client, lib, picture="random").status_code == 403


def test_only_admins_change_it(client, accounts_on):
    client.post(f"{A}/setup", json={"name": "Boss", "password": "boss-password"})
    sid = shelf_named(client, "manga")["id"]
    upload(client, sid)
    url = tile(client, sid)["image"]
    kid = client.post(f"{A}/accounts", json={"name": "Kid", "password": "kid-password"}).json()["id"]
    with TestClient(app) as other:
        assert other.get(url).status_code == 401
        other.post(f"{A}/login", json={"name": "Kid", "password": "kid-password"})
        assert other.get(url).status_code == 200
        assert shelf_named(other, "manga")["look"] is None
        assert upload(other, sid).status_code == 403
        assert patch(other, sid, icon="heart").status_code == 403
        assert other.get(f"{L}/shelves/{sid}/card").status_code == 403
        # a library this account may not see
        client.put(f"{L}/access/{kid}", json={"shelves": []})
        assert other.get(url).status_code == 404
        client.put(f"{L}/access/{kid}", json={"shelves": None})


def test_the_picture_goes_with_its_library(client):
    lib = client.post(f"{L}/shelves", json={"name": "Short"}).json()["id"]
    upload(client, lib)
    assert len(library_pictures.files()) == 1
    assert client.delete(f"{L}/shelves/{lib}").status_code == 200
    assert library_pictures.files() == []


def test_a_backup_has_it_and_an_import_puts_it_back(client):
    sid = shelf_named(client, "manga")["id"]
    upload(client, sid)
    patch(client, sid, color="#112233", icon="moon")
    before, url = shelf_named(client, "manga"), tile(client, sid)["image"]
    data = export(client)
    inside = [n for n in zipfile.ZipFile(io.BytesIO(data)).namelist() if n.startswith("library-pictures/")]
    assert inside == [f"library-pictures/{f.name}" for f in library_pictures.files()] and len(inside) == 1

    upload(client, sid, png((0, 200, 0)))
    patch(client, sid, color="auto")
    assert import_(client, data).status_code == 200
    _wait_for_scan()
    after = shelf_named(client, "manga")
    assert {k: after[k] for k in ("color", "icon", "look")} == {k: before[k] for k in ("color", "icon", "look")}
    assert tile(client, sid)["image"] == url and client.get(url).status_code == 200
    assert len(library_pictures.files()) == 1  # the one from before the import is gone


def test_a_failed_import_keeps_this_servers(client, monkeypatch):
    sid = shelf_named(client, "manga")["id"]
    data = export(client)  # without any
    upload(client, sid)
    url, real = tile(client, sid)["image"], backup._swap_files

    def swap_then_fail(new, old):
        real(new, old)
        assert library_pictures.files() == []
        raise OSError("disk full")

    monkeypatch.setattr(backup, "_swap_files", swap_then_fail)
    with pytest.raises(OSError, match="disk full"):
        import_(client, data)
    assert tile(client, sid)["image"] == url and client.get(url).status_code == 200


def test_the_activity_log_says_what_changed(client, monkeypatch):
    sid = shelf_named(client, "manga")["id"]
    logged = []
    monkeypatch.setattr(
        "app.plugins.builtin.libraries.api.activity.log", lambda *a, details=None, **k: logged.append(details)
    )
    upload(client, sid)
    upload(client, sid)  # the same one again: nothing changed
    patch(client, sid, icon="star")
    first, second = logged
    assert first["picture"]["old"] == "random" and first["picture"]["new"].startswith("own (")
    assert second == {"icon": {"old": None, "new": "star"}}


def test_the_migration_adds_the_columns(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE series (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE shelf (id INTEGER PRIMARY KEY, name VARCHAR)"))
        conn.execute(text("INSERT INTO shelf (name) VALUES ('Manga')"))
        MIGRATIONS[28](conn)
        row = conn.execute(text("SELECT picture, picture_series_id, picture_version, color, icon FROM shelf")).one()
    engine.dispose()
    assert tuple(row) == (None,) * 5
