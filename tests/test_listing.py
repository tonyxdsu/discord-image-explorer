"""Pages of Discord's image search, written as an export folder and read by the importer.

Every page here is generated, and no test touches the network: the download is a stand-in
that hands out generated pictures.
"""
from __future__ import annotations

import base64
import io
import json
import urllib.error
from pathlib import Path

import pytest

from app import listing
from app.__main__ import main
from app.importer import import_folder, read_export
from app.listing import Failed, Gone, fetch_file, read_har, write_listing
from tools.fake_export import picture

CHAT = 1100000000000000007
EPOCH_MS = 1420070400000
PEOPLE = [{"id": "200000000000000001", "username": "demo_user", "global_name": "Demo User", "discriminator": "0"},
          {"id": "200000000000000002", "username": "demo_friend", "global_name": None, "discriminator": "0"}]


def rows(library, sql, *args):
    with library.db() as con:
        return con.execute(sql, args).fetchall()


class Files:
    """Stands in for Discord's file servers: knows what is behind each link, and counts requests."""

    def __init__(self):
        self.content: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.gone: set[str] = set()
        self.failing: set[str] = set()

    def __call__(self, url: str, target: Path) -> None:
        self.requests.append(url)
        if url in self.gone:
            raise Gone("404")
        if url in self.failing:
            raise Failed("503")
        target.write_bytes(self.content[url])


class Chat:
    """Builds messages the way a result page carries them."""

    def __init__(self, files: Files, signature: str = "a1"):
        self.files, self.signature, self.count = files, signature, 0

    def attachment(self, attachment_id: int, name: str, content: bytes, kind: str = "image/png") -> dict:
        url = f"https://cdn.discordapp.com/attachments/{CHAT}/{attachment_id}/{name}?ex=6a&is=69&hm={self.signature}"
        self.files.content[url] = content
        return {"id": str(attachment_id), "filename": name, "size": len(content), "url": url,
                "proxy_url": url.replace("cdn.discordapp.com", "media.discordapp.net"),
                "content_type": kind, "width": 320, "height": 180}

    def message(self, files: list[tuple[str, bytes]] = (), text: str = "", author: int = 0,
                reply_to: int | None = None, embeds: list[dict] = (), forwarded: bool = False,
                minute: int | None = None) -> dict:
        self.count += 1
        minute = self.count if minute is None else minute
        ms = 1_790_000_000_000 + minute * 60_000
        message_id = ((ms - EPOCH_MS) << 22) | minute
        attachments = [self.attachment(message_id + ((n + 1) << 12), name, content)
                       for n, (name, content) in enumerate(files)]
        stamp = f"2026-09-{1 + minute // 1440:02d}T{minute // 60 % 24:02d}:{minute % 60:02d}:07.250000+00:00"
        message = {"id": str(message_id), "type": 19 if reply_to else 0, "content": text, "channel_id": str(CHAT),
                   "author": PEOPLE[author], "attachments": attachments, "embeds": list(embeds), "mentions": [],
                   "pinned": False, "timestamp": stamp, "edited_timestamp": None, "flags": 0, "hit": True}
        if reply_to:
            message["message_reference"] = {"type": 0, "channel_id": str(CHAT), "message_id": str(reply_to)}
        if forwarded:
            message.update(content="", attachments=[], message_reference={
                "type": 1, "channel_id": "999000000000000002", "message_id": "999000000000000001"})
            message["message_snapshots"] = [{"message": {
                "content": text, "attachments": attachments, "embeds": [], "timestamp": stamp,
                "edited_timestamp": None, "type": 0}}]
        return message


def page(messages: list[dict], total: int | None = None) -> tuple[int, dict]:
    """One result page: newest first, each message in a list of its own, as Discord sends them."""
    newest_first = sorted(messages, key=lambda m: int(m["id"]), reverse=True)
    return CHAT, {"analytics_id": "x", "doing_deep_historical_index": False,
                  "total_results": len(messages) if total is None else total,
                  "messages": [[m] for m in newest_first],
                  "channels": [{"id": str(CHAT), "type": 1, "flags": 0, "recipients": [PEOPLE[1]]}]}


