"""Build a demo export folder out of images of your own: one server channel, and placeholder
chats around it so the sidebar has something to list.

    python -m tools.stage_demo <output folder> [--base <export.json>] [--dated <folder>] [--spread <folder>]
                               [--also CHANNEL=<folder>[@YYYY-MM]] [--direct NAME[=COUNT]]
                               [--copy NAME=<export.json>]
                               [--server NAME] [--channel NAME] [--seed N]
    python -m app index <output folder> --data-dir <a data folder of its own>

For pictures of the app that other people will see. Each added image is posted as an attachment
by a made-up person:

  --dated   in the main channel, on the date in its file name (`..._20260817_201345...`, or with
            the month first as FFXIV writes it), else on the file's own date;
  --spread  in the main channel, at a made-up time. The images are shared out over the months
            the chat covers by each month's length, with at least six in every month while
            there are enough;
  --also    in another channel of the same server, spread over the same months, or all in the
            one month named after an @;
  --direct  a direct chat with NAME, holding COUNT blank images from years back (default 1).
            A chat needs an image to be listed, and old blank ones stay at the far end of the
            timeline.

With --base the main channel starts as a copy of a real DiscordChatExporter JSON export: its
messages and the image files they list, under the server and channel name given here and ids of
its own, so neither the real names nor the real ids reach the demo. Nothing from the export is
printed. Its people keep their names, which the app shows beside an image in the large view, so
look over every picture before anyone else sees it.

Without --base the main channel holds the added images only, and with none of --base, --dated
and --spread it is left out.

--copy adds a copy of another real export as a chat called NAME, in the same way: its messages
and listed image files, with ids of its own. In a direct chat, the person the chat was named
after is renamed too, as author and where mentioned. Message text is left as it is.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

from app.images import SUFFIXES
from tools.fake_export import DISCORD_EPOCH_MS, picture

CHANNEL_ID, SERVER_ID = 1100000000000000100, 1100000000000000900
PEOPLE = ["Mira", "tov", "Kestrel", "junebug", "Pax"]  # made up; the first one posts the dated images
SMALL_TALK = ["", "", "", "", "", "lol", "look at this", "saving this one", "from last night", "this one again"]
STAMP = re.compile(r"(\d{8})_(\d{6})")
FEWEST = 6  # images a month gets from --spread, while there are enough to go round
BLANK = (26, 27, 31)  # the colour of a tile that has not loaded


class Chat:
    """One chat being written: its JSON file, the assets folder beside it, and the ids it has used."""

    def __init__(self, out: Path, title: str, channel_id: int, rng: random.Random):
        self.id, self.rng = channel_id, rng
        self.json_path = out / f"{title} [{channel_id}].json"
        self.assets = out / f"{self.json_path.name}_Files"
        self.assets.mkdir(parents=True)
        self.used: set[int] = set()
        self.avatars: dict[str, str] = {}

    def save(self, name: str, content: Path | bytes, url: str) -> str:
        """Save an asset under the kind of name the exporter gives it, and return the path the JSON records."""
        stem, dot, extension = name.rpartition(".")
        saved = f"{stem}-{hashlib.sha256(url.encode()).hexdigest()[:16].upper()}{dot}{extension}"
        if isinstance(content, bytes):
            (self.assets / saved).write_bytes(content)
        else:
            shutil.copy2(content, self.assets / saved)
        return f"{self.assets.name}\\{saved}"

    def snowflake(self, moment: datetime) -> int:
        """An id shaped like Discord's, which carries its time, and that nothing in the chat has yet."""
        while True:
            made = ((int(moment.timestamp() * 1000) - DISCORD_EPOCH_MS) << 22) | self.rng.randrange(1 << 22)
            if made not in self.used:
                self.used.add(made)
                return made

    def post(self, moment: datetime, person: str, name: str, content: Path | bytes) -> dict:
        """A message from `person` with one image attached."""
        number = int(hashlib.sha256(person.encode()).hexdigest()[:8], 16)
        if person not in self.avatars:
            self.avatars[person] = self.save("avatar.png", picture((number % 200, 120, 200 - number % 150), (64, 64)),
                                             f"https://cdn/avatars/{number}")
        message_id, attachment_id = self.snowflake(moment), self.snowflake(moment - timedelta(seconds=2))
        url = f"https://cdn.discordapp.com/attachments/{self.id}/{attachment_id}/{name}"  # hashed for the saved name only
        size = len(content) if isinstance(content, bytes) else content.stat().st_size
        return {"id": str(message_id), "type": "Default", "timestamp": moment.isoformat(timespec="milliseconds"),
                "timestampEdited": None, "callEndedTimestamp": None, "isPinned": False, "content": self.rng.choice(SMALL_TALK),
                "author": {"id": str(200000000000000000 + number), "name": person.lower().replace(" ", ""), "discriminator": "0000",
                           "nickname": person, "color": None, "isBot": False, "roles": [], "avatarUrl": self.avatars[person]},
                "attachments": [{"id": str(attachment_id), "url": self.save(name, content, url), "fileName": name, "fileSizeBytes": size}],
                "embeds": [], "stickers": [], "reactions": [], "mentions": [], "inlineEmojis": []}

    def write(self, guild: dict, channel: dict, messages: list[dict], exported_at: str | None = None) -> None:
        newest = datetime.fromisoformat(messages[-1]["timestamp"]) if messages else datetime(2026, 11, 20, tzinfo=timezone.utc)
        export = {
            "guild": guild,
            "channel": {"id": str(self.id), **channel, "topic": None},
            "dateRange": {"after": None, "before": None},
            "exportedAt": exported_at or (newest + timedelta(days=1)).isoformat(timespec="milliseconds"),
            "messages": messages,
            "messageCount": len(messages),
        }
        self.json_path.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a demo export folder from your own images.")
    parser.add_argument("output_folder", help="created here; must be new or empty")
    parser.add_argument("--base", help="a DiscordChatExporter JSON export to copy and rename")
    parser.add_argument("--dated", action="append", default=[], metavar="FOLDER", help="images posted on their own dates")
    parser.add_argument("--spread", action="append", default=[], metavar="FOLDER", help="images spread over the chat's months")
    parser.add_argument("--also", action="append", default=[], metavar="CHANNEL=FOLDER[@YYYY-MM]",
                        help="another channel of the same server, holding that folder's images, in that month if one is given")
    parser.add_argument("--copy", action="append", default=[], metavar="NAME=EXPORT.JSON",
                        help="a copy of another DiscordChatExporter JSON export, as a chat called NAME")
    parser.add_argument("--direct", action="append", default=[], metavar="NAME[=COUNT]",
                        help="a direct chat with NAME, holding COUNT blank images from years back (default 1)")
    parser.add_argument("--server", default="Raid Night", help="the server's name in the demo (default: %(default)s)")
    parser.add_argument("--channel", default="general", help="the main channel's name in the demo (default: %(default)s)")
    parser.add_argument("--seed", type=int, default=1, help="the same seed gives the same demo (default: %(default)s)")
    args = parser.parse_args()
    out = Path(args.output_folder)
    if out.exists() and any(out.iterdir()):
        sys.exit(f"{out} is not empty. Start from a new folder, and from a new data folder when indexing it.")
    rng = random.Random(args.seed)
    server = {"id": str(SERVER_ID), "name": args.server, "iconUrl": ""}
    in_server = {"type": "GuildTextChat", "categoryId": str(SERVER_ID + 1), "category": "Text Channels"}

    # The main channel.
    chat = Chat(out, f"{args.server} - Text Channels - {args.channel}", CHANNEL_ID, rng)
    base, messages, copied = {}, [], 0
    if args.base:
        base = json.loads(Path(args.base).read_text(encoding="utf-8-sig"))
        messages = base["messages"]
        copied = copy_listed_images(messages, Path(args.base).parent, chat.assets)
    chat.used = {int(m["id"]) for m in messages} | {int(a["id"]) for m in messages for a in attachments_of(m)}
    with_images = [datetime.fromisoformat(m["timestamp"]) for m in messages if any(is_image(a) for a in attachments_of(m))]
    zone = with_images[-1].tzinfo if with_images else timezone.utc

    dated = [(when_taken(path, zone) + timedelta(minutes=rng.uniform(1, 25)), path)
             for folder in args.dated for path in images_in(folder)]
    moments = with_images or [moment for moment, _ in dated]
    first, last = (min(moments), max(moments)) if moments else (datetime(2026, 8, 1, tzinfo=zone), datetime(2026, 11, 20, tzinfo=zone))
    to_spread = [path for folder in args.spread for path in images_in(folder)]
    rng.shuffle(to_spread)
    spread = list(zip(spread_over(len(to_spread), first, last, rng), to_spread))

    added = [chat.post(moment, PEOPLE[0], path.name, path) for moment, path in dated]
    added += [chat.post(moment, rng.choice(PEOPLE[1:]), path.name, path) for moment, path in spread]
    messages = sorted(messages + added, key=lambda m: datetime.fromisoformat(m["timestamp"]))  # stable: the copy keeps its order
    if args.base or args.dated or args.spread:
        chat.write(server, {**in_server, "name": args.channel}, messages, base.get("exportedAt"))
        by_month: dict[str, int] = {}
        for moment, _ in spread:
            by_month[moment.strftime("%Y-%m")] = by_month.get(moment.strftime("%Y-%m"), 0) + 1
        print(f"#{args.channel}: {len(messages) - len(added)} messages copied, with {copied} image files")
        print(f"  {len(dated)} images posted on their own dates"
              + (f", {min(m for m, _ in dated):%Y-%m} to {max(m for m, _ in dated):%Y-%m}" if dated else ""))
        print(f"  {len(spread)} images spread over the chat: " + ", ".join(f"{month} {count}" for month, count in sorted(by_month.items())))
    else:
        shutil.rmtree(chat.assets)  # no main channel was asked for

    # Other channels of the same server.
    for number, entry in enumerate(args.also, start=1):
        name, _, folder = entry.partition("=")
        begin, end = first, last
        if re.fullmatch(r".+@\d{4}-\d{2}", folder):
            folder, _, month = folder.rpartition("@")
            begin = max(first, datetime.strptime(month, "%Y-%m").replace(tzinfo=zone))
            end = min(last, (begin.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0))
        other = Chat(out, f"{args.server} - Text Channels - {name}", CHANNEL_ID + number, rng)
        files = images_in(folder)
        posts = [other.post(moment, rng.choice(PEOPLE), path.name, path)
                 for moment, path in zip(sorted(spread_over(len(files), begin, end, rng)), files)]
        other.write(server, {**in_server, "name": name}, posts)
        print(f"#{name}: {len(posts)} images")

    # Direct chats, each with blank images from years back.
    blank = io.BytesIO()
    Image.new("RGB", (1280, 720), BLANK).save(blank, "PNG")
    for number, entry in enumerate(args.direct, start=1):
        name, _, count = entry.partition("=")
        direct = Chat(out, f"Direct Messages - Private - {name}", CHANNEL_ID + 100 + number, rng)
        moment = datetime(2019, 1, 1, 20, 0, tzinfo=zone) + timedelta(days=rng.uniform(0, 1000))
        posts = []
        for _ in range(int(count or 1)):
            posts.append(direct.post(moment, name, "image.png", blank.getvalue()))
            moment += timedelta(hours=rng.uniform(2, 90))
        direct.write({"id": "0", "name": "Direct Messages", "iconUrl": ""},
                     {"type": "DirectTextChat", "categoryId": "0", "category": "Private", "name": name}, posts)
        print(f"{name}: {len(posts)} blank images, {posts[0]['timestamp'][:7]}")

    # Copies of other real exports, under new names.
    for number, entry in enumerate(args.copy, start=1):
        name, _, source = entry.partition("=")
        export = json.loads(Path(source).read_text(encoding="utf-8-sig"))
        is_direct = str(export["channel"].get("type") or "").startswith("Direct")
        copy = Chat(out, f"Direct Messages - Private - {name}" if is_direct else f"{args.server} - Text Channels - {name}",
                    CHANNEL_ID + 200 + number, rng)
        files = copy_listed_images(export["messages"], Path(source).parent, copy.assets)
        renamed = rename_person(export["messages"], str(export["channel"].get("name") or ""), name) if is_direct else 0
        if is_direct:
            copy.write({"id": "0", "name": "Direct Messages", "iconUrl": ""},
                       {"type": export["channel"]["type"], "categoryId": "0", "category": "Private", "name": name},
                       export["messages"], export.get("exportedAt"))
        else:
            copy.write(server, {**in_server, "name": name}, export["messages"], export.get("exportedAt"))
        print(f"{name}: {len(export['messages'])} messages copied, with {files} image files; {renamed} person renamed with the chat")
    print(f"Written to {out}")


