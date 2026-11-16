"""Write a folder shaped like a DiscordChatExporter export, from images of your choosing.

A private chat must never end up in test output or a screenshot, so the tests and the demo
library run on exports made here instead. The layout follows the real exporter's (v2.48): the
field names, asset paths that are relative to the JSON and use backslashes, saved names that
end in a 16-character hash, a file name that ends in the channel id, and an assets folder
that also holds files which no message lists as an attachment.

The HTML it writes is a stand-in with the real export's message anchors, not a copy of the
real page.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageDraw

DISCORD_EPOCH_MS = 1420070400000

AUTHORS = [
    {"id": "200000000000000001", "name": "demo_user", "nickname": "Demo User"},
    {"id": "200000000000000002", "name": "demo_friend", "nickname": ""},  # shown under `name`
]


@dataclass
class Post:
    """One message to write."""
    text: str = ""
    author: int = 0                    # index into AUTHORS
    files: list[tuple[str, bytes]] = field(default_factory=list)  # attachments: (name as posted, content)
    reply_to: int | None = None        # index of an earlier post this one answers
    forwarded: bool = False            # text and files arrive inside a forwarded message
    downloaded: bool = True            # False leaves attachments as Discord links ("Download assets" off)
    preview: bytes | None = None       # image of a link preview: saved to disk, but not an attachment
    gap_minutes: float = 7.0           # time since the previous post


@dataclass
class Export:
    json_path: Path
    html_path: Path | None
    channel_id: int
    message_ids: list[int]             # one per post
    attachment_ids: list[list[int]]    # per post, one per file


def write_export(folder: Path, posts: list[Post], *, channel_id: int = 1100000000000000001,
                 channel_name: str = "demo_friend", start: datetime = datetime(2025, 9, 1, 18, 30),
                 with_html: bool = True) -> Export:
    folder.mkdir(parents=True, exist_ok=True)
    name = f"Direct Messages - Private - {channel_name} [{channel_id}]"
    json_path = folder / f"{name}.json"
    assets = folder / f"{json_path.name}_Files"
    assets.mkdir(exist_ok=True)

    def save(file_name: str, content: bytes, url: str) -> str:
        """Save an asset the way the exporter does and return the path the JSON records."""
        stem, dot, ext = file_name.rpartition(".")
        saved = f"{stem}-{hashlib.sha256(url.encode()).hexdigest()[:16].upper()}{dot}{ext}"
        (assets / saved).write_bytes(content)
        return f"{json_path.name}_Files\\{saved}"

    # Files a real assets folder holds that are not attachments. None may be imported.
    avatars = [save(f"avatar{i}.png", picture((90 + 60 * i, 110, 200), (64, 64)), f"https://cdn/avatars/{i}")
               for i in range(len(AUTHORS))]
    save("twemoji.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "https://cdn/emoji/1")
    save("whitney-400.woff", b"not a font", "https://cdn/fonts/1")

    messages, message_ids, attachment_ids = [], [], []
    moment = start
    for index, post in enumerate(posts):
        moment += timedelta(minutes=post.gap_minutes)
        ms = int(moment.replace(tzinfo=timezone.utc).timestamp() * 1000)
        message_id = ((ms - DISCORD_EPOCH_MS) << 22) | (index % 4096)
        attachments, ids = [], []
        for position, (file_name, content) in enumerate(post.files):
            attachment_id = message_id + ((position + 1) << 12)
            url = f"https://cdn.discordapp.com/attachments/{channel_id}/{attachment_id}/{file_name}"
            attachments.append({"id": str(attachment_id), "url": save(file_name, content, url) if post.downloaded else url,
                                "fileName": file_name, "fileSizeBytes": len(content)})
            ids.append(attachment_id)
        embeds = []
        if post.preview is not None:
            thumb = save("preview.jpg", post.preview, f"https://example.com/preview/{index}")
            embeds.append({"title": "A link preview", "url": f"https://example.com/{index}", "timestamp": None,
                           "description": "", "thumbnail": {"url": thumb, "width": 400, "height": 225},
                           "images": [], "fields": [], "inlineEmojis": []})
        author = AUTHORS[post.author]
        message = {
            "id": str(message_id),
            "type": "Reply" if post.reply_to is not None else "Default",
            "timestamp": exporter_time(moment),
            "timestampEdited": None,
            "callEndedTimestamp": None,
            "isPinned": False,
            "content": "" if post.forwarded else post.text,
            "author": {"id": author["id"], "name": author["name"], "discriminator": "0000",
                       "nickname": author["nickname"], "color": None, "isBot": False, "roles": [],
                       "avatarUrl": avatars[post.author]},
            "attachments": [] if post.forwarded else attachments,
            "embeds": embeds,
            "stickers": [],
            "reactions": [],
            "mentions": [],
        }
        if post.reply_to is not None:
            message["reference"] = {"type": "Default", "messageId": str(message_ids[post.reply_to]),
                                    "channelId": str(channel_id), "guildId": None}
        if post.forwarded:
            message["reference"] = {"type": "Forward", "messageId": "999000000000000001",
                                    "channelId": "999000000000000002", "guildId": None}
            message["forwardedMessage"] = {"timestamp": exporter_time(moment - timedelta(days=3)),
                                           "timestampEdited": None, "content": post.text,
                                           "attachments": attachments, "embeds": [], "stickers": []}
        message["inlineEmojis"] = []
        messages.append(message)
        message_ids.append(message_id)
        attachment_ids.append(ids)

    export = {
        "guild": {"id": "0", "name": "Direct Messages", "iconUrl": avatars[0]},
        "channel": {"id": str(channel_id), "type": "DirectTextChat", "categoryId": "0", "category": "Private",
                    "name": channel_name, "topic": None},
        "dateRange": {"after": None, "before": None},
        "exportedAt": exporter_time(moment + timedelta(days=1)),
        "messages": messages,
        "messageCount": len(messages),
    }
    json_path.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")

    html_path = None
    if with_html:
        html_path = folder / f"{name}.html"
        html_path.write_text(_html_page(channel_name, messages), encoding="utf-8")
    return Export(json_path, html_path, channel_id, message_ids, attachment_ids)


def exporter_time(moment: datetime) -> str:
    """Local time with a UTC offset and 0-3 fraction digits, as the exporter writes it.
    The offset follows US Pacific time roughly, so an export spans two offsets like a real one."""
    offset = -7 if 3 < moment.month < 11 else -8
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    fraction = f"{moment.microsecond // 1000:03d}".rstrip("0")
    return f"{text}{'.' + fraction if fraction else ''}{offset:+03d}:00"


def picture(color: tuple[int, int, int], size: tuple[int, int] = (320, 180), fmt: str = "PNG",
            label: str = "", transparent: bool = False, frames: int = 1) -> bytes:
    """A small generated image, for tests that need files but no real screenshots."""
    def frame(fill):
        image = Image.new("RGBA" if transparent else "RGB", size, (*fill, 0) if transparent else fill)
        draw = ImageDraw.Draw(image)
        draw.rectangle([size[0] // 4, size[1] // 4, 3 * size[0] // 4, 3 * size[1] // 4],
                       fill=(*fill, 255) if transparent else tuple(255 - c for c in fill))
        if label:
            draw.text((8, 8), label, fill=(255, 255, 255, 255) if transparent else (255, 255, 255))
        return image

    first = frame(color)
    buffer = io.BytesIO()
    if frames > 1:  # later frames differ, so a test can tell that the first one was used
        others = [frame(((color[0] + 90 * n) % 256, color[2], color[1])) for n in range(1, frames)]
        first.save(buffer, fmt, save_all=True, append_images=others, duration=120, loop=0)
    else:
        first.save(buffer, fmt)
    return buffer.getvalue()


def _html_page(channel_name: str, messages: list[dict]) -> str:
    rows = []
    for m in messages:
        body = m.get("forwardedMessage") or m
        media = "".join(
            f'<img class=chatlog__attachment-media src="{quote(a["url"].replace(chr(92), "/"))}" loading=lazy>'
            for a in body["attachments"] if "://" not in a["url"]
            and a["fileName"].rpartition(".")[2].lower() in ("png", "jpg", "jpeg", "gif", "webp"))
        rows.append(
            f'<div id=chatlog__message-container-{m["id"]} class=chatlog__message-container data-message-id={m["id"]}>'
            f'<div class=chatlog__message><span class=chatlog__author data-user-id={m["author"]["id"]}>'
            f'{html.escape(m["author"]["nickname"] or m["author"]["name"])}</span> '
            f'<span class=chatlog__timestamp>{html.escape(m["timestamp"][:16].replace("T", " "))}</span>'
            f'<div class=chatlog__content>{html.escape(body["content"])}</div>{media}</div></div>')
    return (
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
        f"<title>{html.escape(channel_name)}</title><style>"
        "body{background:#313338;color:#dbdee1;font:16px/1.4 'Segoe UI',sans-serif;margin:0;padding:16px}"
        ".chatlog__message-container{padding:8px 12px;border-radius:6px}"
        ".chatlog__message-container:target{background:#444037}"
        ".chatlog__author{font-weight:600;color:#fff}.chatlog__timestamp{color:#949ba4;font-size:12px}"
        ".chatlog__attachment-media{display:block;max-width:520px;max-height:360px;margin-top:6px;border-radius:6px}"
        "</style></head><body><div class=chatlog>" + "".join(rows) + "</div></body></html>")
