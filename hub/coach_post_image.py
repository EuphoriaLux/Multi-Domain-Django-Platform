"""The Crush.lu picture of a coach post: the photo, a title, the logo.

Fixed 4:5 layout, no AI image: 1080 x 1350 is the tallest size LinkedIn,
Instagram and Facebook all show without cutting it.
"""

from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from django.contrib.staticfiles import finders
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .image_generator import _wrap

WIDTH, HEIGHT = 1080, 1350
MARGIN = 72
NIGHT = (26, 10, 46)
FONT_FILE = Path(__file__).parent / "assets" / "Fraunces.ttf"
CROP_POSITION = {"start": 0.0, "center": 0.5, "end": 1.0}
MAX_TITLE_LINES = 4


def _font(size: int, weight: int = 700) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONT_FILE), size)
    values = []
    for axis in font.get_variation_axes():
        name = axis["name"]
        name = name.decode() if isinstance(name, bytes) else name
        wanted = {"Weight": weight, "Optical Size": 72}.get(name, axis["default"])
        values.append(min(max(wanted, axis["minimum"]), axis["maximum"]))
    font.set_variation_by_axes(values)
    return font


@lru_cache(maxsize=1)
def _fade() -> Image.Image:
    """Opacity of the dark ground under the title: none above, strong below."""
    column = Image.new("L", (1, HEIGHT))
    start = HEIGHT * 0.38
    for y in range(HEIGHT):
        ratio = max(0.0, (y - start) / (HEIGHT - start))
        column.putpixel((0, y), round(235 * min(1.0, ratio * 1.35) ** 1.2))
    return column.resize((WIDTH, HEIGHT))


@lru_cache(maxsize=1)
def _logo() -> Image.Image:
    size = 104
    logo = Image.open(finders.find("crush_lu/logo.png")).convert("RGB")
    logo = ImageOps.fit(logo, (size * 4, size * 4), Image.Resampling.LANCZOS)
    mask = Image.new("L", logo.size, 0)
    ImageDraw.Draw(mask).ellipse((0, 0, logo.width - 1, logo.height - 1), fill=255)
    logo.putalpha(mask)
    return logo.resize((size, size), Image.Resampling.LANCZOS)


def _fitting_title(draw, title: str):
    """The largest size at which the title fits its width and its lines."""
    width = WIDTH - 2 * MARGIN
    for size in range(92, 43, -4):
        font = _font(size)
        lines = _wrap(draw, title, font, width)
        if len(lines) <= MAX_TITLE_LINES and all(
            draw.textlength(line, font=font) <= width for line in lines
        ):
            break
    return font, lines[:MAX_TITLE_LINES], size


def render(photo, title: str, crop: str = "center") -> bytes:
    """JPEG bytes of the finished picture. ``photo`` is an open file."""
    position = CROP_POSITION.get(crop, 0.5)
    with Image.open(photo) as source:
        picture = ImageOps.fit(
            source.convert("RGB"),
            (WIDTH, HEIGHT),
            Image.Resampling.LANCZOS,
            centering=(position, position),
        )
    picture.paste(Image.new("RGB", picture.size, NIGHT), (0, 0), _fade())
    draw = ImageDraw.Draw(picture)

    logo = _logo()
    foot = HEIGHT - MARGIN
    picture.paste(logo, (MARGIN, foot - logo.height), logo)
    draw.text(
        (MARGIN + logo.width + 24, foot - logo.height // 2),
        "Crush.lu",
        font=_font(44),
        fill="white",
        anchor="lm",
    )

    title = " ".join(title.split())
    if title:
        font, lines, size = _fitting_title(draw, title)
        line_height = round(size * 1.14)
        y = foot - logo.height - 44 - line_height * len(lines)
        for line in lines:
            draw.text((MARGIN, y), line, font=font, fill="white")
            y += line_height

    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()


def small_copy(photo, longest: int = 1024) -> bytes:
    """A light JPEG of the photo for the AI, without any metadata."""
    with Image.open(photo) as source:
        picture = source.convert("RGB")
    picture.thumbnail((longest, longest), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=82)
    return out.getvalue()