def har(entries: list[dict]) -> str:
    return json.dumps({"log": {"version": "1.2", "creator": {"name": "WebInspector"}, "entries": entries}})


def har_entry(url: str, body: dict | None, status: int = 200, headers: list[dict] = (), encode: bool = False) -> dict:
    content = {"mimeType": "application/json"}
    if body is not None:
        text = json.dumps(body)
        content["text"] = base64.b64encode(text.encode()).decode() if encode else text
        if encode:
            content["encoding"] = "base64"
    return {"request": {"method": "GET", "url": url, "headers": list(headers), "cookies": []},
            "response": {"status": status, "content": content}}


SEARCH_URL = f"https://discord.com/api/v9/channels/{CHAT}/messages/search?has=image&sort_by=timestamp&offset=25"


@pytest.fixture
def files() -> Files:
    return Files()


@pytest.fixture
def chat(files) -> Chat:
    return Chat(files)


def test_every_listed_image_reaches_the_library(tmp_path, library, files, chat):
    first = chat.message([("shot.png", picture((200, 40, 40)))], text="a png")
    second = chat.message([("photo.jpg", picture((40, 160, 60), fmt="JPEG"))], author=1, reply_to=int(first["id"]))
    both = chat.message([("one.png", picture((9, 9, 200))), ("two.webp", picture((9, 200, 9), fmt="WEBP"))])
    folder = tmp_path / "listing"

    result = write_listing([page([first, second]), page([both])], folder, fetch=files)

    assert (result.chats, result.pages, result.messages, result.new_messages) == (1, 2, 3, 3)
    assert (result.files, result.downloaded, result.already_here, result.gone, result.failed) == (4, 4, 0, 0, 0)
    imported = import_folder(library, folder)
    assert (imported.chats, imported.messages, imported.images) == (1, 3, 4)
    assert imported.not_downloaded == imported.unreadable == imported.not_exports == 0
    listed = {int(a["id"]) for m in (first, second, both) for a in m["attachments"]}
    assert {r["id"] for r in rows(library, "SELECT id FROM images")} == listed  # Discord's own ids

    by_id = {r["id"]: r for r in rows(library, "SELECT * FROM messages")}
    assert by_id[int(first["id"])]["content"] == "a png"
    assert by_id[int(first["id"])]["author_name"] == "Demo User"
    assert by_id[int(first["id"])]["timestamp_utc"] == "2026-09-01T00:01:07.250Z"
    assert by_id[int(second["id"])]["author_name"] == "demo_friend"     # no display name: the user name
    assert by_id[int(second["id"])]["author_id"] == int(PEOPLE[1]["id"])
    assert by_id[int(second["id"])]["reply_to_id"] == int(first["id"])
    chat_row = rows(library, "SELECT * FROM chats")[0]
    assert (chat_row["id"], chat_row["name"], chat_row["kind"]) == (CHAT, "demo_friend", "DirectTextChat")


def test_the_file_written_is_an_export_named_without_the_person(tmp_path, files, chat):
    folder = tmp_path / "listing"
    write_listing([page([chat.message([("shot.png", picture((1, 2, 3)))])], total=7209)], folder, fetch=files)

    (json_path,) = folder.glob("*.json")
    assert json_path.name == f"Discord image listing [{CHAT}].json"
    export = read_export(json_path)
    assert export["messageCount"] == 1 and export["imageListing"] == {"has": "image", "totalResults": 7209}
    attachment = export["messages"][0]["attachments"][0]
    assert attachment["url"] == f"{json_path.name}_Files\\{attachment['id']}-shot.png"   # as the exporter writes it
    assert (folder / attachment["url"].replace("\\", "/")).read_bytes() == picture((1, 2, 3))
    assert not list(folder.rglob("*.part"))


def test_a_second_run_downloads_nothing(tmp_path, library, files, chat):
    pages = [page([chat.message([("shot.png", picture((200, 40, 40)))]),
                   chat.message([("photo.jpg", picture((40, 160, 60), fmt="JPEG"))])])]
    folder = tmp_path / "listing"
    write_listing(pages, folder, fetch=files)
    asked = len(files.requests)

    again = write_listing(pages, folder, fetch=files)

    assert len(files.requests) == asked == 2
    assert (again.messages, again.new_messages, again.files, again.downloaded, again.already_here) == (2, 0, 2, 0, 2)
    assert import_folder(library, folder).images == 2


