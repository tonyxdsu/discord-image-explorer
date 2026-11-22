"""Pages of Discord's own image search become an export folder the importer can read.

Discord's client can list a chat's images itself: a search for `has:image` returns 25 messages
a page, and each message names its attachments' ids, file names, sizes and download links.
This module takes such pages, downloads the image files they list, and writes a folder shaped
like a DiscordChatExporter export, so the rest of the app reads it like any other.

The pages come from a recording of the client's own traffic: a HAR file saved from the
Network tab of the developer tools. Nothing here asks Discord for a page of results, and
nothing here holds or sends a login. The only requests made are for the listed files, to
Discord's file servers, with the links the client was given. Those links stop working within
a day, so files are fetched when the folder is written.

Writing is repeatable. A later recording of the same chat adds its messages to the same file,
and a file already on disk is never fetched again.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlsplit

from . import __version__
from .images import SUFFIXES
from .importer import read_export

# The client's search request for one private chat, and the same for a whole server.
CHAT_SEARCH = re.compile(r"/api/v\d+/channels/(\d+)/messages/search$")
SERVER_SEARCH = re.compile(r"/api/v\d+/guilds/\d+/messages/search$")

# Files are fetched from these hosts and no others. A recording is a file from outside the
# app, and it must not be able to send the app anywhere else.
FILE_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}

# Request headers that amount to a login. A recording saved the default ("sanitized") way
# has neither.
LOGIN_HEADERS = {"authorization", "cookie"}

USER_AGENT = f"DiscordImageExplorer/{__version__}"
DOWNLOADS_AT_ONCE = 4
TIMEOUT_S = 30
RETRY_WAITS_S = (1.0, 3.0)  # a busy or failing server gets two more tries; a dead link gets none

CHANNEL_KINDS = {1: "DirectTextChat", 3: "DirectGroupTextChat"}  # the exporter's names
REPLY, FORWARD = 19, 1  # a message's type, and a message reference's type


class Gone(Exception):
    """The link has expired or the file was deleted. Trying again cannot help."""


class Failed(Exception):
    """The file could not be fetched this time."""


@dataclass
class Recording:
    pages: list[tuple[int, dict]] = field(default_factory=list)  # (channel id, the response)
    with_login: int = 0     # requests in the file that carry a login
    server_pages: int = 0   # result pages of a server-wide search, which are not read yet
    unreadable: int = 0     # search responses that failed, or whose body the recording dropped


@dataclass
class ListingResult:
    chats: int = 0
    pages: int = 0
    messages: int = 0       # messages with an image attachment, in the files written
    new_messages: int = 0
    link_only: int = 0      # results with no image attachment: a link to an image or a GIF
    files: int = 0          # image files those messages list
    downloaded: int = 0
    already_here: int = 0
    gone: int = 0           # the link had expired, or the file is deleted
    failed: int = 0
    not_fetched: int = 0    # left as links because downloading was turned off or interrupted


def read_har(path: Path) -> Recording:
    """The image-search result pages in a HAR file. Requests of every other kind are ignored,
    and so are the headers of the ones that are read, beyond noticing a login."""
    har = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    recording = Recording()
    for entry in har["log"]["entries"]:
        request, response = entry.get("request") or {}, entry.get("response") or {}
        names = {str(header.get("name", "")).lower() for header in request.get("headers") or []}
        if names & LOGIN_HEADERS or request.get("cookies"):
            recording.with_login += 1
        url = urlsplit(request.get("url") or "")
        host = url.hostname or ""
        if host != "discord.com" and not host.endswith(".discord.com"):
            continue
        if SERVER_SEARCH.search(url.path):
            recording.server_pages += 1
            continue
        match = CHAT_SEARCH.search(url.path)
        if not match:
            continue
        content = response.get("content") or {}
        text = content.get("text")
        try:
            if response.get("status") != 200 or text is None:
                raise ValueError("no result page")
            if content.get("encoding") == "base64":
                text = base64.b64decode(text).decode("utf-8")
            body = json.loads(text)
            if not isinstance(body.get("messages"), list):
                raise ValueError("no messages")
        except (ValueError, AttributeError):
            recording.unreadable += 1
            continue
        recording.pages.append((int(match.group(1)), body))
    return recording


def write_listing(pages: Iterable[tuple[int, dict]], folder: Path, *, download: bool = True,
                  fetch: Callable[[str, Path], None] | None = None,
                  report: Callable[[str], None] = lambda line: None) -> ListingResult:
    """Write one export per chat into `folder` from result pages, and fetch their image files.

    `report` receives one line per chat. Lines name chats by id, never by name. `fetch` saves
    the file behind a link to a path; it raises Gone or Failed.
    """
    fetch = fetch or fetch_file
    folder = Path(os.path.abspath(folder))
    by_chat: dict[int, list[dict]] = {}
    for channel_id, body in pages:
        by_chat.setdefault(channel_id, []).append(body)

    total = ListingResult()
    for channel_id, bodies in by_chat.items():
        result = _write_chat(channel_id, bodies, folder, download, fetch)
        for name in ListingResult.__dataclass_fields__:
            setattr(total, name, getattr(total, name) + getattr(result, name))
        report(f"Chat {channel_id}: {result.pages} page(s), {result.messages} messages with an image "
               f"({result.new_messages} new), {result.files} image files: {result.downloaded} downloaded, "
               f"{result.already_here} already here")
        if result.gone:
            report(f"  {result.gone} file(s) could not be fetched: the link has expired or the file was deleted. "
                   "Links last less than a day; record the listing again and run this again.")
        if result.failed:
            report(f"  {result.failed} file(s) failed to download. Run this again to retry them.")
        if result.not_fetched:
            report(f"  {result.not_fetched} file(s) were left as links.")
        if result.link_only:
            report(f"  {result.link_only} result(s) had no image attachment (a link to an image or a GIF) "
                   "and were left out.")
    return total


def _write_chat(channel_id: int, bodies: list[dict], folder: Path, download: bool,
                fetch: Callable[[str, Path], None]) -> ListingResult:
    result = ListingResult(chats=1, pages=len(bodies))
    json_path = folder / f"Discord image listing [{channel_id}].json"
    files_dir = folder / f"{json_path.name}_Files"
    earlier = read_export(json_path) if json_path.is_file() else None

    messages = {int(m["id"]): m for m in (earlier or {}).get("messages", [])}
    known = set(messages)
    channel, listed, link_only = None, None, set()
    for body in bodies:
        channel = next((c for c in body.get("channels") or [] if str(c.get("id")) == str(channel_id)), channel)
        if isinstance(body.get("total_results"), int):
            listed = body["total_results"]
        for group in body["messages"]:
            for hit in group:
                message = _export_message(hit)
                if any(_is_image(a) for a in _attachments(message)):
                    messages[int(message["id"])] = message
                else:
                    link_only.add(int(message["id"]))
    result.link_only = len(link_only - messages.keys())
    result.messages = len(messages)
    result.new_messages = len(messages.keys() - known)

    # A file's place on disk follows from its attachment id, so what is already there is
    # found without asking the earlier JSON, and an interrupted run loses nothing.
    wanted = {}  # attachment id -> (attachment, target)
    for message in messages.values():
        for attachment in _attachments(message):
            if _is_image(attachment):
                wanted[attachment["id"]] = (attachment, files_dir / _saved_name(attachment))
    result.files = len(wanted)
    jobs = [(a, target) for a, target in wanted.values() if not target.is_file()]
    result.already_here = result.files - len(jobs)

    interrupted = False
    if download and jobs:
        files_dir.mkdir(parents=True, exist_ok=True)

        def get(job: tuple[dict, Path]) -> str:
            attachment, target = job
            if "://" not in attachment["url"]:
                return "gone"  # recorded as saved by an earlier run, but the file has been removed
            try:
                fetch(attachment["url"], target)
            except Gone:
                return "gone"
            except Failed:
                return "failed"
            return "downloaded"

        pool = ThreadPoolExecutor(max_workers=DOWNLOADS_AT_ONCE)
        try:
            for done in as_completed([pool.submit(get, job) for job in jobs]):
                outcome = done.result()
                setattr(result, outcome, getattr(result, outcome) + 1)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    result.not_fetched = len(jobs) - result.downloaded - result.gone - result.failed

    for attachment, target in wanted.values():
        if target.is_file():
            attachment["url"] = f"{files_dir.name}\\{target.name}"  # as the exporter writes it

    ordered = [messages[key] for key in sorted(messages)]
    export = {
        "guild": {"id": "0", "name": "Direct Messages", "iconUrl": ""},
        "channel": _export_channel(channel_id, channel, earlier),
        "dateRange": {"after": None, "before": None},
        "exportedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        # Not the exporter's: says where this file came from, and how many results Discord
        # counted, so a partial listing can be told from a whole one.
        "imageListing": {"has": "image", "totalResults": listed},
        "messages": ordered,
        "messageCount": len(ordered),
    }
    folder.mkdir(parents=True, exist_ok=True)
    partial = json_path.with_name(json_path.name + ".part")
    partial.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(partial, json_path)
    if interrupted:
        raise KeyboardInterrupt
    return result


def _export_message(hit: dict) -> dict:
    """One message of a result page, in the exporter's JSON shape."""
    author = hit["author"]
    reference = hit.get("message_reference") or {}
    snapshots = hit.get("message_snapshots") or []
    message = {
        "id": str(hit["id"]),
        "type": "Reply" if hit.get("type") == REPLY else "Default",
        "timestamp": hit["timestamp"],
        "timestampEdited": hit.get("edited_timestamp"),
        "callEndedTimestamp": None,
        "isPinned": bool(hit.get("pinned")),
        "content": hit.get("content") or "",
        "author": {"id": str(author["id"]), "name": author.get("username") or "",
                   "discriminator": author.get("discriminator") or "0000",
                   "nickname": author.get("global_name") or author.get("username") or "",
                   "color": None, "isBot": bool(author.get("bot")), "roles": [], "avatarUrl": ""},
        "attachments": [_export_attachment(a) for a in hit.get("attachments") or []],
        "embeds": [],  # link previews are not imported
        "stickers": [],
        "reactions": [],
        "mentions": [],
    }
    if reference.get("message_id"):
        message["reference"] = {"type": "Forward" if reference.get("type") == FORWARD else "Default",
                                "messageId": str(reference["message_id"]),
                                "channelId": str(reference.get("channel_id") or ""),
                                "guildId": reference.get("guild_id")}
    if snapshots:  # a forwarded message carries the original's text and files
        original = snapshots[0].get("message") or {}
        message["forwardedMessage"] = {
            "timestamp": original.get("timestamp"), "timestampEdited": original.get("edited_timestamp"),
            "content": original.get("content") or "",
            "attachments": [_export_attachment(a) for a in original.get("attachments") or []],
            "embeds": [], "stickers": []}
    message["inlineEmojis"] = []
    return message


