"""Plugin updates from the plugin's GitHub releases (app/plugin_updates.py)."""

import time

import httpx
import pytest

from tests.conftest import TMP

PLUGINS = TMP / "data" / "plugins"
# asked for when a download's text doesn't say what the plugin uses (app/plugin_updates.py)
UNREADABLE = "Runs its own code to say what it uses: MangaVibe can't read that before it runs"
REPO = "someone/mv-hello"


def plugin_file(version, plugin_id="hello", broken=False, permissions=None):
    return (
        f"from app.plugins import Plugin\n"
        f"{'raise RuntimeError("boom")' if broken else ''}\n"
        f"class Hello(Plugin):\n"
        f'    id = "{plugin_id}"\n'
        f'    name = "Hello"\n'
        f'    version = "{version}"\n'
        f'    repo = "{REPO}"\n' + (f"    permissions = {permissions!r}\n" if permissions is not None else "")
    )


class FakeGitHub:
    """The newest release's tag, and the plugin file at each tag."""

    def __init__(self):
        self.tag, self.files, self.requests, self.status = "v1.1.0", {}, [], 200
        self.releases = []  # what /releases lists
        self.headers = {}  # sent with an error (GitHub's rate limit headers)
        self.private = False  # a private repo: 404 without the token
        self.good_token = "secret-token"  # any other token gets 401, public repo or not (like GitHub)
        self.limited = False  # GitHub's request limit without a token was reached (403)

    def refused(self, request: httpx.Request):
        auth = request.headers.get("authorization")
        if auth and auth != f"Bearer {self.good_token}":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if self.limited and not auth:
            return httpx.Response(
                403,
                json={"message": "API rate limit exceeded"},
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 1800)},
            )
        if self.private and not auth:
            return httpx.Response(404, json={"message": "Not Found"})
        return None

    def __call__(self, request: httpx.Request):
        self.requests.append(str(request.url))
        if (r := self.refused(request)) is not None:
            return r
        if self.status != 200:
            return httpx.Response(self.status, json={"message": "nope"}, headers=self.headers)
        if request.url.host == "api.github.com" and request.url.path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "private": self.private})
        if request.url.host == "api.github.com" and request.url.path == f"/repos/{REPO}/releases":
            return httpx.Response(200, json=self.releases)
        if request.url.host == "api.github.com":
            assert request.url.path == f"/repos/{REPO}/releases/latest"
            return httpx.Response(
                200, json={"tag_name": self.tag, "html_url": f"https://github.com/{REPO}/releases/tag/{self.tag}"}
            )
        assert request.url.host == "raw.githubusercontent.com"
        _, owner, name, tag, filename = request.url.path.split("/")
        assert f"{owner}/{name}" == REPO and filename == "hello.py"
        if tag not in self.files:
            return httpx.Response(404, text="404: Not Found")
        return httpx.Response(200, text=self.files[tag])


def info(client):
    return next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "hello")


@pytest.fixture()
def gh(client):
    from app import plugin_updates
    from app.db import SessionLocal, set_setting

    for f in (PLUGINS / ".backup").glob("hello-*.py"):  # copies left by other tests
        f.unlink()
    (PLUGINS / "hello.py").write_text(plugin_file("1.0.0"))
    with SessionLocal() as db:
        set_setting(db, "plugin_updates", {})
        db.commit()
    client.post("/api/plugins/reload")
    fake = FakeGitHub()
    old, plugin_updates.transport = plugin_updates.transport, httpx.MockTransport(fake)
    plugin_updates.paused_until = plugin_updates.token_paused_until = 0.0
    yield fake
    plugin_updates.transport = old
    plugin_updates.paused_until = plugin_updates.token_paused_until = 0.0
    (PLUGINS / "hello.py").unlink(missing_ok=True)
    client.post("/api/plugins/reload")


def test_manual_check_and_update(client, gh):
    u = info(client)["update"]
    assert u["supported"] and u["repo"] == REPO and not u["skipped"]
    assert u["latest"] is None and not u["available"]

    u = client.post("/api/plugins/hello/updates/check").json()["update"]
    assert u["latest"] == "v1.1.0" and u["available"] and u["checked_at"] and u["error"] is None

    gh.files["v1.1.0"] = plugin_file("1.1.0")
    r = client.post("/api/plugins/hello/updates/install").json()
    assert r["message"] == "Hello updated from 1.0.0 to 1.1.0"
    assert info(client)["version"] == "1.1.0" and not info(client)["update"]["available"]
    assert "1.1.0" in (PLUGINS / "hello.py").read_text()
    assert (PLUGINS / ".backup" / "hello-1.0.0.py").read_text() == plugin_file("1.0.0")
    # nothing newer: Install refuses
    assert client.post("/api/plugins/hello/updates/install").status_code == 400


