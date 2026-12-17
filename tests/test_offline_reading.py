"""Offline reading (#406): the service worker, and progress sent back only forward."""

API = "/api/plugins/offline-reading/api"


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
