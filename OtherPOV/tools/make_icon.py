"""Draws the mark: two points of view, facing each other."""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "otherpov" / "ui"
S = 1024


def draw() -> Image.Image:
    big = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle((0, 0, S - 1, S - 1), 220, fill="#1a1d21")
    d.polygon([(170, 512), (560, 270), (560, 754)], fill="#f3c14b")
    d.line([(854, 512), (464, 270), (464, 754), (854, 512), (464, 270)],
           fill="#eceae4", width=58, joint="curve")
    return big


if __name__ == "__main__":
    mark = draw()
    mark.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
    mark.resize((256, 256), Image.LANCZOS).save(
        OUT / "icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