def test_new_permissions_need_approval(client, gh):
    (PLUGINS / "hello.py").write_text(plugin_file("1.0.0", permissions=["Connects to a.example"]))
    client.post("/api/plugins/reload")
    assert info(client)["permissions"] == ["Connects to a.example"]
    client.post("/api/plugins/hello/updates/check")
    gh.files["v1.1.0"] = plugin_file(
        "1.1.0", permissions=["Connects to a.example", "Connects to b.example", "Reads book files"]
    )
    # not approved: nothing changes, and the answer names only what's new
    r = client.post("/api/plugins/hello/updates/install")
    assert r.status_code == 409
    assert r.json()["detail"]["permissions"] == ["Connects to b.example", "Reads book files"]
    assert info(client)["version"] == "1.0.0"
    assert not list((PLUGINS / ".staging").glob("*.py"))
    # approving only part of it isn't enough
    r = client.post("/api/plugins/hello/updates/install", json={"accept_permissions": ["Connects to b.example"]})
    assert r.status_code == 409 and info(client)["version"] == "1.0.0"
    # approved
    r = client.post(
        "/api/plugins/hello/updates/install", json={"accept_permissions": ["Connects to b.example", "Reads book files"]}
    )
    assert r.status_code == 200 and info(client)["version"] == "1.1.0"
    assert info(client)["permissions"][-1] == "Reads book files"


def test_an_update_runs_nothing_before_its_permissions_are_approved(client, gh):
    """Each version leaves a mark when its code runs."""
    marker = TMP / "update-ran"
    marker.unlink(missing_ok=True)
    mark = f"open({str(marker)!r}, 'w').close()\n"
    url = "/api/plugins/hello/updates/install"
    client.post("/api/plugins/hello/updates/check")
    asks = ["Reads book files"]
    gh.files["v1.1.0"] = mark + plugin_file("1.1.0", permissions=asks)
    r = client.post(url)
    assert r.status_code == 409 and r.json()["detail"]["permissions"] == asks
    assert not marker.exists()
    # worked out by its code: the owner is asked whether it may run, then for what it says
    by_code = plugin_file("1.1.0", permissions=asks).replace(repr(asks), "list(PERMS)")
    gh.files["v1.1.0"] = mark + f"PERMS = {asks!r}\n" + by_code
    r = client.post(url)
    assert r.status_code == 409 and r.json()["detail"]["permissions"] == [UNREADABLE]
    # no class with its id in the text: it isn't run to find out either
    gh.files["v1.1.0"] = mark + plugin_file("1.1.0", plugin_id="other")
    r = client.post(url)
    assert r.status_code == 409 and r.json()["detail"]["permissions"] == [UNREADABLE]
    assert not marker.exists() and info(client)["version"] == "1.0.0"

    gh.files["v1.1.0"] = mark + f"PERMS = {asks!r}\n" + by_code
    r = client.post(url, json={"accept_permissions": [UNREADABLE]})
    assert r.status_code == 409 and r.json()["detail"]["permissions"] == asks
    assert marker.exists() and info(client)["version"] == "1.0.0"
    r = client.post(url, json={"accept_permissions": [UNREADABLE, *asks]})
    assert r.status_code == 200 and info(client)["version"] == "1.1.0"
    # the next one: that it runs to say them was agreed to, so only something new is asked for
    gh.tag = "v1.2.0"
    client.post("/api/plugins/hello/updates/check")
    gh.files["v1.2.0"] = gh.files["v1.1.0"].replace("1.1.0", "1.2.0")
    assert client.post(url).status_code == 200 and info(client)["version"] == "1.2.0"
    marker.unlink()


def test_permissions_are_found_when_the_id_comes_from_code(tmp_path):
    from app.plugin_updates import declared_permissions

    f = tmp_path / "p.py"
    f.write_text("class P(Plugin):\n    id = api.PLUGIN_ID\n    permissions = ['Reads book files']\n")
    assert declared_permissions(f, "p") == ["Reads book files"]
    f.write_text(f.read_text() + "class Q(Plugin):\n    id = Q_ID\n    permissions = ['Other']\n")
    assert declared_permissions(f, "p") is None  # which one?


def test_same_or_fewer_permissions_install_directly(client, gh):
    (PLUGINS / "hello.py").write_text(plugin_file("1.0.0", permissions=["A", "B"]))
    client.post("/api/plugins/reload")
    client.post("/api/plugins/hello/updates/check")
    gh.files["v1.1.0"] = plugin_file("1.1.0", permissions=["B"])
    assert client.post("/api/plugins/hello/updates/install").status_code == 200
    assert info(client)["permissions"] == ["B"]


