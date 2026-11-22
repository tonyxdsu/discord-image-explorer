"""Importer: DiscordChatExporter JSON exports become rows in the library, plus thumbnails.

Only the attachments an export lists are imported, never the contents of its assets folder,
which also holds avatars, emoji, link-preview images, fonts, scripts and video.

Importing is repeatable: ids are Discord's own, so a second import of the same folder updates
the same rows and adds nothing.

One chat can arrive from more than one folder: an export folder, and the fetch folder. It is
still one chat, holding every image either has. The same attachment id is the same image, and
the copy the library already has is kept for as long as its file is there.
"""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .images import SUFFIXES, NotAnImage, load_image, save_thumbnail
from .library import Library

UPSERT_CHAT = """
INSERT INTO chats (id, name, kind, export_dir, json_file, html_file, server) VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET name = excluded.name, kind = excluded.kind, server = excluded.server,
    export_dir = excluded.export_dir, json_file = excluded.json_file, html_file = excluded.html_file
"""
UPSERT_HTML = """
INSERT INTO html_exports (chat_id, dir, file, newest_message_id) VALUES (?, ?, ?, ?)
ON CONFLICT(chat_id) DO UPDATE SET dir = excluded.dir, file = excluded.file,
    newest_message_id = excluded.newest_message_id
"""
HTML_NAME = re.compile(r"\[(\d+)\]\.html$")  # the exporter ends a file name with the channel id
UPSERT_MESSAGE = """
INSERT INTO messages (id, chat_id, author_id, author_name, timestamp_utc, content, reply_to_id)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET chat_id = excluded.chat_id, author_id = excluded.author_id,
    author_name = excluded.author_name, timestamp_utc = excluded.timestamp_utc,
    content = excluded.content, reply_to_id = excluded.reply_to_id
"""
# embedding_row and ocr_text are left alone, so a re-import keeps the index.
UPSERT_IMAGE = """
INSERT INTO images (id, message_id, chat_id, file_path, file_name, width, height, thumb_path, export_dir)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET message_id = excluded.message_id, chat_id = excluded.chat_id,
    file_path = excluded.file_path, file_name = excluded.file_name, width = excluded.width,
    height = excluded.height, thumb_path = excluded.thumb_path, export_dir = excluded.export_dir
"""
# A forwarded attachment keeps the id of the original. If the original message is in the
# library too, the image stays with it: one attachment is one image.
UPSERT_FORWARDED_IMAGE = UPSERT_IMAGE + " WHERE images.message_id = excluded.message_id"


@dataclass
class ImportResult:
    chats: int = 0
    messages: int = 0         # messages in the exports read
    new_messages: int = 0
    images: int = 0           # image attachments imported from them
    new_images: int = 0
    not_downloaded: int = 0   # image attachments the export left as Discord links
    unreadable: int = 0       # image attachments whose file is missing or will not open
    not_exports: int = 0      # .json files in the folder that are not exports

    def add(self, other: "ImportResult") -> None:
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


def import_folder(library: Library, folder: Path, report: Callable[[str], None] = lambda line: None,
                  rebuild_thumbnails: bool = False) -> ImportResult:
    """Import every JSON export directly inside `folder`, one chat per file.

    `report` receives one line per chat. Lines name chats by id, never by name. Thumbnails
    that exist are kept unless `rebuild_thumbnails` is set, which is for after their size changes.
    """
    folder = Path(os.path.abspath(folder))
    html_names = sorted(name for name in os.listdir(folder) if name.endswith("].html"))
    note_html_exports(library, folder, html_names)
    total = ImportResult()
    for json_path in sorted(folder.glob("*.json")):
        export = read_export(json_path)
        if export is None:
            total.not_exports += 1
            continue
        result = import_export(library, json_path, export, html_names, rebuild_thumbnails)
        total.add(result)
        report(f"Chat {export['channel']['id']}: {result.messages} messages ({result.new_messages} new), "
               f"{result.images} images ({result.new_images} new)")
        if result.not_downloaded:
            report(f"  {result.not_downloaded} image attachments are still Discord links and were skipped. "
                   'Export again with "Download assets" on.')
        if result.unreadable:
            report(f"  {result.unreadable} image attachments were skipped: the file is missing or will not open.")
    if total.not_exports:
        report(f"{total.not_exports} .json file(s) in the folder are not DiscordChatExporter exports and were ignored.")
    return total


def note_html_exports(library: Library, folder: Path, names: list[str]) -> None:
    """Remember each HTML export in the folder for the chat its name ends with, whether or not
    that chat's messages are in this folder, or in the library yet."""
    found = [(int(match.group(1)), str(folder), name, newest_message(folder / name))
             for name in names if (match := HTML_NAME.search(name))]
    with library.db() as con:
        con.executemany(UPSERT_HTML, found)


def newest_message(html_path: Path) -> int | None:
    """The id of the last message an HTML export holds, read from the end of the file."""
    try:
        with open(html_path, "rb") as file:
            file.seek(0, os.SEEK_END)
            file.seek(max(0, file.tell() - (1 << 20)))
            ids = re.findall(rb"chatlog__message-container-(\d+)", file.read())
    except OSError:
        return None
    return max(map(int, ids)) if ids else None


