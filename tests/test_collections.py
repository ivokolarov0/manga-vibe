"""Collections and reading lists (#392)."""

from app.db import SessionLocal
from app.plugins.builtin.collections import store

API = "/api/plugins/collections/api"


def series_ids(client):
    return {s["title"]: s["id"] for s in client.get("/api/series", params={"limit": 200}).json()["items"]}


def clean():
    with SessionLocal() as db:
        store.ensure_tables(db)
        db.execute(store.items.delete())
        db.execute(store.lists.delete())
        db.commit()


def test_a_collection_shows_like_the_library(client):
    clean()
    ids = series_ids(client)
    hana, other = ids["Hana to Akuma"], next(v for k, v in ids.items() if k != "Hana to Akuma")
    try:
        c = client.post(f"{API}/lists", json={"kind": "collection", "name": "  Picks  ", "ids": [hana]}).json()
        assert c["name"] == "Picks" and c["count"] == 1 and c["cover"] and c["mine"]
        assert client.post(f"{API}/lists/{c['id']}/items", json={"ids": [hana, other, 999999]}).json() == {
            "added": 1,
            "skipped": 2,
            "ids": [other],
        }  # one already in it, one that doesn't exist
        # the library with ?collection= shows only its series
        shown = {s["id"] for s in client.get("/api/series", params={"collection": c["id"]}).json()["items"]}
        assert shown == {hana, other}
        assert client.get("/api/series", params={"collection": 999}).json()["items"] == []
        assert client.get("/api/series", params={"collection": "²"}).json()["items"] == []  # not a number
        # the series page's menu, taking out, the cover
        menu = client.get(f"{API}/series/{other}/collections").json()
        assert menu == [{"id": c["id"], "name": "Picks", "has": True, "cover": False}]
        changed = client.patch(f"{API}/lists/{c['id']}", json={"cover_series_id": other}).json()
        assert changed["cover_series_id"] == other
        assert client.post(f"{API}/lists/{c['id']}/items/remove", json={"ids": [other]}).json() == {"removed": 1}
        assert client.get(f"{API}/lists/{c['id']}").json()["series"] == [hana]
        # renaming, sharing, deleting; names are checked
        assert client.patch(f"{API}/lists/{c['id']}", json={"name": "Best", "shared": True}).json()["shared"] is True
        assert client.post(f"{API}/lists", json={"kind": "collection", "name": "   "}).status_code == 400
        assert client.post(f"{API}/lists", json={"kind": "shelf", "name": "x"}).status_code == 422
        assert client.delete(f"{API}/lists/{c['id']}").json() == {"ok": True}
        assert client.get(f"{API}/lists").json() == []
    finally:
        clean()


def test_someone_elses_list(client):
    """Another person's list: hidden unless shared, and never changed by anyone else."""
    clean()
    with SessionLocal() as db:
        private = store.create(db, 77, "collection", "Theirs")
        shared = store.create(db, 77, "collection", "Shared", shared=True)
        db.commit()
    try:
        names = [x["name"] for x in client.get(f"{API}/lists").json()]
        assert names == ["Shared"]
        assert client.get(f"{API}/lists/{private}").status_code == 404
        assert client.get(f"{API}/lists/{shared}").json()["mine"] is False
        assert client.patch(f"{API}/lists/{shared}", json={"name": "Mine now"}).status_code == 403
        assert client.post(f"{API}/lists/{shared}/items", json={"ids": [1]}).status_code == 403
        assert client.get("/api/series", params={"collection": private}).json()["items"] == []
    finally:
        clean()


def test_a_reading_list_goes_on_in_its_own_order(client):
    clean()
    ids = series_ids(client)
    hana = client.get(f"/api/series/{ids['Hana to Akuma']}/books").json()
    b = client.get(f"/api/series/{ids['Series B']}/books").json()
    a1, a2, b1 = hana[0]["id"], hana[1]["id"], b[0]["id"]
    try:
        crossover = client.post(f"{API}/lists", json={"kind": "list", "name": "Crossover", "ids": [a2, b1, a1]}).json()
        full = client.get(f"{API}/lists/{crossover['id']}").json()
        assert [x["id"] for x in full["books"]] == [a2, b1, a1]
        assert full["books"][1]["series_title"] and "completed" in full["books"][0]
        # the reader with ?list= goes through the list, not the series
        mid = client.get(f"/api/books/{b1}", params={"list": crossover["id"]}).json()
        assert mid["prev"]["id"] == a2 and mid["next"]["id"] == a1 and mid["keep"] == f"list={crossover['id']}"
        assert "Crossover" in mid["follows"] and " · " in mid["next"]["label"] and " · " in mid["prev"]["label"]
        last = client.get(f"/api/books/{a1}", params={"list": crossover["id"]}).json()
        assert last["next"] is None and last["follows"]
        # without the list (or a book not in it): the series' order as before
        plain = client.get(f"/api/books/{a1}").json()
        assert plain["keep"] == "" and plain["follows"] == "" and plain["next"]["id"] == a2
        assert client.get(f"/api/books/{hana[2]['id']}", params={"list": crossover["id"]}).json()["keep"] == ""
        # reordering
        items = [x["item"] for x in full["books"]]
        client.put(f"{API}/lists/{crossover['id']}/order", json={"items": [items[2], items[0], items[1]]})
        assert [x["id"] for x in client.get(f"{API}/lists/{crossover['id']}").json()["books"]] == [a1, a2, b1]
        menu = client.get(f"{API}/books/{b1}/lists").json()
        assert menu == [{"id": crossover["id"], "name": "Crossover", "has": True}]
        # a book hidden since: off the list's page, and the reader steps over it
        client.patch(f"/api/books/{a2}", json={"hidden": True})
        assert [x["id"] for x in client.get(f"{API}/lists/{crossover['id']}").json()["books"]] == [a1, b1]
        assert client.get(f"/api/books/{a1}", params={"list": crossover["id"]}).json()["next"]["id"] == b1
    finally:
        client.patch(f"/api/books/{a2}", json={"hidden": False})
        clean()


def test_a_removed_account_takes_its_lists(client):
    from app import users

    clean()
    with SessionLocal() as db:
        lid = store.create(db, 77, "list", "Gone")
        store.add(db, lid, "list", [1])
        db.commit()
        users.forget(db, 77)
        db.commit()
        assert store.get(db, lid) is None and store.entries(db, lid) == []
    clean()