def test_bad_downloads_change_nothing(client, gh):
    client.post("/api/plugins/hello/updates/check")
    for content, why in (
        (plugin_file("1.1.0", broken=True), "doesn't load"),
        (plugin_file("1.1.0", plugin_id="other"), "has no plugin 'hello'"),
        (None, "Could not download"),
    ):
        gh.files.pop("v1.1.0", None)
        if content:
            gh.files["v1.1.0"] = content
        r = client.post("/api/plugins/hello/updates/install", json={"accept_permissions": [UNREADABLE]})
        assert r.status_code == 400 and why in r.json()["detail"]
        assert info(client)["version"] == "1.0.0"
        assert (PLUGINS / "hello.py").read_text() == plugin_file("1.0.0")
    assert not list((PLUGINS / ".staging").glob("*.py"))


def test_github_errors_are_shown(client, gh):
    gh.status = 404
    u = client.post("/api/plugins/hello/updates/check").json()["update"]
    assert "Does someone/mv-hello have a published release" in u["error"] and not u["available"]
    assert "GitHub token" in u["error"]  # a private repo answers 404 too
    assert u["alert"]  # the owner has to do something: the chip shows at once
    gh.status = 403
    u = client.post("/api/plugins/hello/updates/check").json()["update"]
    assert "request limit" in u["error"] and "token" in u["error"]
    assert not u["alert"]  # it passes by itself


def _daily():
    from app import plugin_updates
    from app.db import SessionLocal

    with SessionLocal() as db:
        plugin_updates.run_daily(db)


def _later(seconds):
    """Move the saved times back, as if `seconds` had passed."""
    from app.db import SessionLocal, get_setting, set_setting

    with SessionLocal() as db:
        st = get_setting(db, "plugin_updates", {})
        for s in st.values():
            for k in ("checked_at", "failed_since", "retry_at"):
                if s.get(k):
                    s[k] -= seconds
        set_setting(db, "plugin_updates", st)
        db.commit()


def test_a_failed_check_is_tried_again_soon_and_keeps_the_last_answer(client, gh):
    from app import plugin_updates

    _daily()
    good = info(client)["update"]
    assert good["latest"] == "v1.1.0" and good["available"]

    _later(plugin_updates.CHECK_EVERY)  # a day later, GitHub is down
    gh.status = 502
    _daily()
    u = info(client)["update"]
    assert "GitHub answered 502" in u["error"] and not u["alert"]  # one failure: no red chip
    assert u["latest"] == "v1.1.0" and u["available"]  # the last good answer is kept
    assert u["checked_at"] == good["checked_at"] - plugin_updates.CHECK_EVERY  # when it last worked
    assert u["retry_at"] - time.time() == pytest.approx(3600, abs=60)  # in an hour, not a day

    n = len(gh.requests)
    _daily()  # not yet
    assert len(gh.requests) == n
    _later(3600)
    _daily()  # an hour later: tried again, and the next try is two hours away
    assert len(gh.requests) == n + 1
    assert info(client)["update"]["retry_at"] - time.time() == pytest.approx(7200, abs=60)

    _later(plugin_updates.CHECK_EVERY)  # failing for a day: now it's worth a chip
    assert info(client)["update"]["alert"]

    gh.status = 200  # it works again: the chip goes
    _daily()
    u = info(client)["update"]
    assert u["error"] is None and not u["alert"] and u["retry_at"] is None
    assert time.time() - u["checked_at"] < 60
    gh.status = 502  # the next failure starts over: one short failure, no chip
    _later(plugin_updates.CHECK_EVERY)
    _daily()
    assert not info(client)["update"]["alert"]


def test_an_old_saved_failure_is_tried_again(client, gh):
    from app.db import SessionLocal, set_setting

    with SessionLocal() as db:  # saved by an earlier version: an error, checked_at, no retry time
        set_setting(db, "plugin_updates", {"hello": {"checked_at": time.time(), "error": "Could not check"}})
        db.commit()
    _daily()
    assert len(gh.requests) == 1 and info(client)["update"]["error"] is None


def test_the_request_limit_stops_the_run_until_it_resets(client, gh):
    from app import plugin_updates

    gh.status = 403
    gh.headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 1800)}
    _daily()
    assert len(gh.requests) == 1
    u = info(client)["update"]
    assert u["retry_at"] - time.time() == pytest.approx(1800, abs=60)
    assert plugin_updates.paused_until == u["retry_at"]

    # other plugins aren't checked in the same run, nor in the next ones before the reset
    from app.db import SessionLocal, set_setting

    with SessionLocal() as db:
        set_setting(db, "plugin_updates", {})  # even "hello" counts as never checked now
        db.commit()
    _daily()
    assert len(gh.requests) == 1

    gh.status, gh.headers = 429, {"retry-after": "120"}
    plugin_updates.paused_until = 0.0  # the reset time is past
    _daily()
    assert len(gh.requests) == 2
    assert plugin_updates.paused_until - time.time() == pytest.approx(120, abs=30)

    # a token is another limit: the pause ends
    client.put("/api/plugins/github-token", json={"token": "abc"})
    assert plugin_updates.paused_until == 0.0
    client.put("/api/plugins/github-token", json={"token": ""})