def test_a_later_recording_adds_to_the_same_chat(tmp_path, library, files, chat):
    old = chat.message([("old.png", picture((10, 20, 30)))])
    folder = tmp_path / "listing"
    write_listing([page([old])], folder, fetch=files)

    new = chat.message([("new.png", picture((30, 20, 10)))])
    result = write_listing([page([new])], folder, fetch=files)   # the old message is not in this recording

    assert (result.messages, result.new_messages, result.downloaded, result.already_here) == (2, 1, 1, 1)
    export = read_export(next(folder.glob("*.json")))
    assert [m["id"] for m in export["messages"]] == [old["id"], new["id"]]   # oldest first
    assert export["channel"]["name"] == "demo_friend"
    assert import_folder(library, folder).images == 2


def test_an_expired_link_stays_a_link_until_a_fresh_one_arrives(tmp_path, library, files, chat):
    message = chat.message([("late.png", picture((5, 5, 5))), ("fine.png", picture((6, 6, 6)))])
    expired = message["attachments"][0]["url"]
    files.gone.add(expired)
    folder = tmp_path / "listing"

    result = write_listing([page([message])], folder, fetch=files)

    assert (result.files, result.downloaded, result.gone) == (2, 1, 1)
    export = read_export(next(folder.glob("*.json")))
    assert export["messages"][0]["attachments"][0]["url"] == expired
    first = import_folder(library, folder)
    assert (first.images, first.not_downloaded) == (1, 1)

    # The same message recorded again carries a newly signed link.
    fresh = json.loads(json.dumps(message))
    fresh["attachments"][0]["url"] = expired.replace("hm=a1", "hm=b2")
    files.content[fresh["attachments"][0]["url"]] = files.content[expired]
    again = write_listing([page([fresh])], folder, fetch=files)

    assert (again.downloaded, again.already_here, again.gone, again.new_messages) == (1, 1, 0, 0)
    assert import_folder(library, folder).images == 2


def test_a_failed_download_is_retried_by_the_next_run(tmp_path, files, chat):
    message = chat.message([("flaky.png", picture((7, 7, 7)))])
    files.failing.add(message["attachments"][0]["url"])
    folder = tmp_path / "listing"
    assert write_listing([page([message])], folder, fetch=files).failed == 1

    files.failing.clear()
    again = write_listing([page([message])], folder, fetch=files)

    assert (again.downloaded, again.failed) == (1, 0)


def test_only_image_attachments_are_fetched(tmp_path, library, files, chat):
    link_only = chat.message(text="https://example.com/cat.png",
                             embeds=[{"type": "image", "url": "https://example.com/cat.png",
                                      "thumbnail": {"url": "https://example.com/cat.png"}}])
    gif_link = chat.message(embeds=[{"type": "gifv", "url": "https://tenor.com/x"}])
    mixed = chat.message([("shot.png", picture((1, 1, 200))), ("clip.mp4", b"\x00\x00\x00\x18ftypmp42")])
    folder = tmp_path / "listing"

    result = write_listing([page([link_only, gif_link, mixed]), page([link_only])], folder, fetch=files)

    assert (result.messages, result.link_only, result.files, result.downloaded) == (1, 2, 1, 1)
    assert [urlpath.rsplit("/", 1)[-1].split("?")[0] for urlpath in files.requests] == ["shot.png"]
    assert import_folder(library, folder).images == 1


def test_a_forwarded_image_is_imported(tmp_path, library, files, chat):
    forward = chat.message([("forwarded.png", picture((150, 150, 150)))], text="the original's text", forwarded=True)
    folder = tmp_path / "listing"

    result = write_listing([page([forward])], folder, fetch=files)

    assert (result.messages, result.downloaded) == (1, 1)
    assert import_folder(library, folder).images == 1
    assert rows(library, "SELECT content FROM messages")[0]["content"] == "the original's text"


