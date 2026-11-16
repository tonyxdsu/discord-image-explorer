"""Shared fixtures. Every test runs on a generated export; none reads a real chat."""
from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

import pytest
from PIL import Image

from app.importer import import_folder
from app.indexer import index_library
from app.library import Library
from tests.fakes import FakeEmbedder, FakeOcr
from tools.fake_export import Export, Post, picture, write_export

ODD_NAME = "Screenshot (1) [raid] café.png"  # spaces, brackets and a non-ASCII letter


def rotated_jpeg() -> bytes:
    """Stored 300x200 with an EXIF note to turn it on its side, like a phone photo: shows as 200x300."""
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    Image.new("RGB", (300, 200), (30, 140, 90)).save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


# Index in this list is the post's number in the tests.
POSTS = [
    Post("first message, no attachment"),                                                       # 0
    Post("a png", files=[("shot.png", picture((200, 40, 40), (320, 180)))]),                   # 1
    Post("", author=1, files=[("photo.jpg", picture((40, 160, 60), (640, 360), "JPEG"))]),     # 2
    Post("a gif", author=1, files=[("dance.gif", picture((40, 60, 200), (200, 100), "GIF", frames=3))]),  # 3
    Post("", files=[("sticker.webp", picture((180, 160, 40), (256, 256), "WEBP"))]),           # 4
    Post("answering the png", author=1, reply_to=1),                                            # 5
    Post("two at once", files=[(ODD_NAME, picture((90, 30, 150), (400, 300))),                 # 6
                               ("second.jpeg", picture((20, 120, 120), (300, 400), "JPEG"))]),
    Post("not images", files=[("clip.mp4", b"\x00\x00\x00\x18ftypmp42"), ("notes.txt", b"hello")]),  # 7
    Post("text of the forwarded message", author=1, forwarded=True,                             # 8
         files=[("forwarded.png", picture((150, 150, 150), (500, 250)))]),
    Post("a link", preview=picture((10, 10, 10), (400, 225), "JPEG")),                          # 9
    Post("left as a link", author=1, downloaded=False,                                          # 10
         files=[("remote.png", picture((1, 2, 3)))]),
    Post("damaged file", files=[("broken.png", b"this is not a png")]),                         # 11
    Post("see-through", files=[("logo.png", picture((250, 250, 250), (128, 128), transparent=True))]),  # 12
    Post("very tall", author=1, files=[("long.png", picture((60, 60, 60), (100, 1200)))]),     # 13
    Post("sideways photo", files=[("phone.jpg", rotated_jpeg())]),                              # 14
]
IMAGE_POSTS = {1: 1, 2: 1, 3: 1, 4: 1, 6: 2, 8: 1, 12: 1, 13: 1, 14: 1}  # post number -> images it adds
N_IMAGES = sum(IMAGE_POSTS.values())


@dataclass
class Sample:
    folder: Path
    export: Export

    def image_id(self, post: int, position: int = 0) -> int:
        return self.export.attachment_ids[post][position]


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path / "data").open()


@pytest.fixture
def sample(tmp_path: Path) -> Sample:
    folder = tmp_path / "chats"
    return Sample(folder, write_export(folder, POSTS))


@pytest.fixture
def imported(library: Library, sample: Sample) -> Library:
    """The sample export, imported but not indexed."""
    import_folder(library, sample.folder)
    return library


@pytest.fixture
def indexed(imported: Library) -> Library:
    """The sample export, imported and indexed with the stand-in model and OCR."""
    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())
    return imported