def test_daily_check_only_looks(client, gh):
    from app import plugin_updates
    from app.db import SessionLocal

    gh.files["v1.1.0"] = plugin_file("1.1.0")
    with SessionLocal() as db:
        plugin_updates.run_daily(db)
    assert info(client)["version"] == "1.0.0" and info(client)["update"]["available"]
    assert not [u for u in gh.requests if httpx.URL(u).host == "raw.githubusercontent.com"]  # nothing downloaded
    with SessionLocal() as db:  # checked less than a day ago: GitHub isn't asked again
        before = len(gh.requests)
        plugin_updates.run_daily(db)
    assert gh.requests[before:] == []


def test_skip_a_version(client, gh):
    client.post("/api/plugins/hello/updates/check")
    u = client.post("/api/plugins/hello/updates/skip").json()["update"]
    assert u["available"] and u["skipped"] and u["latest"] == "v1.1.0"
    # checking again doesn't bring the skipped version back
    assert client.post("/api/plugins/hello/updates/check").json()["update"]["skipped"]
    # "Show it again"
    assert not client.delete("/api/plugins/hello/updates/skip").json()["update"]["skipped"]
    client.post("/api/plugins/hello/updates/skip")
    # a newer release is offered again
    gh.tag = "v1.2.0"
    u = client.post("/api/plugins/hello/updates/check").json()["update"]
    assert u["latest"] == "v1.2.0" and u["available"] and not u["skipped"]
    # a skipped version can still be installed: nothing stops the owner from changing their mind
    gh.files["v1.2.0"] = plugin_file("1.2.0")
    client.post("/api/plugins/hello/updates/skip")
    assert client.post("/api/plugins/hello/updates/install").status_code == 200
    assert info(client)["version"] == "1.2.0" and not info(client)["update"]["skipped"]


def test_only_plugins_with_a_repo_in_the_plugins_folder(client, gh):
    from app import plugin_updates
    from app.plugins import Plugin, manager

    builtin = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "anilist")
    assert builtin["update"]["supported"] is False
    assert client.post("/api/plugins/anilist/updates/check").status_code == 400
    assert client.post("/api/plugins/missing/updates/check").status_code == 404

    class NoRepo(Plugin):
        id = "no-repo"

    manager.plugins["no-repo"] = NoRepo()
    manager.paths["no-repo"] = PLUGINS / "no_repo.py"
    try:
        assert plugin_updates.path_of(manager.plugins["no-repo"]) is None
    finally:
        del manager.plugins["no-repo"], manager.paths["no-repo"]


# ---------------- folder plugins (plugins/<name>/__init__.py), from the release's source zip

PKG = "hellopkg"


def pkg_files(version, plugin_id="hellopkg"):
    """A folder plugin whose version lives in a module of its own, so an update shows whether that
    module was loaded fresh too."""
    return {
        "__init__.py": (
            f"from app.plugins import Plugin\nfrom . import core\n"
            f'class HelloPkg(Plugin):\n    id = "{plugin_id}"\n    name = "Hello folder"\n'
            f'    version = core.VERSION\n    repo = "{REPO}"\n'
        ),
        "core.py": f'VERSION = "{version}"\n',
    }