def attachments_of(message: dict) -> list[dict]:
    """A message's attachments, with those it carries inside a forwarded message."""
    return (message.get("attachments") or []) + ((message.get("forwardedMessage") or {}).get("attachments") or [])


def is_image(attachment: dict) -> bool:
    return Path(attachment.get("fileName") or "").suffix.lower() in SUFFIXES and "://" not in (attachment.get("url") or "")


def copy_listed_images(messages: list[dict], base_dir: Path, assets: Path) -> int:
    """Copy the image files the messages list into `assets` and point each attachment at its copy.
    Other attachments are pointed there too, without their files, as the importer skips them."""
    copied = 0
    for message in messages:
        for attachment in attachments_of(message):
            url = attachment.get("url") or ""
            if "://" in url:
                continue
            source = Path(os.path.normpath(base_dir / url.replace("\\", "/")))
            attachment["url"] = f"{assets.name}\\{source.name}"
            if is_image(attachment) and source.is_file() and not (assets / source.name).exists():
                shutil.copy2(source, assets / source.name)
                copied += 1
    return copied


def rename_person(messages: list[dict], old: str, new: str) -> int:
    """Give the person a direct chat was named after the chat's new name, wherever a message
    names them as its author or mentions them. Returns how many people that was: 1, or 0 when
    nobody in the chat goes by the chat's old name."""
    renamed = set()
    for message in messages:
        for person in [message.get("author") or {}, *(message.get("mentions") or [])]:
            if old and old.lower() in (str(person.get("name") or "").lower(), str(person.get("nickname") or "").lower()):
                person["name"], person["nickname"] = new.lower().replace(" ", ""), new
                renamed.add(person.get("id"))
    return len(renamed)


