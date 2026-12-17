"""Draw the .dmg window's background (issue #375 step 4): mac/dmg-background.png and its @2x for
Retina screens. Run it after changing the look; the PNGs are committed, so building the .dmg doesn't
need it. Any Python with Pillow:

    python mac/dmg-background.py

The window is WIDTH x HEIGHT points; make-app.py puts the app's icon at APP and the Applications
shortcut at APPLICATIONS (their centers), with an arrow between them. Light, because Finder writes
the icons' names in black.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 640, 400
APP, APPLICATIONS = (170, 190), (470, 190)
ICON_SIZE = 128
HERE = Path(__file__).resolve().parent

BACKGROUND = (246, 241, 235)
INK = (38, 32, 29)
SOFT = (120, 108, 100)
ACCENT = (255, 122, 89)  # the app icon's orange


def draw(scale: int) -> Image.Image:
    w, h = WIDTH * scale, HEIGHT * scale
    img = Image.new("RGB", (w, h), BACKGROUND)
    d = ImageDraw.Draw(img)

    def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        return ImageFont.load_default(size=size * scale)

    def centered(y: float, text: str, size: int, fill: tuple[int, int, int]) -> None:
        f = font(size)
        width = d.textlength(text, font=f)
        d.text(((w - width) / 2, y * scale), text, font=f, fill=fill)

    centered(34, "Drag MangaVibe to Applications", 22, INK)
    # the arrow, between the two icons
    y = APP[1] * scale
    x0 = (APP[0] + ICON_SIZE // 2 + 24) * scale
    x1 = (APPLICATIONS[0] - ICON_SIZE // 2 - 24) * scale
    d.line([(x0, y), (x1 - 14 * scale, y)], fill=ACCENT, width=6 * scale)
    d.polygon([(x1, y), (x1 - 22 * scale, y - 14 * scale), (x1 - 22 * scale, y + 14 * scale)], fill=ACCENT)
    centered(318, "Then open it from Applications. If macOS won't open it the first time:", 13, SOFT)
    centered(338, "System Settings > Privacy & Security > Open Anyway", 13, SOFT)
    return img


if __name__ == "__main__":
    draw(1).save(HERE / "dmg-background.png", optimize=True)
    draw(2).save(HERE / "dmg-background@2x.png", optimize=True)
    print("mac/dmg-background.png and mac/dmg-background@2x.png")