def source_zip(files, root=f"{PKG}/", extra=None):
    """What GitHub's zipball answers: the repo at the tag under one top folder."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("someone-mv-hello-abc123/README.md", "readme")
        for name, text in files.items():
            z.writestr(f"someone-mv-hello-abc123/{root}{name}", text)
        for name, text in (extra or {}).items():
            z.writestr(name, text)
    return buf.getvalue()


class FakeGitHubZip(FakeGitHub):
    """Also answers zipball (redirected to codeload, like GitHub) and remembers the auth it got."""

    def __init__(self):
        super().__init__()
        self.zips, self.auth = {}, {}

    def __call__(self, request: httpx.Request):
        self.auth[request.url.host] = request.headers.get("authorization")
        if request.url.host == "api.github.com" and "/zipball/" in request.url.path:
            self.requests.append(str(request.url))
            if (r := self.refused(request)) is not None:
                return r
            tag = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(302, headers={"location": f"https://codeload.github.com/zip/{tag}?token=tmp"})
        if request.url.host == "codeload.github.com":
            self.requests.append(str(request.url))
            tag = request.url.path.rsplit("/", 1)[1]
            if tag not in self.zips:
                return httpx.Response(404)
            return httpx.Response(200, content=self.zips[tag])
        return super().__call__(request)


def write_pkg(files):
    import shutil

    shutil.rmtree(PLUGINS / PKG, ignore_errors=True)
    (PLUGINS / PKG).mkdir()
    for name, text in files.items():
        (PLUGINS / PKG / name).write_text(text)


@pytest.fixture()
def ghz(client):
    import shutil

    from app import plugin_updates
    from app.db import SessionLocal, set_setting

    write_pkg(pkg_files("1.0.0"))
    with SessionLocal() as db:
        set_setting(db, "plugin_updates", {})
        set_setting(db, plugin_updates.TOKEN_KEY, "")
        db.commit()
    client.post("/api/plugins/reload")
    fake = FakeGitHubZip()
    old, plugin_updates.transport = plugin_updates.transport, httpx.MockTransport(fake)
    plugin_updates.paused_until = plugin_updates.token_paused_until = 0.0
    yield fake
    plugin_updates.transport = old
    plugin_updates.paused_until = plugin_updates.token_paused_until = 0.0
    shutil.rmtree(PLUGINS / PKG, ignore_errors=True)
    for d in (PLUGINS / ".backup").glob(f"{PKG}-*"):
        shutil.rmtree(d, ignore_errors=True)
    with SessionLocal() as db:
        set_setting(db, plugin_updates.TOKEN_KEY, "")
        db.commit()
    client.post("/api/plugins/reload")


def pkg_info(client):
    return next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "hellopkg")


def test_folder_plugin_updates_from_the_source_zip(client, ghz):
    assert pkg_info(client)["update"]["supported"]
    client.post("/api/plugins/hellopkg/updates/check")
    ghz.zips["v1.1.0"] = source_zip(
        pkg_files("1.1.0"),
        extra={
            f"someone-mv-hello-abc123/{PKG}/.secret": "left out",
            f"someone-mv-hello-abc123/{PKG}/__pycache__/x.pyc": "left out",
            "someone-mv-hello-abc123/../escape.py": "left out",
        },
    )
    r = client.post("/api/plugins/hellopkg/updates/install")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Hello folder updated from 1.0.0 to 1.1.0"
    # core.py was loaded fresh: the version comes from it
    assert pkg_info(client)["version"] == "1.1.0" and not pkg_info(client)["update"]["available"]
    assert sorted(x.name for x in (PLUGINS / PKG).iterdir() if x.name != "__pycache__") == ["__init__.py", "core.py"]
    assert not (PLUGINS / "escape.py").exists()
    assert (PLUGINS / ".backup" / f"{PKG}-1.0.0" / "core.py").read_text() == pkg_files("1.0.0")["core.py"]
    assert not list((PLUGINS / ".staging").glob(f"{PKG}*"))
    assert ghz.auth["api.github.com"] is None  # no token saved: nothing sent


def test_folder_plugin_that_is_the_whole_repo(client, ghz):
    client.post("/api/plugins/hellopkg/updates/check")
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"), root="")
    assert client.post("/api/plugins/hellopkg/updates/install").status_code == 200
    assert pkg_info(client)["version"] == "1.1.0"
    assert (PLUGINS / PKG / "README.md").exists()


def test_a_broken_link_in_the_folder_doesnt_stop_the_update(client, ghz):
    import os

    try:
        os.symlink(PLUGINS / PKG / "gone", PLUGINS / PKG / "link")
    except OSError:
        pytest.skip("can't make symlinks here")
    client.post("/api/plugins/hellopkg/updates/check")
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"))
    r = client.post("/api/plugins/hellopkg/updates/install")
    assert r.status_code == 200, r.text
    assert pkg_info(client)["version"] == "1.1.0"
    assert (PLUGINS / ".backup" / f"{PKG}-1.0.0" / "link").is_symlink()


def test_bad_folder_downloads_change_nothing(client, ghz):
    client.post("/api/plugins/hellopkg/updates/check")
    for zip_, why in (
        (source_zip(pkg_files("1.1.0"), root="other/"), "no hellopkg/ folder"),
        (source_zip(pkg_files("1.1.0", plugin_id="else")), "has no plugin 'hellopkg'"),
        (source_zip({"__init__.py": "raise RuntimeError('boom')"}), "doesn't load"),
        (b"not a zip", "isn't a zip"),
        (None, "Could not download"),
    ):
        ghz.zips.pop("v1.1.0", None)
        if zip_ is not None:
            ghz.zips["v1.1.0"] = zip_
        r = client.post("/api/plugins/hellopkg/updates/install", json={"accept_permissions": [UNREADABLE]})
        assert r.status_code == 400 and why in r.json()["detail"], r.text
        assert pkg_info(client)["version"] == "1.0.0"
    assert not list((PLUGINS / ".staging").glob(f"{PKG}*"))


def test_private_repo_token(client, ghz, monkeypatch):
    assert client.get("/api/plugins").json()["github_token"] == ""
    monkeypatch.setenv("GITHUB_TOKEN", "env-token")
    assert client.get("/api/plugins").json()["github_token"] == "env"
    r = client.put("/api/plugins/github-token", json={"token": " secret-token "})
    assert r.json() == {"github_token": "settings"}  # where it comes from, never the token
    assert "secret-token" not in client.get("/api/plugins").text

    ghz.private = True
    client.post("/api/plugins/hellopkg/updates/check")
    assert ghz.auth["api.github.com"] == "Bearer secret-token"  # the saved one wins over the variable
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"))
    assert client.post("/api/plugins/hellopkg/updates/install").status_code == 200
    assert ghz.auth["codeload.github.com"] is None  # not passed on to the redirect

    client.put("/api/plugins/github-token", json={"token": ""})
    assert client.get("/api/plugins").json()["github_token"] == "env"
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert "refused the token" in u["error"] and u["alert"]  # "env-token" isn't the right one


def _state(plugin_id):
    from app import plugin_updates
    from app.db import SessionLocal

    with SessionLocal() as db:
        return plugin_updates._states(db).get(plugin_id, {})


def test_a_public_repo_never_gets_the_token(client, ghz):
    client.put("/api/plugins/github-token", json={"token": "secret-token"})
    client.post("/api/plugins/hellopkg/updates/check")
    assert ghz.auth["api.github.com"] is None
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"))
    assert client.post("/api/plugins/hellopkg/updates/install").status_code == 200
    assert ghz.auth["api.github.com"] is None and ghz.auth["codeload.github.com"] is None
    assert not _state("hellopkg").get("private")

    # a bad token doesn't break it: GitHub would refuse it even for a public repo
    client.put("/api/plugins/github-token", json={"token": "expired"})
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert u["error"] is None and ghz.auth["api.github.com"] is None


def test_a_private_repo_is_remembered(client, ghz):
    client.put("/api/plugins/github-token", json={"token": "secret-token"})
    ghz.private = True
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert u["error"] is None and u["latest"] == "v1.1.0"
    latest = f"https://api.github.com/repos/{REPO}/releases/latest"
    # without, the repo itself (not public), then with
    assert ghz.requests[-3:] == [latest, f"https://api.github.com/repos/{REPO}", latest]
    assert _state("hellopkg")["private"] is True

    # later requests send the token at once: the check, the releases list and the download
    ghz.requests.clear()
    client.post("/api/plugins/hellopkg/updates/check")
    assert len(ghz.requests) == 1 and ghz.auth["api.github.com"] == "Bearer secret-token"
    ghz.releases = [{"tag_name": "v1.1.0", "published_at": "2026-01-01T00:00:00Z"}]
    ghz.requests.clear()
    r = client.get("/api/plugins/hellopkg/updates/releases")
    assert r.status_code == 200 and len(ghz.requests) == 1
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"))
    ghz.requests.clear()
    assert client.post("/api/plugins/hellopkg/updates/install").status_code == 200
    assert [u.split("/")[2] for u in ghz.requests] == ["api.github.com", "codeload.github.com"]
    assert ghz.auth["codeload.github.com"] is None
    assert _state("hellopkg")["private"] is True  # an install keeps it

    # no token, or one that can't read it: the 404 text says to add one
    client.put("/api/plugins/github-token", json={"token": ""})
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert "add a GitHub token" in u["error"]

    # made public: asked without the token again, and the mark goes
    client.put("/api/plugins/github-token", json={"token": "expired"})
    ghz.private = False
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert u["error"] is None and ghz.auth["api.github.com"] is None
    assert not _state("hellopkg").get("private")


def test_a_public_repos_404_keeps_its_reason(client, ghz):
    # no release (or no such file): a public repo's 404, not a reason to send the token
    client.put("/api/plugins/github-token", json={"token": "expired"})
    orig = ghz.__call__

    def no_release(request):
        if request.url.path.endswith("/releases/latest"):
            ghz.requests.append(str(request.url))
            ghz.auth[request.url.host] = request.headers.get("authorization")
            return httpx.Response(404, json={"message": "Not Found"})
        return orig(request)

    from app import plugin_updates

    plugin_updates.transport = httpx.MockTransport(no_release)
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert "have a published release" in u["error"] and "refused the token" not in u["error"]
    assert ghz.auth["api.github.com"] is None  # the token was never sent
    assert not _state("hellopkg").get("private")


def test_the_token_gets_past_the_limit_without_it(client, ghz):
    from app import plugin_updates

    client.put("/api/plugins/github-token", json={"token": "secret-token"})
    ghz.limited = True
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert u["error"] is None and ghz.auth["api.github.com"] == "Bearer secret-token"
    assert not _state("hellopkg").get("private")  # the token only got past the limit
    assert plugin_updates.paused_until == 0.0

    # a bad token doesn't help: the limit is what's shown, and only the run without the token pauses
    client.put("/api/plugins/github-token", json={"token": "expired"})
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert "request limit" in u["error"] and "refused" not in u["error"]
    assert plugin_updates.paused_until > time.time() and plugin_updates.token_paused_until == 0.0


def test_a_private_repos_refused_token_isnt_hidden_by_the_limit(client, ghz):
    client.put("/api/plugins/github-token", json={"token": "expired"})
    from app import plugin_updates
    from app.db import SessionLocal

    with SessionLocal() as db:
        plugin_updates._update_state(db, "hellopkg", private=True)
    ghz.private = ghz.limited = True
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert "refused the token" in u["error"] and u["alert"]
    assert plugin_updates.paused_until == 0.0


def test_a_403_to_the_token_says_so(client, ghz):
    client.put("/api/plugins/github-token", json={"token": "secret-token"})
    ghz.private = True
    client.post("/api/plugins/hellopkg/updates/check")
    assert _state("hellopkg")["private"] is True
    ghz.status = 403
    u = client.post("/api/plugins/hellopkg/updates/check").json()["update"]
    assert "to the GitHub token" in u["error"] and "60 requests" not in u["error"]
    from app import plugin_updates

    assert plugin_updates.token_paused_until > time.time() and plugin_updates.paused_until == 0.0


def test_each_limit_pauses_only_its_own_checks(client, ghz):
    from app import plugin_updates
    from app.db import SessionLocal

    client.put("/api/plugins/github-token", json={"token": "secret-token"})
    with SessionLocal() as db:
        plugin_updates._update_state(db, "hellopkg", private=True)
    ghz.private = True
    plugin_updates.paused_until = time.time() + 1800  # the limit without the token
    with SessionLocal() as db:
        plugin_updates.run_daily(db)
    assert ghz.auth["api.github.com"] == "Bearer secret-token"  # the private plugin was checked
    assert _state("hellopkg")["checked_at"]

    plugin_updates.token_paused_until = time.time() + 1800  # both: nothing is asked
    ghz.requests.clear()
    with SessionLocal() as db:
        plugin_updates._update_state(db, "hellopkg", checked_at=0)
        plugin_updates.run_daily(db)
    assert ghz.requests == []


def test_reload_loads_a_folder_plugins_modules_fresh(client, ghz):
    """Reload plugins after changing a folder plugin's inner module uses the new code."""
    (PLUGINS / PKG / "core.py").write_text('VERSION = "9.9.10"\n')  # another size: no stale .pyc
    client.post("/api/plugins/reload")
    assert pkg_info(client)["version"] == "9.9.10"


