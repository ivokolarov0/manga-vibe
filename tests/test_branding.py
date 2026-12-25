"""The server's own name, logo and favicon (Settings → Display, issue #603): app/branding.py, app/api/branding.py."""

import io
import shutil
import threading
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageCms

from app import backup, branding
from app.db import SessionLocal, get_setting
from app.models import Setting
from tests.conftest import found, pixel, png
from tests.test_accounts import A, accounts_on  # noqa: F401 - a fixture
from tests.test_backup import _wait_for_scan, export, import_

B = "/api/branding"


def forget():
    with SessionLocal() as db:
        db.query(Setting).filter(Setting.key == branding.KEY).delete()
        db.commit()
    shutil.rmtree(branding.folder(), ignore_errors=True)


@pytest.fixture(autouse=True)
def as_new(client):
    forget()
    yield
    forget()


def upload(client, kind, data):
    return client.post(f"{B}/{kind}", files={"file": ("x.png", data, "image/png")})


def picture(client, url):
    r = client.get(url)
    assert r.status_code == 200, r.text
    return Image.open(io.BytesIO(r.content))


def icon_link(page):
    return found(r'<link rel="icon" href="([^"]+)" type="([^"]+)">', page).groups()


def test_mangavibe_by_default(client):
    s = client.get(B).json()
    assert (s["name"], s["title"], s["logo"], s["icon"]) == ("MangaVibe", "MangaVibe", None, "default")
    page = client.get("/").text
    assert "<title>MangaVibe</title>" in page
    assert icon_link(page) == ("/static/icons/icon.svg", "image/svg+xml")
    r = client.get("/manifest.json")
    assert r.headers["content-type"].startswith("application/manifest+json")
    assert r.json()["name"] == "MangaVibe" and r.json()["icons"][0]["src"] == "/static/icons/icon-192.png"
    assert client.get("/branding/logo.webp").status_code == 404
    assert client.get("/branding/icon-32.png").status_code == 404


def test_an_own_name_is_escaped_everywhere(client):
    name = '<b>"Ana\'s" & co</b></script>'
    s = client.put(B, json={"name": f"  {name} "}).json()
    assert s["name"] == s["title"] == name
    page = client.get("/").text
    assert name not in page and "<b>&#34;Ana" in page.replace("&lt;", "<").replace("&gt;", ">")
    assert client.get("/manifest.json").json()["short_name"] == name
    assert client.put(B, json={"name": "x" * 61}).status_code == 400
    assert client.put(B, json={"name": None}).json()["name"] == "MangaVibe"


def test_an_empty_name_is_kept_as_empty(client):
    s = client.put(B, json={"name": "  "}).json()
    assert s["name"] == "" and s["title"] == "MangaVibe"
    assert client.get(B).json()["name"] == ""
    page = client.get("/").text
    assert "<title>MangaVibe</title>" in page and 'aria-label="MangaVibe: Home"' in page
    assert found(r'x-text="\$store\.app\.brand\.name"([^>]*)></span>', page).group(1) == ' style="display: none"'
    # another change leaves it empty
    assert client.put(B, json={"icon": "default"}).json()["name"] == ""


def test_a_logo_keeps_its_shape_and_its_address_changes(client):
    first = upload(client, "logo", png((200, 0, 0), (2000, 400))).json()
    assert picture(client, first["logo"]).size == (1536, 307)
    assert "immutable" in client.get(first["logo"]).headers["cache-control"]
    assert client.get("/branding/logo.webp?v=old").headers["cache-control"] == "no-cache"
    assert f'src="{first["logo"]}"' in client.get("/").text
    second = upload(client, "logo", png((0, 200, 0), (100, 300))).json()
    assert second["logo"] != first["logo"] and picture(client, second["logo"]).size == (100, 300)
    assert len(branding.files()) == 1  # the first one is gone
    assert second["icon"] == "default"  # the favicon is a choice of its own


