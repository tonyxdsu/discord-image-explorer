"""Build a demo export folder out of images of your own: one server channel, and placeholder
chats around it so the sidebar has something to list.

    python -m tools.stage_demo <output folder> [--base <export.json>] [--dated <folder>] [--spread <folder>]
                               [--also CHANNEL=<folder or image>[@YYYY-MM[-DD]]] [--blanks CHANNEL=COUNT]
                               [--direct NAME[=COUNT]] [--copy NAME=<export.json>] [--drop FILE]
                               [--move FILE=YYYY-MM-DDTHH:MM+HH:MM]
                               [--blanks-before YYYY-MM] [--server NAME] [--channel NAME] [--seed N]
    python -m app index <output folder> --data-dir <a data folder of its own>

For pictures of the app that other people will see. Each added image is posted as an attachment
by a made-up person:

  --dated   in the main channel, on the date in its file name (`..._20260817_201345...`, or with
            the month first as FFXIV writes it), else on the file's own date;
  --spread  in the main channel, at a made-up time. The images are shared out over the months
            the chat covers by each month's length, with at least six in every month while
            there are enough;
  --also    in another channel of the same server, or in the main channel when it names that,
            spread over the same months, or all in the one month or day named after an @ (not
            after the main channel's newest image, so that channel stays first in the sidebar). It
            takes a folder or one image, and entries that name the same channel add to it;
  --blanks  COUNT blank images in a channel of the server, spread over the year before
            --blanks-before, so they stay below its real ones;
  --direct  a direct chat with NAME, holding COUNT blank images from years back (default 1).
            A chat needs an image to be listed, and old blank ones stay at the far end of the
            timeline. The sidebar lists the direct chats in the order they are given here.

Every blank image is dated before --blanks-before (default 2020-03).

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

--drop leaves an image out of the demo. For a copied export, FILE is the name the file has in
the export's _Files folder: the file is not copied and its message loses that attachment. For an
added image, it is the image's own file name: it is posted and then taken out again, so the
other added images keep the times, people and words they had with it.

--move gives the message that holds an image of a copied export a new time, written with its
UTC offset (`2026-08-01T20:12-07:00`). FILE is the name it was posted under or its name in the
_Files folder. The main channel's span for --spread is taken before the move, so the move
changes nothing else.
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

    def unpost(self, posts: list[dict], drop: set[str]) -> list[dict]:
        """`posts` without those whose image is named in `drop`, whose saved files are deleted."""
        kept = []
        for post in posts:
            attachment = post["attachments"][0]
            if attachment["fileName"].lower() in drop:
                (self.assets / attachment["url"].rpartition("\\")[2]).unlink()
            else:
                kept.append(post)
        return kept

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
    parser.add_argument("--also", action="append", default=[], metavar="CHANNEL=PATH[@YYYY-MM[-DD]]",
                        help="a channel of the same server, holding that folder's images or that image, in that month or day if one is given")
    parser.add_argument("--blanks", action="append", default=[], metavar="CHANNEL=COUNT",
                        help="COUNT blank images in a channel of the server, older than its other images")
    parser.add_argument("--drop", action="append", default=[], metavar="FILE",
                        help="an image to leave out: its name in a copied export's _Files folder, or an added image's file name")
    parser.add_argument("--copy", action="append", default=[], metavar="NAME=EXPORT.JSON",
                        help="a copy of another DiscordChatExporter JSON export, as a chat called NAME")
    parser.add_argument("--direct", action="append", default=[], metavar="NAME[=COUNT]",
                        help="a direct chat with NAME, holding COUNT blank images from years back (default 1)")
    parser.add_argument("--blanks-before", default="2020-03", metavar="YYYY-MM",
                        help="every blank image is dated before this month (default: %(default)s)")
    parser.add_argument("--move", action="append", default=[], metavar="FILE=YYYY-MM-DDTHH:MM+HH:MM",
                        help="a new time for the message holding that image of a copied export")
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
        copied = copy_listed_images(messages, Path(args.base).parent, chat.assets, {name.lower() for name in args.drop})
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

    blank = io.BytesIO()
    Image.new("RGB", (1280, 720), BLANK).save(blank, "PNG")
    also: dict[str, list[tuple[list[Path], datetime, datetime]]] = {}
    for entry in args.also:
        name, _, path = entry.partition("=")
        begin, end = first, last
        if re.fullmatch(r".+@\d{4}-\d{2}(-\d{2})?", path):
            path, _, when = path.rpartition("@")
            day = len(when) > 7
            begin = datetime.strptime(when, "%Y-%m-%d" if day else "%Y-%m").replace(tzinfo=zone)
            following = begin.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1 if day else 32)
            end = min(last, following if day else following.replace(day=1))
        files = images_in(path) if Path(path).is_dir() else [Path(path)]
        also.setdefault(name, []).append((files, begin, end))
    blanks = {name: int(count) for name, _, count in (entry.partition("=") for entry in args.blanks)}
    blanks_before = datetime.strptime(args.blanks_before, "%Y-%m").replace(tzinfo=zone)
    if args.channel in blanks:
        sys.exit("--blanks is for the server's other channels, not the main one.")

    added = [chat.post(moment, PEOPLE[0], path.name, path) for moment, path in dated]
    added += [chat.post(moment, rng.choice(PEOPLE[1:]), path.name, path) for moment, path in spread]
    added += post_also(chat, also.pop(args.channel, []), rng)
    dropped = len(added)
    added = chat.unpost(added, {name.lower() for name in args.drop})
    dated = [(moment, path) for moment, path in dated if path.name.lower() not in {name.lower() for name in args.drop}]
    spread = [(moment, path) for moment, path in spread if path.name.lower() not in {name.lower() for name in args.drop}]
    dropped -= len(added)
    moves = {name.lower(): when for name, _, when in (entry.rpartition("=") for entry in args.move)}
    moved = move_messages(messages, moves)
    messages = sorted(messages + added, key=lambda m: datetime.fromisoformat(m["timestamp"]))  # stable: the copy keeps its order
    if args.base or added:
        chat.write(server, {**in_server, "name": args.channel}, messages, base.get("exportedAt"))
        by_month: dict[str, int] = {}
        for moment, _ in spread:
            by_month[moment.strftime("%Y-%m")] = by_month.get(moment.strftime("%Y-%m"), 0) + 1
        print(f"#{args.channel}: {len(messages) - len(added)} messages copied, with {copied} image files"
              + (f"; {dropped} added image(s) left out" if dropped else "") + (f"; {moved} message(s) moved" if moved else ""))
        print(f"  {len(dated)} images posted on their own dates"
              + (f", {min(m for m, _ in dated):%Y-%m} to {max(m for m, _ in dated):%Y-%m}" if dated else ""))
        print(f"  {len(spread)} images spread over the chat: " + ", ".join(f"{month} {count}" for month, count in sorted(by_month.items())))
        if len(added) > len(dated) + len(spread):
            print(f"  {len(added) - len(dated) - len(spread)} images added with --also: "
                  + ", ".join(post["timestamp"][:10] for post in added[len(dated) + len(spread):]))
    else:
        shutil.rmtree(chat.assets)  # no main channel was asked for

    # Other channels of the same server.
    for number, name in enumerate(dict.fromkeys([*also, *blanks]), start=1):
        other = Chat(out, f"{args.server} - Text Channels - {name}", CHANNEL_ID + number, rng)
        posts = post_also(other, also.get(name, []), rng)
        posts += [other.post(moment, rng.choice(PEOPLE), "image.png", blank.getvalue())
                  for moment in spread_over(blanks.get(name, 0), blanks_before - timedelta(days=366), blanks_before - timedelta(days=1), rng)]
        posts = other.unpost(posts, {name.lower() for name in args.drop})
        posts.sort(key=lambda post: post["timestamp"])
        other.write(server, {**in_server, "name": name}, posts)
        print(f"#{name}: {len(posts)} images ({blanks.get(name, 0)} blank), "
              + ", ".join(post["timestamp"][:10] for post in posts if post["attachments"][0]["fileName"] != "image.png"))

    # Direct chats, each with blank images from years back. Each one's newest image is older
    # than the one before it, so the sidebar lists them in the order given.
    newest = blanks_before.replace(hour=20)
    for number, entry in enumerate(args.direct, start=1):
        name, _, count = entry.partition("=")
        direct = Chat(out, f"Direct Messages - Private - {name}", CHANNEL_ID + 100 + number, rng)
        newest -= timedelta(days=rng.uniform(10, 40))
        moments, moment, total = [], newest, int(count or 1)
        gap = min(46.0, 400 * 24 / total)  # hours between posts on average: a chat spans 400 days at most, so it stays old
        for _ in range(total):
            moments.append(moment)
            moment -= timedelta(hours=rng.uniform(0.05 * gap, 1.95 * gap))
        posts = [direct.post(moment, name, "image.png", blank.getvalue()) for moment in reversed(moments)]
        direct.write({"id": "0", "name": "Direct Messages", "iconUrl": ""},
                     {"type": "DirectTextChat", "categoryId": "0", "category": "Private", "name": name}, posts)
        print(f"{name}: {len(posts)} blank images, {posts[0]['timestamp'][:7]} to {posts[-1]['timestamp'][:7]}")

    # Copies of other real exports, under new names.
    for number, entry in enumerate(args.copy, start=1):
        name, _, source = entry.partition("=")
        export = json.loads(Path(source).read_text(encoding="utf-8-sig"))
        is_direct = str(export["channel"].get("type") or "").startswith("Direct")
        copy = Chat(out, f"Direct Messages - Private - {name}" if is_direct else f"{args.server} - Text Channels - {name}",
                    CHANNEL_ID + 200 + number, rng)
        files = copy_listed_images(export["messages"], Path(source).parent, copy.assets, {name.lower() for name in args.drop})
        renamed = rename_person(export["messages"], str(export["channel"].get("name") or ""), name) if is_direct else 0
        moved = move_messages(export["messages"], moves)
        export["messages"].sort(key=lambda m: datetime.fromisoformat(m["timestamp"]))
        if is_direct:
            copy.write({"id": "0", "name": "Direct Messages", "iconUrl": ""},
                       {"type": export["channel"]["type"], "categoryId": "0", "category": "Private", "name": name},
                       export["messages"], export.get("exportedAt"))
        else:
            copy.write(server, {**in_server, "name": name}, export["messages"], export.get("exportedAt"))
        print(f"{name}: {len(export['messages'])} messages copied, with {files} image files; {renamed} person renamed with the chat"
              + (f"; {moved} message(s) moved" if moved else ""))
    print(f"Written to {out}")


def attachments_of(message: dict) -> list[dict]:
    """A message's attachments, with those it carries inside a forwarded message."""
    return (message.get("attachments") or []) + ((message.get("forwardedMessage") or {}).get("attachments") or [])