def test_folder_plugin_restores_its_previous_version(client, ghz):
    client.post("/api/plugins/hellopkg/updates/check")
    ghz.zips["v1.1.0"] = source_zip(pkg_files("1.1.0"))
    client.post("/api/plugins/hellopkg/updates/install")
    assert pkg_info(client)["update"]["backups"] == ["1.0.0"]
    r = client.post("/api/plugins/hellopkg/updates/restore", json={"version": "1.0.0"})
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Hello folder went back from 1.1.0 to 1.0.0"
    assert pkg_info(client)["version"] == "1.0.0"  # core.py was loaded fresh again
    assert (PLUGINS / PKG / "core.py").read_text() == pkg_files("1.0.0")["core.py"]
    assert (PLUGINS / ".backup" / f"{PKG}-1.1.0" / "core.py").read_text() == pkg_files("1.1.0")["core.py"]


# ---------------- going back to an earlier version


def test_restore_the_previous_version(client, gh):
    client.post("/api/plugins/hello/updates/check")
    assert info(client)["update"]["backups"] == []
    gh.files["v1.1.0"] = plugin_file("1.1.0")
    client.post("/api/plugins/hello/updates/install")
    assert info(client)["update"]["backups"] == ["1.0.0"]

    before = len(gh.requests)
    r = client.post("/api/plugins/hello/updates/restore", json={"version": "1.0.0"})
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Hello went back from 1.1.0 to 1.0.0"
    assert gh.requests[before:] == []  # from plugins/.backup, no download
    assert (PLUGINS / "hello.py").read_text() == plugin_file("1.0.0")
    u = info(client)["update"]
    assert info(client)["version"] == "1.0.0" and u["backups"] == ["1.1.0"]  # forward again, the same way
    # the version left isn't offered again, even after a check
    assert u["available"] and u["skipped"]
    assert client.post("/api/plugins/hello/updates/check").json()["update"]["skipped"]
    # ...but a newer one is
    gh.tag = "v1.2.0"
    u = client.post("/api/plugins/hello/updates/check").json()["update"]
    assert u["available"] and not u["skipped"]

    assert client.post("/api/plugins/hello/updates/restore", json={"version": "0.9.0"}).status_code == 400
    assert client.post("/api/plugins/hello/updates/restore", json={}).status_code == 400


