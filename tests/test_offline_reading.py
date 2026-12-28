"""Offline reading (#406): the service worker, and progress sent back only forward."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

API = "/api/plugins/offline-reading/api"
SW = Path(__file__).parent.parent / "app" / "plugins" / "builtin" / "offline_reading" / "sw.js"


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_service_worker_when_only_the_server_is_gone():
    """The device is online, but a reverse proxy answers for a MangaVibe that's down (#536)."""
    script = Path(__file__).parent / "offline_sw.js"
    r = subprocess.run(["node", str(script), str(SW)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["up"] == "200 new" and got["upOther"] is None  # there: from the server, the rest left alone
    assert got["502"] == got["503"] == got["504"] == "200 app"  # the kept app, not the proxy's page
    assert got["told"] == 1  # the page hears it once
    assert got["script"] == "200 script" and got["book"] == "200 book"
    assert got["notSaved"] == got["other"] == got["write"] == "error"  # at once, nothing to wait for
    assert got["health"] == '200 {"ok":true}' and got["backOther"] is None  # back: the rest is left alone again
    # a slow or broken answer while the server is there: a copy for that request, nothing else changes
    assert got["slowSaved"] == got["brokenSaved"] == "200 book"
    assert got["slowPage"] == got["slowUnsaved"] == "200 slow"  # no copy, or maybe another version's: waited for
    assert got["stillUp"] is None and got["toldSlow"] == 1
    assert got["hang"] == "200 script" and got["hangTook"] < 30000 and got["hangOther"] == "error"
    assert got["longWrite"] == "200 done"  # not cut off, or it would be done twice
    # reading is kept to be sent; Mark unread fails, as only forward is sent later
    assert json.loads(got["read"].removeprefix("200 "))["offline"] is True
    assert got["unread"] == got["unreadInReader"] == "error" and got["waiting"] == [4]
    assert got["flushDown"] == {"flushed": 0, "left": True} and got["flushUp"] == {"flushed": 1, "left": False}
    assert got["unreadBack"] == "200 new" and got["askedFirst"] == "/api/health"
    assert got["waitingAfter"] == 0  # what waited is from before Mark unread
    assert got["proxy404"] == []  # a proxy's 404 removes nothing
    assert got["off"] == ["mv-offline", "mv-offline-books", "mv-offline-queue", "mv-shell"]


def test_service_worker_is_served_for_the_whole_app(client):
    r = client.get(f"{API}/sw.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/javascript")
    assert r.headers["service-worker-allowed"] == "/" and r.headers["cache-control"] == "no-cache"
    assert "mv-offline" in r.text and "only_forward" in r.text


def test_progress_only_forward(client):
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    book = next(b for b in client.get(f"/api/series/{sid}/books").json() if b["page_count"] >= 5)
    url = f"/api/books/{book['id']}/progress"
    try:
        client.put(url, json={"page": 3, "reader": True})
        # an older page read offline doesn't move it back
        assert client.put(url, json={"page": 1, "reader": True, "only_forward": True}).json()["page"] == 3
        assert client.get(url).json()["page"] == 3
        # a later one does
        assert client.put(url, json={"page": 4, "reader": True, "only_forward": True}).json()["page"] == 4
        # finished offline: read; then nothing offline unreads it
        last = book["page_count"] - 1
        done = {"page": last, "completed": True, "reader": True, "only_forward": True}
        assert client.put(url, json=done).json()["completed"]
        kept = client.put(url, json={"page": 2, "reader": True, "only_forward": True}).json()
        assert (kept["page"], kept["completed"], kept["saved"]) == (last, True, False)
        # without only_forward, the reader's own saves still go back (a re-read)
        assert client.put(url, json={"page": 1, "reader": True}).json()["page"] == 1
    finally:
        client.put(url, json={"page": 0, "completed": False})