def _export_attachment(attachment: dict) -> dict:
    return {"id": str(attachment["id"]), "url": attachment["url"],
            "fileName": attachment.get("filename") or "", "fileSizeBytes": attachment.get("size") or 0}


def _export_channel(channel_id: int, channel: dict | None, earlier: dict | None) -> dict:
    before = (earlier or {}).get("channel") or {}
    if channel is None:
        name, kind = before.get("name") or "", before.get("type") or "DirectTextChat"
    else:
        people = [r.get("global_name") or r.get("username") or "" for r in channel.get("recipients") or []]
        name = channel.get("name") or ", ".join(p for p in people if p)
        kind = CHANNEL_KINDS.get(channel.get("type"), "DirectTextChat")
    return {"id": str(channel_id), "type": kind, "categoryId": "0", "category": "Private",
            "name": name or f"Chat {channel_id}", "topic": None}


def _attachments(message: dict) -> list[dict]:
    return message["attachments"] + (message.get("forwardedMessage") or {}).get("attachments", [])


def _is_image(attachment: dict) -> bool:
    """The importer's own test, so a file is fetched exactly when it would be imported."""
    return Path(attachment["fileName"]).suffix.lower() in SUFFIXES


def _saved_name(attachment: dict) -> str:
    """The attachment id, then the posted name with anything Windows refuses replaced."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", attachment["fileName"]).strip(" .")
    stem, dot, suffix = name.rpartition(".")
    return f"{attachment['id']}-{stem[:100]}{dot}{suffix}"


def fetch_file(url: str, target: Path, *, urlopen: Callable = urllib.request.urlopen,
               sleep: Callable[[float], None] = time.sleep) -> None:
    """Save the file behind one of Discord's attachment links. No login is sent.

    The file appears under its final name only when it is complete.
    """
    if not _is_discord_file(url):
        raise Failed("not a link to Discord's file servers")
    partial = target.with_name(target.name + ".part")
    for wait in (*RETRY_WAITS_S, None):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(request, timeout=TIMEOUT_S) as response:
                if not _is_discord_file(response.geturl()):  # a redirect led somewhere else
                    raise Failed("redirected away from Discord's file servers")
                with open(partial, "wb") as out:
                    while chunk := response.read(1 << 16):
                        out.write(chunk)
            if partial.stat().st_size == 0:
                raise Failed("empty file")
            os.replace(partial, target)
            return
        except urllib.error.HTTPError as error:
            if error.code in (403, 404, 410):
                raise Gone(str(error.code)) from None
            if error.code != 429 and error.code < 500:
                raise Failed(str(error.code)) from None
        except Failed:
            raise
        except (OSError, http.client.HTTPException):  # timeouts and dropped connections
            pass
        finally:
            partial.unlink(missing_ok=True)
        if wait is not None:
            sleep(wait)
    raise Failed("no answer")


def _is_discord_file(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname in FILE_HOSTS