def is_image(attachment: dict) -> bool:
    return Path(attachment.get("fileName") or "").suffix.lower() in SUFFIXES and "://" not in (attachment.get("url") or "")


def post_also(chat: Chat, batches: list[tuple[list[Path], datetime, datetime]], rng: random.Random) -> list[dict]:
    """Post each batch of --also images in its own span of time, by made-up people."""
    return [chat.post(moment, rng.choice(PEOPLE), path.name, path)
            for files, begin, end in batches
            for moment, path in zip(sorted(spread_over(len(files), begin, end, rng)), files)]


def copy_listed_images(messages: list[dict], base_dir: Path, assets: Path, drop: set[str] = frozenset()) -> int:
    """Copy the image files the messages list into `assets` and point each attachment at its copy.
    Other attachments are pointed there too, without their files, as the importer skips them.
    An attachment whose file is named in `drop` is taken off its message."""
    copied = 0
    for message in messages:
        for holder in (message, message.get("forwardedMessage") or {}):
            if holder.get("attachments"):
                holder["attachments"] = [a for a in holder["attachments"]
                                         if "://" in (a.get("url") or "") or Path((a.get("url") or "").replace("\\", "/")).name.lower() not in drop]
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


def move_messages(messages: list[dict], moves: dict[str, str]) -> int:
    """Give each message holding an image named in `moves` (by its posted or saved name) that
    time. Returns how many messages were moved."""
    moved = 0
    for message in messages:
        for attachment in attachments_of(message):
            names = {str(attachment.get("fileName") or "").lower(),
                     Path(str(attachment.get("url") or "").replace("\\", "/")).name.lower()}
            when = next((moves[name] for name in names if name in moves), None)
            if when:
                message["timestamp"] = datetime.fromisoformat(when).isoformat(timespec="milliseconds")
                moved += 1
                break
    return moved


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