def read_export(json_path: Path) -> dict | None:
    """The parsed export, or None when the file is not a DiscordChatExporter JSON export."""
    try:
        export = json.loads(json_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(export, dict):
        return None
    channel, messages = export.get("channel"), export.get("messages")
    if not isinstance(channel, dict) or "id" not in channel or not isinstance(messages, list):
        return None
    return export


def import_export(library: Library, json_path: Path, export: dict, html_names: list[str],
                  rebuild_thumbnails: bool = False) -> ImportResult:
    export_dir = Path(os.path.abspath(json_path.parent))
    channel = export["channel"]
    chat_id = int(channel["id"])
    # An HTML export of the same chat is recognised by the channel id that ends its file name.
    html_file = next((name for name in html_names if name.endswith(f"[{chat_id}].html")), None)

    message_rows = []
    attachments = []  # (attachment, message id, arrived inside a forwarded message)
    for message in export["messages"]:
        message_id = int(message["id"])
        author = message["author"]
        # A forwarded message has no text or attachments of its own; it carries the original's.
        forwarded = message.get("forwardedMessage") or {}
        reference = message.get("reference") or {}
        is_reply = message.get("type") == "Reply" and reference.get("messageId")
        message_rows.append((
            message_id, chat_id, int(author["id"]), author.get("nickname") or author["name"],
            to_utc(message["timestamp"]), message.get("content") or forwarded.get("content") or "",
            int(reference["messageId"]) if is_reply else None))
        attachments += [(a, message_id, False) for a in message.get("attachments") or []]
        attachments += [(a, message_id, True) for a in forwarded.get("attachments") or []]

    result = ImportResult(chats=1, messages=len(message_rows))
    with library.db() as con:
        known = {row["id"]: row for row in con.execute(
            "SELECT id, message_id, width, height, thumb_path, file_path, export_dir FROM images")}

    jobs = []  # one per image attachment whose file is on disk
    for attachment, message_id, is_forwarded in attachments:
        if Path(attachment["fileName"]).suffix.lower() not in SUFFIXES:
            continue
        source = local_path(export_dir, attachment["url"])
        if source is None:
            result.not_downloaded += 1
            continue
        jobs.append((int(attachment["id"]), message_id, is_forwarded, attachment["fileName"], source))

    def prepare(item: tuple[int, Path]) -> tuple[int, int] | None:
        """Make sure the thumbnail exists; return the image's size, or None if it will not open."""
        image_id, source = item
        row = known.get(image_id)
        if row is not None and not rebuild_thumbnails and (library.dir / row["thumb_path"]).is_file():
            return row["width"], row["height"]
        try:
            image = load_image(source)
        except NotAnImage:
            return None
        save_thumbnail(image, library.thumbs_dir / f"{image_id}.webp")
        return image.size

    # Keyed by attachment id, so an original and its forward are decoded once, not twice at once.
    sources = {job[0]: job[4] for job in jobs}
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        sizes = dict(zip(sources, pool.map(prepare, sources.items())))

    image_rows, forwarded_rows, kept = [], [], 0
    for image_id, message_id, is_forwarded, file_name, source in jobs:
        size = sizes[image_id]
        if size is None:
            result.unreadable += 1
            continue
        have = known.get(image_id)
        if have is not None and have["message_id"] == message_id and have["export_dir"] \
                and Path(have["export_dir"]) != export_dir \
                and Library.image_file(have["export_dir"], have["file_path"]).is_file():
            kept += 1  # the library has this message's image from another folder, and that copy is still there
            continue
        row = (image_id, message_id, chat_id, stored_path(export_dir, source), file_name, size[0], size[1],
               f"thumbs/{image_id}.webp", str(export_dir))
        (forwarded_rows if is_forwarded else image_rows).append(row)
    result.images = len(image_rows) + len(forwarded_rows) + kept

    with library.db() as con:
        def count(table: str) -> int:
            return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

        messages_before, images_before = count("messages"), count("images")
        guild = export.get("guild") or {}
        server = guild.get("name") if str(guild.get("id") or "0") != "0" else None
        con.execute(UPSERT_CHAT, (chat_id, channel.get("name") or "", channel.get("type") or "",
                                  str(export_dir), json_path.name, html_file, server))
        con.executemany(UPSERT_MESSAGE, message_rows)
        con.executemany(UPSERT_IMAGE, image_rows)
        con.executemany(UPSERT_FORWARDED_IMAGE, forwarded_rows)
        result.new_messages = count("messages") - messages_before
        result.new_images = count("images") - images_before
    return result


def local_path(export_dir: Path, url: str) -> Path | None:
    """Where an export says an asset is, or None when it still points at Discord.

    With "Download assets" on, the exporter writes a path relative to the export's folder,
    using Windows backslashes and no percent-encoding (an absolute path if the assets folder is
    elsewhere). With it off, the value is a Discord link, which expires within about a day.
    """
    if "://" in url:
        return None
    return Path(os.path.normpath(export_dir / url.replace("\\", "/")))


def stored_path(export_dir: Path, source: Path) -> str:
    """The form kept in images.file_path: relative to the export folder when inside it."""
    try:
        return source.relative_to(export_dir).as_posix()
    except ValueError:
        return source.as_posix()


def to_utc(timestamp: str) -> str:
    """'2025-06-14T21:03:44.5-07:00' becomes '2025-06-15T04:03:44.500Z'."""
    moment = datetime.fromisoformat(timestamp).astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