def images_in(folder: str) -> list[Path]:
    return sorted(path for path in Path(folder).iterdir() if path.suffix.lower() in SUFFIXES)


def when_taken(path: Path, zone) -> datetime:
    """The date and time in a file's name, as a game's screenshot carries it with the year first
    or the month first, else the file's own."""
    match = STAMP.search(path.name)
    for order in ("%Y%m%d%H%M%S", "%m%d%Y%H%M%S") if match else ():
        try:
            taken = datetime.strptime("".join(match.groups()), order)
        except ValueError:
            continue
        if 2000 <= taken.year <= 2100:
            return taken.replace(tzinfo=zone)
    return datetime.fromtimestamp(path.stat().st_mtime, zone)


def spread_over(count: int, first: datetime, last: datetime, rng: random.Random) -> list[datetime]:
    """`count` moments between `first` and `last`. Every calendar month in that span gets a share
    by its length, and no fewer than FEWEST while there are enough. Most fall in the evening."""
    if count == 0:
        return []
    months, start = [], first
    while start < last:
        following = (start.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)
        months.append((start, min(following, last)))
        start = following
    months = months or [(first, first + timedelta(hours=1))]
    lengths = [(end - begin).total_seconds() for begin, end in months]
    floor = min(FEWEST, count // len(months))
    shares = [max(floor, round(count * length / sum(lengths))) for length in lengths]
    while sum(shares) != count:  # rounding and the floor can leave the total a few off
        longest_first = sorted(range(len(shares)), key=lambda index: -shares[index])
        index = next((i for i in longest_first if shares[i] > floor), longest_first[0]) if sum(shares) > count else longest_first[0]
        shares[index] += 1 if sum(shares) < count else -1
    moments = []
    for (begin, end), share in zip(months, shares):
        for _ in range(share):
            moment = begin + (end - begin) * rng.random()
            evening = moment.replace(hour=0, minute=0, second=0) + timedelta(hours=rng.triangular(9, 25.5, 21.5))
            moments.append(evening if begin <= evening <= end else moment)
    return moments


if __name__ == "__main__":
    main()
