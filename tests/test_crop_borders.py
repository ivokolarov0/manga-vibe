"""Crop borders (#397): plain white or black borders cut off the resized pages, never into the art."""

import io
import random

from PIL import Image, ImageDraw

from app import images


def page(border=60, color="white", size=(400, 600), art=(10, 10, 10)):
    """A page: `border` px of plain `color` around a busy box of art."""
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    w, h = size
    d.rectangle((border, border, w - border - 1, h - border - 1), fill=(200, 200, 200))
    rnd = random.Random(1)
    for _ in range(300):  # lines of ink, like line art
        x, y = rnd.randrange(border, w - border), rnd.randrange(border, h - border)
        d.line((x, y, min(w - border - 1, x + 30), y), fill=art)
    return im


def png(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def close(box, want, slack=3):
    return all(abs(a - b) <= slack for a, b in zip(box, want, strict=True))


def test_white_and_black_borders_are_found():
    assert close(images.border_box(page(60, "white")), (60, 60, 340, 540))
    assert close(images.border_box(page(40, "black", art=(250, 250, 250))), (40, 40, 360, 560))


def test_noise_in_the_border_is_tolerated():
    im = page(60, "white")
    px = im.load()
    assert px is not None
    rnd = random.Random(2)
    for _ in range(400):  # scan specks and JPEG-ish grey in the margin
        x, y = rnd.randrange(0, 50), rnd.randrange(0, 600)
        px[x, y] = (rnd.randrange(225, 256),) * 3
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=60)
    box = images.border_box(Image.open(io.BytesIO(buf.getvalue())))
    assert close(box, (60, 60, 340, 540), slack=6)


def test_never_crops_into_the_art_or_too_much():
    # art up to the edge: nothing to cut
    full = page(0)
    assert images.border_box(full) == (0, 0, 400, 600)
    # a mostly dark page: 150 px is more than CROP_MAX of the width, so the sides stay whole; it's
    # under 20% of the height, so the top and bottom are cut
    assert images.border_box(page(150, "black", (400, 800), art=(250, 250, 250))) == (0, 150, 400, 650)
    # a blank page isn't cropped to nothing
    assert images.border_box(Image.new("RGB", (400, 600), "white")) == (0, 0, 400, 600)


def test_thin_frame_line_on_a_big_scan_is_kept():
    # a 3000×4500 scan: a 1 px black frame 40 px in from the white edge, more white, then the art
    im = Image.new("L", (3000, 4500), 255)
    d = ImageDraw.Draw(im)
    d.rectangle((40, 40, 2959, 4459), outline=0, width=1)
    d.rectangle((200, 200, 2799, 4299), fill=120)
    box = images.border_box(im)
    assert box[0] <= 40 and box[1] <= 40 and box[2] >= 2960 and box[3] >= 4460


def test_no_border_means_the_whole_page():
    # sizes that don't divide evenly when shrunk must not lose a few pixels at the right or bottom
    for size in ((2996, 4000), (1999, 3001), (1203, 1795)):
        im = Image.new("L", size, 128)
        assert images.border_box(im) == (0, 0, *size), size


def test_an_upright_page_stays_upright():
    # a title page: a wide strip of art in lots of white. Cut top and bottom, it would be wider than
    # tall and pass for a double page, so only the sides are cut
    im = Image.new("L", (1000, 1500), 255)
    ImageDraw.Draw(im).rectangle((100, 500, 899, 999), fill=60)
    left, top, right, bottom = images.border_box(im)
    assert (top, bottom) == (0, 1500) and close((left, right), (100, 900))


def test_sides_only():
    assert close(images.border_box(page(60), "sides"), (60, 0, 340, 600))


def test_resize_crops_and_keeps_width():
    data = images.resize(png(page(60)), 280, crop="all")
    with Image.open(io.BytesIO(data)) as im:
        assert im.width == 280 and abs(im.height - 480) <= 4  # 280×480 art, not the 400×600 page
    with Image.open(io.BytesIO(images.resize(png(page(60)), 400))) as im:
        assert im.size == (400, 600)  # not asked: whole


def test_page_endpoint_crop(client):
    import zipfile
    from app.scanner import walker
    from tests.conftest import TMP

    folder = TMP / "manga" / "Crop Test"
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / "Crop Test v01.cbz", "w") as z:
        z.writestr("p1.png", png(page(60)))
    walker.scan_all()
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Crop Test"}).json()["items"])
    book = client.get(f"/api/series/{sid}/books").json()[0]["id"]
    whole = client.get(f"/api/books/{book}/pages/0?w=400")
    cut = client.get(f"/api/books/{book}/pages/0?w=400&crop=all")
    sides = client.get(f"/api/books/{book}/pages/0?w=400&crop=sides")
    assert whole.status_code == cut.status_code == sides.status_code == 200
    assert len({whole.headers["etag"], cut.headers["etag"], sides.headers["etag"]}) == 3
    with (
        Image.open(io.BytesIO(whole.content)) as a,
        Image.open(io.BytesIO(cut.content)) as b,
        Image.open(io.BytesIO(sides.content)) as c,
    ):
        assert a.size == (400, 600)
        # the art (280×480) scaled up to the width asked for: no enlarging, so it stays 280 wide
        assert b.width == 280 and abs(b.height - 480) <= 4
        assert c.width == 280 and c.height == 600
    # without a width: cropped at its own size (the sharp page for a big zoom); without crop: whole
    with Image.open(io.BytesIO(client.get(f"/api/books/{book}/pages/0?crop=all").content)) as im:
        assert im.width == 280 and abs(im.height - 480) <= 4
    with Image.open(io.BytesIO(client.get(f"/api/books/{book}/pages/0").content)) as im:
        assert im.size == (400, 600)
    assert client.get(f"/api/books/{book}/pages/0?w=400&crop=top").status_code == 422
    client.delete(f"/api/series/{sid}")


def test_crop_setting(client):
    assert client.get("/api/settings").json()["reader_crop"] == "off"
    try:
        assert client.put("/api/settings", json={"reader_crop": "on"}).json()["reader_crop"] == "on"
        assert client.put("/api/settings", json={"reader_crop": "maybe"}).status_code == 400
    finally:
        client.put("/api/settings", json={"reader_crop": "off"})
