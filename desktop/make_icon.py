"""Generate the Yoraito app icon: desktop/assets/icon.ico and desktop/assets/icon.png.

Draws the Yoraito mark (ring, arc and check) on an ink tile, matching src/yoraito_recon/web/static/brand/mark.svg.
Strokes are heavier than in the lockups so the mark stays legible at 16 px. Usage:  python desktop/make_icon.py   (needs Pillow)
"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets"
INK, PAPER, GOLD = (16, 25, 46, 255), (250, 248, 243, 255), (217, 164, 65, 255)
SIZE = 1024
SS = 2                                   # draw at 2x and scale down for smooth edges
U = SIZE * SS / 100                      # one unit of the 100x100 design grid, in pixels


def _pt(x: float, y: float) -> tuple[float, float]:
    return x * U, y * U


def _dot(d: ImageDraw.ImageDraw, x: float, y: float, r: float, fill) -> None:
    cx, cy = _pt(x, y)
    d.ellipse((cx - r * U, cy - r * U, cx + r * U, cy + r * U), fill=fill)


def draw_icon() -> Image.Image:
    img = Image.new("RGBA", (SIZE * SS, SIZE * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, SIZE * SS - 1, SIZE * SS - 1), radius=22 * U, fill=INK)

    # outer ring (r=37) and, inside it, a quarter arc from 12 o'clock to 3 o'clock (r=30.5), both gold, 3.4 units wide
    cx, cy = _pt(50, 50)
    w = round(3.4 * U)
    r = 37 * U
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=GOLD, width=w)
    r = 30.5 * U
    d.arc((cx - r, cy - r, cx + r, cy + r), start=-90, end=0, fill=GOLD, width=w)
    _dot(d, 50, 19.5, 1.7, GOLD)
    _dot(d, 80.5, 50, 1.7, GOLD)

    # check, paper, 6.4 units wide with round caps and joint
    pts = [_pt(34, 50.5), _pt(45, 61.5), _pt(68.5, 38)]
    d.line(pts, fill=PAPER, width=round(6.4 * U), joint="curve")
    for x, y in ((34, 50.5), (68.5, 38)):
        _dot(d, x, y, 3.2, PAPER)
    return img.resize((SIZE, SIZE), Image.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    big = draw_icon()
    big.resize((512, 512), Image.LANCZOS).save(OUT / "icon.png")
    big.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", OUT / "icon.ico")
