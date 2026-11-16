"""Decoding image files one way for every use: thumbnails, the embedding model and OCR."""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageOps

# What v0.1 indexes: still images. A GIF is represented by its first frame.
FORMATS = {"PNG", "JPEG", "WEBP", "GIF"}
SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

# Discord's dark chat background: what a transparent image was seen against when it was posted.
BACKDROP = (49, 51, 56)

# Tall enough to stay sharp at about 20 images per screen on a 4K display at 150% scaling,
# where a row is some 280 CSS px, or 420 real ones. About 50 KB per thumbnail.
THUMB_HEIGHT = 480


class NotAnImage(Exception):
    """The file is missing, damaged, or not one of FORMATS."""


def load_image(path: str | os.PathLike) -> Image.Image:
    """The first frame, upright, as RGB, or as RGBA when the image has transparency."""
    try:
        with Image.open(path) as image:
            if image.format not in FORMATS:
                raise NotAnImage(f"format {image.format} is not indexed")
            image.seek(0)
            upright = ImageOps.exif_transpose(image)  # phone photos are stored rotated
            transparent = upright.mode in ("RGBA", "LA", "PA") or "transparency" in upright.info
            return upright.convert("RGBA" if transparent else "RGB")
    except NotAnImage:
        raise
    except Exception as error:  # Pillow raises many types for damaged files
        raise NotAnImage(type(error).__name__) from error


def flatten(image: Image.Image) -> Image.Image:
    """RGB, with any transparency filled by Discord's dark background."""
    if image.mode != "RGBA":
        return image.convert("RGB")
    canvas = Image.new("RGB", image.size, BACKDROP)
    canvas.paste(image, mask=image.getchannel("A"))
    return canvas


def thumbnail_size(width: int, height: int) -> tuple[int, int]:
    """THUMB_HEIGHT tall, never enlarged. A very tall image stays at least half that wide,
    because the page shows no tile narrower than half its height; and no side exceeds 4096 px."""
    scale = max(THUMB_HEIGHT / height, THUMB_HEIGHT / 2 / width)
    scale = min(scale, 1.0, 4096 / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def save_thumbnail(image: Image.Image, destination: Path) -> None:
    """Write a WebP thumbnail. It appears under its final name only once complete."""
    small = image.resize(thumbnail_size(*image.size), Image.LANCZOS, reducing_gap=2.0)
    partial = destination.with_name(destination.name + ".part")
    small.save(partial, "WEBP", quality=80, method=4)
    os.replace(partial, destination)