def test_without_download_everything_stays_a_link(tmp_path, library, files, chat):
    folder = tmp_path / "listing"
    result = write_listing([page([chat.message([("shot.png", picture((1, 2, 3)))])])], folder,
                           download=False, fetch=files)

    assert files.requests == [] and (result.files, result.downloaded, result.not_fetched) == (1, 0, 1)
    assert import_folder(library, folder).not_downloaded == 1


def test_names_windows_refuses_are_cleaned(tmp_path, library, files, chat):
    message = chat.message([('odd:name?<1>.png', picture((3, 3, 3)))])
    folder = tmp_path / "listing"
    write_listing([page([message])], folder, fetch=files)

    (saved,) = (folder / f"Discord image listing [{CHAT}].json_Files").iterdir()
    assert saved.name == f"{message['attachments'][0]['id']}-odd_name__1_.png"
    assert import_folder(library, folder).images == 1
    assert rows(library, "SELECT file_name FROM images")[0]["file_name"] == 'odd:name?<1>.png'  # as posted


def test_reading_a_recording(tmp_path, files, chat):
    one, two = chat.message([("a.png", picture((1, 1, 1)))]), chat.message([("b.png", picture((2, 2, 2)))])
    recording_path = tmp_path / "recording.har"
    recording_path.write_text(har([
        har_entry("https://media.discordapp.net/attachments/1/2/a.png?format=webp", None),   # a preview
        har_entry(SEARCH_URL, page([one])[1]),
        har_entry(SEARCH_URL.replace("offset=25", "offset=50"), page([two])[1], encode=True),
        har_entry(SEARCH_URL, {"message": "Index not yet available", "code": 110000}, status=202),
        har_entry(SEARCH_URL, None),                                                          # body not kept
        har_entry("https://discord.com/api/v9/guilds/300000000000000001/messages/search?has=image", page([one])[1]),
        har_entry(f"https://discord.com/api/v9/channels/{CHAT}/messages?limit=50", [one]),   # ordinary scrolling
        har_entry(f"https://example.com/api/v9/channels/{CHAT}/messages/search", page([one])[1]),
    ]), encoding="utf-8")

    recording = read_har(recording_path)

    assert [channel for channel, _ in recording.pages] == [CHAT, CHAT]
    assert [body["messages"][0][0]["id"] for _, body in recording.pages] == [one["id"], two["id"]]
    assert (recording.unreadable, recording.server_pages, recording.with_login) == (2, 1, 0)


def test_a_recording_that_holds_a_login_is_noticed(tmp_path, chat):
    recording_path = tmp_path / "recording.har"
    body = page([chat.message([("a.png", picture((1, 1, 1)))])])[1]
    recording_path.write_text(har([
        har_entry(SEARCH_URL, body, headers=[{"name": "Authorization", "value": "not-a-real-token"}]),
        har_entry("https://discord.com/assets/x.svg", None, headers=[{"name": "cookie", "value": "a=b"}]),
        har_entry("https://discord.com/assets/y.svg", None, headers=[{"name": "accept", "value": "*/*"}]),
    ]), encoding="utf-8")

    assert read_har(recording_path).with_login == 2


def test_the_command_writes_a_folder_and_warns_about_a_login(tmp_path, capsys, monkeypatch, files, chat):
    message = chat.message([("shot.png", picture((1, 2, 3)))], text="private words")
    recording_path, folder = tmp_path / "recording.har", tmp_path / "out"
    recording_path.write_text(har([har_entry(SEARCH_URL, page([message])[1],
                                             headers=[{"name": "authorization", "value": "not-a-real-token"}])]),
                              encoding="utf-8")
    monkeypatch.setattr(listing, "fetch_file", files)

    assert main(["listing", str(recording_path), str(folder)]) == 0

    out = capsys.readouterr()
    assert f"Chat {CHAT}: 1 page(s), 1 messages with an image (1 new), 1 image files: 1 downloaded" in out.out
    assert "contains your Discord login" in out.err
    # Output names the chat by id only, and never shows a message, a person or the login.
    for private in ("private words", "demo_friend", "Demo User", "not-a-real-token"):
        assert private not in out.out + out.err
    assert read_export(next(folder.glob("*.json")))["messageCount"] == 1


