"""Wide pages (#398): a double page served as one of its halves, or turned a quarter."""

import io
import zipfile

from PIL import Image

from app import images


def spread(size=(1200, 800)):
    """A double page: red left half, blue right half, a green strip along the top."""
    im = Image.new("RGB", size, (220, 30, 30))
    w, h = size
    im.paste((30, 30, 220), (w // 2, 0, w, h))
    im.paste((30, 200, 30), (0, 0, w, 40))
    return im


def png(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def colour(im, x, y):
    r, g, b = im.convert("RGB").getpixel((x, y))
    return "red" if r > 150 and b < 100 else "blue" if b > 150 and r < 100 else "green" if g > 150 else "?"


def test_halves_and_turn():
    data = png(spread())
    for half, want in (("left", "red"), ("right", "blue")):
        with Image.open(io.BytesIO(images.resize(data, 4000, view=images.PageView(half=half)))) as im:
            assert im.size == (600, 800) and colour(im, 300, 400) == want
    with Image.open(io.BytesIO(images.resize(data, 4000, view=images.PageView(turn=True)))) as im:
        # a quarter clockwise: upright, the top strip now down the right side, the left half on top
        assert im.size == (800, 1200)
        assert colour(im, 790, 600) == "green" and colour(im, 300, 200) == "red" and colour(im, 300, 1000) == "blue"
    # the width asked for is the result's
    with Image.open(io.BytesIO(images.resize(data, 300, view=images.PageView(half="left")))) as im:
        assert im.size == (300, 400)


def test_jpeg_half_is_decoded_big_enough():
    buf = io.BytesIO()
    spread((2400, 1600)).save(buf, "JPEG", quality=90)
    with Image.open(io.BytesIO(images.resize(buf.getvalue(), 1000, view=images.PageView(half="right")))) as im:
        assert im.width == 1000  # not the 600 a draft for 1000 of the whole page would leave
    with Image.open(io.BytesIO(images.resize(buf.getvalue(), 1000, view=images.PageView(turn=True)))) as im:
        assert im.width == 1000


def test_page_endpoint(client):
    from app.scanner import walker
    from tests.conftest import TMP

    folder = TMP / "manga" / "Wide Test"
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / "Wide Test v01.cbz", "w") as z:
        z.writestr("p1.png", png(spread()))
    walker.scan_all()
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Wide Test"}).json()["items"])
    book = client.get(f"/api/series/{sid}/books").json()[0]["id"]
    url = f"/api/books/{book}/pages/0"
    tags = set()
    for q, size in (
        ("?w=1200", (1200, 800)),
        ("?w=1200&half=right", (600, 800)),
        ("?half=left", (600, 800)),
        ("?w=800&turn=true", (800, 1200)),
        ("?w=1200&half=left&crop=all", (600, 800)),
    ):
        r = client.get(url + q)
        assert r.status_code == 200, q
        tags.add(r.headers["etag"])
        with Image.open(io.BytesIO(r.content)) as im:
            assert im.size == size, q
    assert len(tags) == 5
    assert client.get(url + "?w=800&half=middle").status_code == 422
    client.delete(f"/api/series/{sid}")


def test_wide_setting(client):
    assert client.get("/api/settings").json()["reader_wide"] == "whole"
    try:
        for v in ("split", "turn", "whole"):
            assert client.put("/api/settings", json={"reader_wide": v}).json()["reader_wide"] == v
        assert client.put("/api/settings", json={"reader_wide": "rotate"}).status_code == 400
    finally:
        client.put("/api/settings", json={"reader_wide": "whole"})


def test_split_order_setting(client):
    """#418: manga is read right to left, so a split double page shows its right half first by default."""
    assert client.get("/api/settings").json()["reader_split_order"] == "right"
    try:
        for v in ("left", "auto", "right"):
            assert client.put("/api/settings", json={"reader_split_order": v}).json()["reader_split_order"] == v
        assert client.put("/api/settings", json={"reader_split_order": "rtl"}).status_code == 400
    finally:
        client.put("/api/settings", json={"reader_split_order": "right"})
