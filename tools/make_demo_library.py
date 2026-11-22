"""Build a demo export from the benchmark's public screenshots.

    python -m tools.make_demo_library <output folder> [--count N] [--chats N]
    python -m app index <output folder> --data-dir <a data folder of its own>

Anything that has to be looked at (search results, the page) is checked on this, never on a
private chat. It needs eval/data/images/, which is not in the repository; eval/data/labels.csv
records where each screenshot came from.

Each screenshot is posted under its benchmark id (`wow-raidkill-01.jpg`), so a check can tell
which image a search returned. The messages' text is small talk that says nothing about the
image, so search cannot lean on it.
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image

from tools.fake_export import Post, write_export

EVAL_DATA = Path(__file__).resolve().parent.parent / "eval" / "data"
SMALL_TALK = ["", "look at this", "", "lol", "remember this one?", "", "from last night", "this was a good day",
              "", "can't believe this happened", "saving this before I lose it", "", "what is going on here",
              "one more", "", "found it"]
CHAT_NAMES = ["demo_friend", "raid_night", "old_guild", "screenshot_dump"]
CHATTER = ["are you on tonight?", "give me ten minutes", "that was rough", "same time tomorrow?", "gg",
           "I need to fix my UI", "who else is coming", "ok logging off"]


def load_labels() -> list[dict]:
    """The benchmark's rows: id, game, description, tags, visible_text, width, height, ..."""
    with open(EVAL_DATA / "labels.csv", encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def pick(rows: list[dict], count: int) -> list[dict]:
    """`count` rows spread evenly through the list, so every game and scene type is included."""
    if count >= len(rows):
        return rows
    return [rows[(i * len(rows)) // count] for i in range(count)]


def demo_posts(rows: list[dict], months: float = 14.0, odd_shapes: bool = False) -> list[Post]:
    """One post per screenshot, with the variety a real chat has: other formats, odd file names,
    several images in one message, replies, a forward, text-only messages and non-image files.
    `odd_shapes` adds crops of the kind people paste into chats: strips, slivers and tiny images."""
    gap = months * 30 * 24 * 60 / max(len(rows), 1)
    posts: list[Post] = []
    last_image_post = None
    k = 0
    while k < len(rows):
        row = rows[k]
        jpeg = (EVAL_DATA / "images" / f"{row['id']}.jpg").read_bytes()
        name, content = f"{row['id']}.jpg", jpeg
        if k % 23 == 7:      # a lossless re-save, like a screenshot straight from a game
            name, content = f"{row['id']}.png", _convert(jpeg, "PNG")
        elif k % 23 == 15:
            name, content = f"{row['id']}.webp", _convert(jpeg, "WEBP")
        elif k % 41 == 20:   # an animation whose first frame is the screenshot
            name, content = f"{row['id']}.gif", _gif(jpeg)
        elif k % 9 == 4:     # spaces, brackets and a non-ASCII letter
            name = f"Screenshot ({k}) [{row['game']}] café {row['id']}.jpg"
        post = Post(SMALL_TALK[k % len(SMALL_TALK)], author=(k // 3) % 2, files=[(name, content)],
                    gap_minutes=gap * (0.25 + 1.5 * ((k * 0.618) % 1.0)))
        if k % 29 == 11 and k + 2 < len(rows):   # three images in one message
            for extra in rows[k + 1:k + 3]:
                post.files.append((f"{extra['id']}.jpg", (EVAL_DATA / "images" / f"{extra['id']}.jpg").read_bytes()))
            k += 2
        if k % 17 == 5 and last_image_post is not None:
            post.reply_to = last_image_post
        if k % 37 == 9:
            post.forwarded = True
        posts.append(post)
        last_image_post = len(posts) - 1
        if k % 4 == 1:
            posts.append(Post(CHATTER[(k // 4) % len(CHATTER)], author=(k // 4 + 1) % 2, gap_minutes=3))
        if k % 53 == 30:
            posts.append(Post("the clip", author=k % 2, files=[("clip.mp4", b"\x00\x00\x00\x18ftypmp42")], gap_minutes=2))
        if k % 61 == 40:
            posts.append(Post("https://example.com/patch-notes", author=k % 2, gap_minutes=5,
                              preview=_convert(jpeg, "JPEG", (400, 225))))
        k += 1
    if odd_shapes:
        source = (EVAL_DATA / "images" / f"{rows[0]['id']}.jpg").read_bytes()
        shapes = {"strip": (0.02, 0.62, 0.50, 0.70), "sliver": (0.44, 0.00, 0.56, 1.00), "tiny": (0.45, 0.45, 0.50, 0.53),
                  "banner": (0.00, 0.40, 1.00, 0.62)}
        for name, box in shapes.items():
            posts.append(Post("", author=len(posts) % 2, files=[(f"crop-{name}.png", _crop(source, box))], gap_minutes=4))
    return posts


def _convert(jpeg: bytes, fmt: str, size: tuple[int, int] | None = None) -> bytes:
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    if size:
        image = image.resize(size)
    buffer = io.BytesIO()
    image.save(buffer, fmt)
    return buffer.getvalue()


def _crop(jpeg: bytes, box: tuple[float, float, float, float]) -> bytes:
    """A part of an image, given as fractions of its width and height: left, top, right, bottom."""
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    w, h = image.size
    buffer = io.BytesIO()
    image.crop((round(box[0] * w), round(box[1] * h), round(box[2] * w), round(box[3] * h))).save(buffer, "PNG")
    return buffer.getvalue()


def _gif(jpeg: bytes) -> bytes:
    first = Image.open(io.BytesIO(jpeg)).convert("RGB")
    first.thumbnail((640, 640))
    second = Image.new("RGB", first.size, (20, 20, 20))
    buffer = io.BytesIO()
    first.save(buffer, "GIF", save_all=True, append_images=[second], duration=700, loop=0)
    return buffer.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("output_folder")
    parser.add_argument("--count", type=int, default=10_000, help="how many screenshots to use (default: all)")
    parser.add_argument("--chats", type=int, default=1, choices=range(1, len(CHAT_NAMES) + 1), metavar="N",
                        help="spread the screenshots over this many chats, to try the chat filter (default: 1)")
    args = parser.parse_args()
    if not (EVAL_DATA / "images").is_dir():
        print(f"{EVAL_DATA / 'images'} is missing: the benchmark's screenshots are not in the repository.", file=sys.stderr)
        return 1
    rows = pick(load_labels(), args.count)
    for n in range(args.chats):  # one chat is the demo as it always was; more share the screenshots out in turn
        share = rows[n::args.chats]
        posts = demo_posts(share, odd_shapes=n == 0)
        export = write_export(Path(args.output_folder), posts, channel_id=1100000000000000001 + n,
                              channel_name=CHAT_NAMES[n], start=datetime(2025, 9, 1 + 3 * n, 18, 30))
        images = sum(len(ids) for ids in export.attachment_ids)
        print(f"Wrote {len(posts)} messages with {images} attachments ({len(share)} screenshots) to {export.json_path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