def test_the_favicon_from_the_logo(client):
    assert client.put(B, json={"icon": "logo"}).status_code == 400  # none yet
    upload(client, "logo", png((200, 0, 0), (400, 100)))
    s = client.put(B, json={"icon": "logo"}).json()
    page = client.get("/").text
    assert icon_link(page) == (s["icon_url"], "image/png")
    assert f'<link rel="apple-touch-icon" href="{s["touch_icon_url"]}">' in page
    icons = client.get("/manifest.json").json()["icons"]
    assert [i["sizes"] for i in icons] == ["192x192", "512x512"]
    for url, size in ((s["icon_url"], 32), (s["touch_icon_url"], 180), (icons[0]["src"], 192), (icons[1]["src"], 512)):
        im = picture(client, url)
        assert im.format == "PNG" and im.size == (size, size)
        # whole and not stretched: the logo in the middle, nothing above it (Apple's: a plain background)
        assert pixel(im, (size // 2, 1)) == ((255, 255, 255) if size == 180 else (0, 0, 0, 0))
        assert pixel(im, (size // 2, size // 2))[0] > 150 and pixel(im.convert("RGBA"), (1, size // 2))[3] == 255
    assert client.get("/branding/icon-33.png").status_code == 404
    # without the logo: MangaVibe's icon again
    s = client.delete(f"{B}/logo").json()
    assert s["logo"] is None and s["icon"] == "default" and s["icon_type"] == "image/svg+xml"
    assert branding.files() == []


def test_an_own_favicon_is_kept_while_another_is_picked(client):
    s = upload(client, "icon", png((0, 0, 200), (64, 64))).json()
    assert s["icon"] == "own" and s["logo"] is None
    assert client.put(B, json={"icon": "default"}).json()["own"] is True
    assert client.put(B, json={"icon": "own"}).json()["icon_url"] == s["icon_url"]


def test_only_real_pictures(client):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    for data in (b"", b"not a picture", svg, png((1, 2, 3))[:200]):
        assert upload(client, "logo", data).status_code == 400
        assert upload(client, "icon", data).status_code == 400
        assert upload(client, "login", data).status_code == 400
    assert upload(client, "logo", b"x" * (11 * 1024 * 1024)).status_code == 413
    assert upload(client, "login", b"x" * (11 * 1024 * 1024)).status_code == 413
    assert client.get(B).json()["logo"] is None and branding.files() == []


def test_a_picture_that_is_gone_is_mangavibes_again(client):
    upload(client, "logo", png((200, 0, 0)))
    client.put(B, json={"icon": "logo"})
    shutil.rmtree(branding.folder())
    s = client.get(B).json()
    assert s["logo"] is None and s["icon"] == "default"
    assert client.get("/").status_code == 200


def test_only_admins_change_it_and_the_login_page_shows_it(client, accounts_on):
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret-1"})
    client.post(f"{A}/accounts", json={"name": "Kid", "password": "secret-2"})
    client.put(B, json={"name": "Our shelf"})
    s = upload(client, "logo", png((200, 0, 0))).json()
    s = client.put(B, json={"icon": "logo"}).json()
    nobody = TestClient(client.app)
    assert "<title>Our shelf</title>" in nobody.get("/").text
    for url in (s["logo"], s["icon_url"], "/manifest.json"):
        assert nobody.get(url).status_code == 200
    assert nobody.put(B, json={"name": "x"}).status_code == 401
    assert accounts_on.post(f"{A}/login", json={"name": "Kid", "password": "secret-2"}).status_code == 200
    assert accounts_on.put(B, json={"name": "x"}).status_code == 403
    assert upload(accounts_on, "logo", png((1, 2, 3))).status_code == 403
    assert upload(accounts_on, "icon", png((1, 2, 3))).status_code == 403
    assert accounts_on.delete(f"{B}/logo").status_code == 403
    assert client.get(B).json() == s


def test_the_login_page_as_it_comes(client):
    s = client.get(B).json()
    assert (s["login_picture"], s["login_dim"], s["login_message"]) == (None, branding.DEFAULT_DIM, "")
    assert client.get("/branding/login.webp").status_code == 404


def test_a_login_background_is_made_smaller_and_can_be_taken_away(client):
    logo = upload(client, "logo", png((200, 0, 0))).json()["logo"]
    s = upload(client, "login", png((0, 0, 200), (4000, 2000))).json()
    im = picture(client, s["login_picture"])
    assert im.format == "WEBP" and im.size == (1920, 960)
    assert "immutable" in client.get(s["login_picture"]).headers["cache-control"]
    assert s["logo"] == logo and s["icon"] == "default"
    s = client.delete(f"{B}/login").json()
    assert s["login_picture"] is None and s["logo"] == logo
    assert [f.name[:5] for f in branding.files()] == ["logo-"]
    assert client.delete(f"{B}/icon").status_code == 422  # only these two


def test_the_login_message_is_plain_text_with_its_line_breaks(client):
    text = "  Welcome <b>to</b>  our library \r\n\r\n\r\n\r\nAsk Alex</script>\n"
    s = client.put(B, json={"login_message": text}).json()
    assert s["login_message"] == "Welcome <b>to</b> our library\n\nAsk Alex</script>"
    page = client.get("/").text
    assert "<b>to</b>" not in page and "Ask Alex</script>" not in page
    assert client.put(B, json={"login_message": "x" * 201}).status_code == 400
    assert client.put(B, json={"name": "Shelf"}).json()["login_message"] == s["login_message"]
    assert client.put(B, json={"login_message": " \n "}).json()["login_message"] == ""


def test_how_dark_the_login_background_is(client):
    assert client.put(B, json={"login_dim": 0}).json()["login_dim"] == 0
    for dim in (-1, 91, "dark"):
        assert client.put(B, json={"login_dim": dim}).status_code == 422
    assert client.get(B).json()["login_dim"] == 0


def test_the_login_pages_defaults_are_saved_as_nothing(client):
    client.put(B, json={"login_dim": 60, "login_message": "Hi"})
    client.put(B, json={"login_dim": branding.DEFAULT_DIM, "login_message": ""})
    with SessionLocal() as db:
        assert get_setting(db, branding.KEY) == {}


def test_a_pictures_colour_profile_is_used(client):
    # a profile with sRGB's red and green the other way round, so using it can't be missed
    swapped = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    swapped = swapped.replace(b"rXYZ", b"tmp_", 1).replace(b"gXYZ", b"rXYZ", 1).replace(b"tmp_", b"gXYZ", 1)
    for mode, colour, alpha in (("RGB", (250, 0, 0), 255), ("RGBA", (250, 0, 0, 128), 128)):
        out = io.BytesIO()
        Image.new(mode, (64, 64), colour).save(out, "PNG", icc_profile=swapped)
        im = picture(client, upload(client, "login", out.getvalue()).json()["login_picture"])
        r, g, b, a = pixel(im.convert("RGBA"), (30, 30))
        assert r < 30 and g > 220 and b < 30 and abs(a - alpha) < 3
    # one that's damaged, or not for this kind of picture, doesn't stop the upload
    for bad in (b"not a profile", swapped):
        out = io.BytesIO()
        Image.new("L", (64, 64), 200).save(out, "PNG", icc_profile=bad)
        im = picture(client, upload(client, "login", out.getvalue()).json()["login_picture"])
        assert abs(pixel(im.convert("RGB"), (30, 30))[0] - 200) < 4


def test_only_admins_change_the_login_page_and_everyone_sees_it(client, accounts_on):
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret-1"})
    client.post(f"{A}/accounts", json={"name": "Kid", "password": "secret-2"})
    client.put(B, json={"login_message": "Ask Alex"})
    s = upload(client, "login", png((0, 0, 200))).json()
    nobody = TestClient(client.app)
    assert "Ask Alex" in nobody.get("/").text
    assert nobody.get(s["login_picture"]).status_code == 200
    assert nobody.get(B).status_code == 401
    assert nobody.put(B, json={"login_message": "x"}).status_code == 401
    assert upload(nobody, "login", png((1, 2, 3))).status_code == 401
    assert accounts_on.post(f"{A}/login", json={"name": "Kid", "password": "secret-2"}).status_code == 200
    assert accounts_on.put(B, json={"login_message": "x"}).status_code == 403
    assert upload(accounts_on, "login", png((1, 2, 3))).status_code == 403
    assert accounts_on.delete(f"{B}/login").status_code == 403
    assert client.get(B).json() == s


def test_a_backup_has_them_and_an_import_puts_them_back(client):
    client.put(B, json={"name": "", "login_message": "Ask\nAlex", "login_dim": 70})
    upload(client, "login", png((0, 0, 200), (400, 300)))
    upload(client, "logo", png((200, 0, 0), (300, 100)))
    before = upload(client, "icon", png((0, 0, 200), (64, 64))).json()
    data = export(client)
    names = [n for n in zipfile.ZipFile(io.BytesIO(data)).namelist() if n.startswith("branding/")]
    assert sorted(names) == sorted(f"branding/{f.name}" for f in branding.files()) and len(names) == 3

    client.put(B, json={"name": "Other", "login_message": "Other"})
    client.delete(f"{B}/login")
    upload(client, "logo", png((0, 200, 0)))
    r = import_(client, data)
    assert r.status_code == 200, r.text
    _wait_for_scan()
    assert client.get(B).json() == before
    assert picture(client, before["logo"]).size == (300, 100)
    assert picture(client, before["login_picture"]).size == (400, 300)
    assert len(branding.files()) == 3  # the other server's logo is gone


def test_apples_icon_has_a_background_the_logo_stands_out_on(client):
    for ink, behind in (((10, 10, 10, 255), (255, 255, 255)), ((250, 250, 250, 255), (15, 17, 21))):
        im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        im.paste(ink, (60, 60, 140, 140))
        out = io.BytesIO()
        im.save(out, "PNG")
        s = upload(client, "icon", out.getvalue()).json()
        apple = picture(client, s["touch_icon_url"])
        assert apple.mode == "RGB" and pixel(apple, (2, 2)) == behind
        assert pixel(picture(client, s["icon_url"]), (1, 1))[3] == 0  # the tab's stays transparent


def test_the_activity_log_tells_one_picture_from_another(client, monkeypatch):
    logged = []
    monkeypatch.setattr("app.api.branding.activity.log", lambda *a, details, **k: logged.append(details))
    for kind, setting in (("logo", "app_logo"), ("icon", "app_icon"), ("login", "login_picture")):
        logged.clear()
        for colour in ((200, 0, 0), (0, 200, 0), (0, 200, 0)):  # the last: the same picture again
            upload(client, kind, png(colour))
        first, second = logged
        assert first["setting"] == setting and first["old"] == "default" and first["new"].startswith("own (")
        assert second["old"] == first["new"] != second["new"]


def test_a_change_during_an_import_waits_for_it(client, monkeypatch):
    mine = upload(client, "logo", png((200, 0, 0))).json()
    data = export(client)
    real, waiting = backup._swap_files, []

    def rename():
        with SessionLocal() as db:
            branding.change(db, {"name": "Later"})

    def swap(new, old):
        t = threading.Thread(target=rename)
        t.start()
        t.join(0.5)
        waiting.append((t, t.is_alive()))
        real(new, old)

    monkeypatch.setattr(backup, "_swap_files", swap)
    assert import_(client, data).status_code == 200
    thread, waited = waiting[0]
    thread.join(10)
    assert waited and not thread.is_alive()
    _wait_for_scan()
    s = client.get(B).json()
    assert s["name"] == "Later" and s["logo"] == mine["logo"] and picture(client, s["logo"])


def test_a_failed_import_keeps_this_servers(client, monkeypatch):
    data = export(client)  # without any
    mine = upload(client, "logo", png((200, 0, 0))).json()
    real = backup._swap_files

    def swap_then_fail(new, old):
        real(new, old)
        assert branding.files() == []
        raise OSError("disk full")

    monkeypatch.setattr(backup, "_swap_files", swap_then_fail)
    with pytest.raises(OSError, match="disk full"):
        import_(client, data)
    assert client.get(B).json() == mine and picture(client, mine["logo"])