def test_the_command_says_when_a_recording_has_no_result_pages(tmp_path, capsys):
    recording_path = tmp_path / "recording.har"
    recording_path.write_text(har([har_entry("https://discord.com/assets/x.svg", None)]), encoding="utf-8")
    assert main(["listing", str(recording_path), str(tmp_path / "out")]) == 1
    assert "No image-search result pages" in capsys.readouterr().err

    recording_path.write_text("not json", encoding="utf-8")
    assert main(["listing", str(recording_path), str(tmp_path / "out")]) == 2
    assert not (tmp_path / "out").exists()


# --- fetch_file: the one function that talks to Discord's file servers ---

class Response(io.BytesIO):
    def __init__(self, content: bytes, url: str):
        super().__init__(content)
        self.url = url

    def geturl(self) -> str:
        return self.url


def answers(*outcomes):
    """A stand-in for urlopen that gives one outcome per call and remembers the requests."""
    calls, queue = [], list(outcomes)

    def urlopen(request, timeout=None):
        calls.append(request)
        outcome = queue.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return Response(outcome, request.full_url)

    return urlopen, calls


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://cdn.discordapp.com/x", code, "", None, None)


FILE_URL = f"https://cdn.discordapp.com/attachments/{CHAT}/5/shot.png?ex=6a&is=69&hm=a1"


def test_fetch_saves_the_file_and_sends_no_login(tmp_path):
    urlopen, calls = answers(b"picture bytes")
    target = tmp_path / "shot.png"

    fetch_file(FILE_URL, target, urlopen=urlopen, sleep=lambda s: None)

    assert target.read_bytes() == b"picture bytes" and list(tmp_path.iterdir()) == [target]
    (request,) = calls
    assert request.full_url == FILE_URL and request.get_method() == "GET"
    assert {name.lower() for name in request.headers} == {"user-agent"}


@pytest.mark.parametrize("url", [
    "https://example.com/attachments/1/2/shot.png",
    "http://cdn.discordapp.com/attachments/1/2/shot.png",          # not https
    "https://cdn.discordapp.com.example.com/attachments/1/2/shot.png",
    "https://discord.com/api/v9/users/@me",                         # Discord, but not its file servers
    "file:///C:/Windows/win.ini",
])
def test_fetch_goes_nowhere_but_discords_file_servers(tmp_path, url):
    urlopen, calls = answers(b"never")
    with pytest.raises(Failed):
        fetch_file(url, tmp_path / "x.png", urlopen=urlopen, sleep=lambda s: None)
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_fetch_refuses_a_redirect_to_another_host(tmp_path):
    def urlopen(request, timeout=None):
        return Response(b"elsewhere", "https://example.com/shot.png")

    with pytest.raises(Failed):
        fetch_file(FILE_URL, tmp_path / "x.png", urlopen=urlopen, sleep=lambda s: None)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("code", [403, 404, 410])
def test_fetch_does_not_retry_a_dead_link(tmp_path, code):
    urlopen, calls = answers(http_error(code), b"never")
    with pytest.raises(Gone):
        fetch_file(FILE_URL, tmp_path / "x.png", urlopen=urlopen, sleep=lambda s: None)
    assert len(calls) == 1


def test_fetch_retries_a_busy_server_briefly(tmp_path):
    waits = []
    urlopen, calls = answers(http_error(503), TimeoutError(), b"third time")
    fetch_file(FILE_URL, tmp_path / "x.png", urlopen=urlopen, sleep=waits.append)
    assert (tmp_path / "x.png").read_bytes() == b"third time" and len(calls) == 3 and waits == [1.0, 3.0]

    urlopen, calls = answers(http_error(429), http_error(502), http_error(500), b"never")
    with pytest.raises(Failed):
        fetch_file(FILE_URL, tmp_path / "y.png", urlopen=urlopen, sleep=lambda s: None)
    assert len(calls) == 3 and sorted(p.name for p in tmp_path.iterdir()) == ["x.png"]


def test_fetch_treats_an_empty_answer_as_a_failure(tmp_path):
    urlopen, calls = answers(b"")
    with pytest.raises(Failed):
        fetch_file(FILE_URL, tmp_path / "x.png", urlopen=urlopen, sleep=lambda s: None)
    assert list(tmp_path.iterdir()) == []
