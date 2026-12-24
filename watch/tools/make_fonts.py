"""
Builds the app's bitmap fonts (BMFont .fnt + .png) from open fonts.

Why the app carries its own font: not every watch's system font has Hebrew,
and a line that mixes Hebrew and English must be laid out by us (see
source/Rtl.mc), which needs the same metrics on every model.

Hebrew glyphs come from Noto Sans Hebrew (SIL OFL 1.1), the rest from Roboto
(Apache 2.0). Both ship with the Connect IQ SDK Manager's device downloads.

    python3 tools/make_fonts.py            # writes resources-<bucket>/fonts/
"""

import pathlib

from PIL import Image, ImageDraw, ImageFont

SRC = pathlib.Path.home() / "Library/Application Support/Garmin/ConnectIQ/Fonts"
OUT = pathlib.Path(__file__).resolve().parent.parent

HEBREW = "".join(chr(c) for c in range(0x5D0, 0x5EB)) + "׳״"
LATIN = "".join(chr(c) for c in range(0x20, 0x7F)) + "°·×–…•"
DIGITS = "0123456789:,.-+% "

# Pixel sizes per screen-width bucket: small (labels), body, title, number.
BUCKETS = {
    "s": {"small": 17, "body": 20, "title": 23, "number": 40},   # 208-240
    "m": {"small": 19, "body": 22, "title": 26, "number": 46},   # 260-280
    "l": {"small": 28, "body": 32, "title": 38, "number": 68},   # 320-416
    "xl": {"small": 32, "body": 37, "title": 44, "number": 80},  # 448 and up
}
# Memory-in-pixel screens have low contrast, so thin strokes disappear there.
BOLD_BUCKETS = {"s", "m"}


def build(bucket: str, name: str, size: int) -> None:
    bold = bucket in BOLD_BUCKETS or name in ("title", "number")
    latin = ImageFont.truetype(str(SRC / ("Roboto-Medium.ttf" if bold else "Roboto-Regular.ttf")), size)
    # Noto's Hebrew looks a little smaller than Roboto's capitals at the same size.
    hebrew = ImageFont.truetype(str(SRC / ("NotoSansHebrew-Bold.ttf" if bold else "NotoSansHebrew-Regular.ttf")), round(size * 1.06))
    ascent, descent = latin.getmetrics()
    line = ascent + descent
    chars = DIGITS if name == "number" else LATIN + HEBREW
    glyphs = []
    for ch in chars:
        font = hebrew if ch in HEBREW else latin
        advance = round(font.getlength(ch))
        x0, y0, x1, y1 = font.getbbox(ch, anchor="ls")
        w, h = max(x1 - x0, 1), max(y1 - y0, 1)
        img = Image.new("L", (w, h), 0)
        ImageDraw.Draw(img).text((-x0, -y0), ch, font=font, fill=255, anchor="ls")
        glyphs.append((ord(ch), img, x0, ascent + y0, advance))

    width = 256 if size < 60 else 512
    x = y = row = 0
    placed = []
    for g in sorted(glyphs, key=lambda g: -g[1].height):
        w, h = g[1].size
        if x + w + 1 > width:
            x, y, row = 0, y + row + 1, 0
        placed.append((g, x, y))
        x, row = x + w + 1, max(row, h)
    sheet = Image.new("L", (width, y + row), 0)
    lines = [
        f'info face="App" size={size} bold=0 italic=0 charset="" unicode=1 stretchH=100 smooth=1 aa=1 padding=0,0,0,0 spacing=1,1 outline=0',
        f"common lineHeight={line} base={ascent} scaleW={width} scaleH={y + row} pages=1 packed=0 alphaChnl=1 redChnl=0 greenChnl=0 blueChnl=0",
        f'page id=0 file="{name}.png"',
        f"chars count={len(placed)}",
    ]
    for (code, img, xo, yo, adv), px, py in sorted(placed, key=lambda p: p[0][0]):
        sheet.paste(img, (px, py))
        lines.append(f"char id={code} x={px} y={py} width={img.width} height={img.height} xoffset={xo} yoffset={yo} xadvance={adv} page=0 chnl=15")
    folder = OUT / f"resources-{bucket}" / "fonts"
    folder.mkdir(parents=True, exist_ok=True)
    sheet.save(folder / f"{name}.png", optimize=True)
    (folder / f"{name}.fnt").write_text("\n".join(lines) + "\n")


for bucket, sizes in BUCKETS.items():
    for name, size in sizes.items():
        build(bucket, name, size)
    fonts = "\n".join(
        f'    <font id="{name.capitalize()}" filename="{name}.fnt" antialias="true"'
        + (' scope="glance"' if name == "small" else "")
        + " />"
        for name in sizes
    )
    (OUT / f"resources-{bucket}" / "fonts" / "fonts.xml").write_text(f"<fonts>\n{fonts}\n</fonts>\n")
