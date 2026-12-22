"""What every answer tells the browser (#550) and downloads that stop at a size (#551)."""

import gzip
import io
import tarfile

import httpx
import pytest

from app import config, updater
from app.metadata import http
from app.security_headers import frame_ancestors

URL = "https://covers.example/a.jpg"


# ---------------------------------------------------------------- headers


@pytest.mark.parametrize(
    "path", ["/", "/api/health", "/api/nothing-here", "/static/js/common.js", "/static/css/main.css", "/custom.css"]
)
def test_every_answer_has_them(client, path):
    r = client.get(path)
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"
    page = r.headers["content-type"].startswith("text/html")
    assert page == (path == "/")
    assert ("content-security-policy" in r.headers) == ("content-security-policy-report-only" in r.headers) == page


def test_the_guards_answers_too(client):
    r = client.put("/api/settings", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and r.headers["x-content-type-options"] == "nosniff"
    r = client.get("/", headers={"Host": "evil.example"})
    assert r.status_code == 403 and r.headers["content-security-policy"].startswith("frame-ancestors ")


def test_scripts_and_styles_say_what_they_are(client):
    """With nosniff the browser runs no script and takes no style that says it's something else."""
    assert client.get("/static/js/common.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/static/css/main.css").headers["content-type"].startswith("text/css")


def test_only_the_frame_rule_is_enforced(client):
    r = client.get("/", headers={"Host": "nas:8090"})
    policy = r.headers["content-security-policy"]
    assert policy == f"frame-ancestors {frame_ancestors('nas:8090')}" and ";" not in policy
    assert "script-src" in r.headers["content-security-policy-report-only"]


def test_who_may_show_the_page_in_a_frame(monkeypatch):
    monkeypatch.setattr(config, "FRAME_SITES", [])
    asked = frame_ancestors("192.168.1.5:8090").split()
    assert asked[:2] == ["'self'", "http://192.168.1.5:*"]  # another app on the same server
    assert "http://*.home.arpa:*" in asked and "http://*.local:*" in asked
    assert not any("ts.net" in s or "fritz.box" in s for s in asked)  # can be public websites
    # a Host that isn't a plain name puts nothing in the header
    for odd in ("", "a b", "x; script-src *", "x,y", "[fe80::1]:8090"):
        assert frame_ancestors(odd).split()[1].startswith("http://*."), odd
    monkeypatch.setattr(config, "FRAME_SITES", ["https://home.example.com"])
    assert frame_ancestors("nas").split()[-1] == "https://home.example.com"
    monkeypatch.setattr(config, "FRAME_SITES", ["*"])
    assert frame_ancestors("nas") == "*"


# ---------------------------------------------------------------- downloads


@pytest.fixture
def site(monkeypatch):
    """site(answer) answers every request with answer(); the list it gives has the requests."""

    def put(answer) -> list:
        asked: list = []

        def handler(req):
            asked.append(req)
            return answer()

        monkeypatch.setattr(http, "transport", httpx.MockTransport(handler))
        return asked

    return put


def endless(sent):
    """A site that never stops sending."""

    def body():
        while True:
            sent.append(1)
            yield b"x" * 100_000

    return body()


def test_a_download_stops_at_the_limit(site):
    sent: list = []
    asked = site(lambda: httpx.Response(200, content=endless(sent)))
    with pytest.raises(http.ProviderError, match=r"covers\.example sent a file larger than 1 MB"):
        http.get_bytes(URL, limit=1024 * 1024)
    assert len(sent) < 15  # not much more than the limit was read
    assert len(asked) == 1  # and it isn't asked for again


def test_a_size_said_first_stops_it_at_once(site):
    sent: list = []
    site(lambda: httpx.Response(200, headers={"Content-Length": str(10**12)}, content=endless(sent)))
    with pytest.raises(http.ProviderError, match="larger than 32 MB"):
        http.get_bytes(URL)
    assert not sent


def test_a_small_file_that_unpacks_to_a_huge_one(site):
    packed = gzip.compress(b"\0" * 5_000_000)
    assert len(packed) < 10_000
    site(lambda: httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=packed))
    with pytest.raises(http.ProviderError, match="larger than"):
        http.get_bytes(URL, limit=1_000_000)
    assert http.get_bytes(URL) == b"\0" * 5_000_000  # unpacked once, not twice


def test_downloads_are_otherwise_as_before(site):
    site(lambda: httpx.Response(200, content=b"cover"))
    assert http.get_bytes(URL, limit=5) == b"cover"
    # refused: with its status and reason
    asked = site(lambda: httpx.Response(404, json={"message": "no such cover"}))
    with pytest.raises(http.ProviderError, match="answered 404: no such cover") as e:
        http.get_bytes(URL)
    assert e.value.status == 404 and len(asked) == 1
    # a refusal that goes on forever is a refusal too
    site(lambda: httpx.Response(404, content=endless([])))
    with pytest.raises(http.ProviderError, match="answered 404"):
        http.get_bytes(URL, limit=1000)
    # busy: asked again, and the answer after it counts
    answers = [httpx.Response(200, content=b"now"), httpx.Response(429, headers={"Retry-After": "7"})]
    asked = site(lambda: answers.pop())
    assert http.get_bytes(URL) == b"now" and len(asked) == 2


def test_the_apps_update_has_a_limit(monkeypatch, tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("manga-vibe-x/app/main.py")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"x\n"))
    answer = lambda req: httpx.Response(200, content=buf.getvalue())
    monkeypatch.setattr(updater, "_client", lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    updater._download("1" * 40, tmp_path)
    assert (tmp_path / "app" / "main.py").read_bytes() == b"x\n"
    monkeypatch.setattr(updater, "MAX_DOWNLOAD", 10)
    with pytest.raises(RuntimeError, match="larger than"):
        updater._download("1" * 40, tmp_path)