def test_restore_checks_like_an_update(client, gh):
    from app.plugins import manager

    backup = PLUGINS / ".backup"
    backup.mkdir(exist_ok=True)
    # an old copy asks for a permission the installed version doesn't
    (backup / "hello-0.9.0.py").write_text(plugin_file("0.9.0", permissions=["Reads your files"]))
    (backup / "hello-0.8.0.py").write_text(plugin_file("0.8.0", plugin_id="other"))
    (backup / "hello-0.7.0.py").write_text(plugin_file("0.7.0", broken=True))
    (backup / "hello-world-2.0.py").write_text(plugin_file("2.0", plugin_id="world"))  # another plugin's copy
    assert info(client)["update"]["backups"] == ["0.9.0", "0.8.0", "0.7.0"]

    r = client.post("/api/plugins/hello/updates/restore", json={"version": "0.9.0"})
    assert r.status_code == 409 and r.json()["detail"]["permissions"] == ["Reads your files"]
    other = {"version": "0.8.0", "accept_permissions": [UNREADABLE]}
    assert "no plugin 'hello'" in client.post("/api/plugins/hello/updates/restore", json=other).text
    assert "doesn't load" in client.post("/api/plugins/hello/updates/restore", json={"version": "0.7.0"}).text
    assert manager.plugins["hello"].version == "1.0.0" and (PLUGINS / "hello.py").read_text() == plugin_file("1.0.0")

    r = client.post(
        "/api/plugins/hello/updates/restore", json={"version": "0.9.0", "accept_permissions": ["Reads your files"]}
    )
    assert r.status_code == 200 and info(client)["version"] == "0.9.0"


def test_install_an_earlier_release(client, gh):
    gh.releases = [
        {"tag_name": "v1.2.0-beta", "prerelease": True},
        {"tag_name": "v1.1.0", "published_at": "2026-10-02"},
        {"tag_name": "v1.0.0"},
        {"tag_name": "v0.9.0"},
        {"tag_name": "draft", "draft": True},
    ]
    assert [x["version"] for x in client.get("/api/plugins/hello/updates/releases").json()["releases"]] == [
        "v1.1.0",
        "v1.0.0",
        "v0.9.0",
    ]
    client.post("/api/plugins/hello/updates/check")
    gh.files["v0.9.0"] = plugin_file("0.9.0")
    r = client.post("/api/plugins/hello/updates/install", json={"version": "v0.9.0"})
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Hello went back from 1.0.0 to 0.9.0"
    # 1.0.0 wasn't the newest release, so the newest is still offered
    u = info(client)["update"]
    assert u["available"] and not u["skipped"] and u["backups"] == ["1.0.0"]
    assert client.post("/api/plugins/hello/updates/install", json={"version": "0.9"}).status_code == 400  # installed
    assert client.post("/api/plugins/hello/updates/install", json={"version": "../x"}).status_code == 400
    gh.status = 500
    assert client.get("/api/plugins/hello/updates/releases").status_code == 400


def test_version_compare():
    from app.plugin_updates import version_tuple

    assert version_tuple("v1.2.0") == version_tuple("1.2") == (1, 2)
    assert version_tuple("v1.10.0") > version_tuple("1.9.9")
    assert version_tuple("1.0.1") > version_tuple("1.0")


def test_built_in_plugins_list_their_permissions(client):
    """Built-in plugins aren't updated from GitHub, but they still say what they use."""
    from app.plugin_updates import permissions_of
    from app.plugins import manager

    builtin = [
        p for p in manager.plugins.values() if manager.paths.get(p.id) and "builtin" in manager.paths[p.id].parts
    ]
    assert {p.id for p in builtin} >= {"anilist", "mangaupdates"}
    for p in builtin:
        assert permissions_of(p), f"built-in plugin {p.id} has no permissions"
    shown = {p["id"]: p["permissions"] for p in client.get("/api/plugins").json()["plugins"]}
    assert "Connects to graphql.anilist.co" in shown["anilist"]
