"""A whole fetch, run against the stand-in page in a headless Microsoft Edge.

Nothing here touches Discord: the page is `tools/discord_standin.py`, served on this PC, and
the download is a stand-in that hands out a generated picture. The tests are skipped on a PC
without Edge.
"""
from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from app import discord_window, fetch, indexer, listing
from app.__main__ import main
from app.discord_window import close_window, find_edge
from app.fetch import Stopped, fetch_chat, note_trouble, staying_away
from app.importer import import_folder, read_export
from app.library import Library
from tests.fakes import FakeEmbedder, FakeOcr
from tools import discord_standin
from tools.fake_export import picture

PICTURE = picture((40, 90, 160), (64, 48))
CHAT = discord_standin.CHAT


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def get(address: str, method: str = "GET") -> bytes:
    with urllib.request.urlopen(urllib.request.Request(address, method=method), timeout=5) as response:
        return response.read()


class Browser:
    """A headless Edge with a throwaway profile. `fetch` closes the window it used, so a test
    that ran the command leaves none: `ensure` starts it again."""

    def __init__(self, edge: Path, profile: Path):
        self.edge, self.profile, self.port, self.process = edge, profile, free_port(), None

    def ensure(self) -> bool:
        if discord_window.browser_info(self.port) is not None:
            return True
        self.process = subprocess.Popen(
            [str(self.edge), "--headless=new", f"--remote-debugging-port={self.port}", f"--user-data-dir={self.profile}",
             "--no-first-run", "--no-default-browser-check", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if discord_window.browser_info(self.port) is not None:
                return True
            time.sleep(0.2)
        return False

    def stop(self) -> None:
        close_window(self.port)
        if self.process is not None:
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    """A headless Edge, and the stand-in page's server."""
    edge = find_edge()
    if edge is None:
        pytest.skip("Microsoft Edge is not on this PC")
    server = discord_standin.serve(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    edge_window = Browser(edge, tmp_path_factory.mktemp("edge-profile"))
    if not edge_window.ensure():
        pytest.skip("Edge did not open its remote-control port")
    yield edge_window, server.server_port
    edge_window.stop()
    server.shutdown()


class Chat:
    """The stand-in chat, freshly opened in its own tab, and the things a test steers."""

    def __init__(self, edge_window: Browser, site_port: int):
        self.edge_window, self.port, self.site = edge_window, edge_window.port, f"http://127.0.0.1:{site_port}"
        self.hosts = (f"127.0.0.1:{site_port}",)
        self.said: list[str] = []
        self.asked: list[str] = []
        self.replies: list[str] = []
        self.downloads: list[str] = []
        self.lock = threading.Lock()

    def steer(self, what: str) -> None:
        get(f"{self.site}/standin/{what}")

    def open(self) -> None:
        assert self.edge_window.ensure()
        for tab in discord_window.tabs(self.port):
            get(f"http://127.0.0.1:{self.port}/json/close/{tab['id']}")
        get(f"http://127.0.0.1:{self.port}/json/new?{self.site}/channels/@me/{CHAT}", "PUT")
        time.sleep(1.2)

    def download(self, url: str, target: Path) -> None:
        with self.lock:
            self.downloads.append(url)
        target.write_bytes(PICTURE)

    def ask(self, question: str) -> str:
        self.asked.append(question)
        return self.replies.pop(0) if self.replies else "y"

    def fetch(self, folder: Path, **options):
        self.open()
        options = {"hosts": self.hosts, "pace": (0.01, 0.03), "download": self.download, "on_show": None,
                   "answer_seconds": 4.0, **options}
        return fetch_chat(self.port, folder, self.said.append, self.ask, **options)


@pytest.fixture
def chat(browser) -> Chat:
    edge_window, site_port = browser
    chat = Chat(edge_window, site_port)
    chat.steer("reset?total=60")
    return chat


def stored(folder: Path) -> dict:
    return read_export(folder / f"Discord image listing [{CHAT}].json")


def test_a_fetch_brings_every_image_and_the_library_takes_them(tmp_path, chat, library):
    result = chat.fetch(tmp_path)
    # 60 messages: 6 carry only a video, 8 carry two pictures.
    assert result.stopped is None and result.complete and (result.listed, result.pages) == (60, 3)
    assert (result.files.messages, result.files.files, result.files.downloaded) == (54, 62, 62)
    assert (result.files.link_only, result.files.failed, result.files.gone) == (6, 0, 0)
    export = stored(tmp_path)
    listing = export["imageListing"]
    assert listing["has"] == "file" and listing["complete"] is True and listing["top"] == listing["bottom"]
    # The stretch read runs from the newest result, a video that is not kept, to the oldest message.
    assert listing["top"][0] > int(export["messages"][-1]["id"]) and listing["top"][1] == int(export["messages"][0]["id"])
    assert "Fetch this chat? [y/N] " in chat.asked and any("Discord lists 60 results, about 3 pages" in line for line in chat.said)
    imported = import_folder(library, tmp_path)
    assert (imported.chats, imported.images, imported.not_downloaded, imported.unreadable) == (1, 62, 0, 0)


def test_a_later_fetch_reads_only_the_pages_with_something_new(tmp_path, chat):
    chat.fetch(tmp_path)
    first = len(chat.downloads)
    again = chat.fetch(tmp_path)
    assert again.complete and again.pages == 1 and len(chat.downloads) == first
    chat.steer("add?n=30")  # 30 newer messages: page one is all new, page two reaches the stored ones
    later = chat.fetch(tmp_path)
    assert later.complete and (later.listed, later.pages) == (90, 2)
    assert later.files.new_messages == 27 and len(chat.downloads) > first
    assert stored(tmp_path)["imageListing"]["complete"] is True


def test_a_fetch_cut_short_continues_from_the_old_end(tmp_path, chat):
    chat.steer("reset?total=130")      # six pages
    chat.steer("next?status=500&skip=2")  # the third page does not arrive
    cut = chat.fetch(tmp_path)
    assert cut.stopped is not None and cut.stopped.trouble is None and not cut.complete and cut.pages == 2
    listing = stored(tmp_path)["imageListing"]
    assert "complete" not in listing and "bottom" not in listing and len(listing["top"]) == 2
    again = chat.fetch(tmp_path)
    # Page 1 meets what is stored; then the last page, and back up until page 2 is met again.
    assert again.stopped is None and again.complete and again.pages == 6
    assert any("Continuing from the last page (6)" in line for line in chat.said)
    export = stored(tmp_path)
    assert export["imageListing"]["complete"] is True and len(export["messages"]) == 117  # 130 less the 13 videos
    assert all("://" not in a["url"] for m in export["messages"] for a in m["attachments"])


def test_a_rate_limit_is_trouble_and_names_its_wait(tmp_path, chat):
    chat.steer("next?status=429&retry_after=7&skip=1")
    result = chat.fetch(tmp_path)
    assert result.stopped.trouble == "a rate limit (429)" and result.stopped.wait == 7.0
    assert result.pages == 1 and not result.complete and result.files.downloaded > 0  # what it had is kept


@pytest.mark.parametrize("status, signs", [("401", {"a sign-out", "a refusal (401)"}), ("403", {"a captcha", "a refusal (403)"})])
def test_a_sign_out_and_a_captcha_are_trouble(tmp_path, chat, status, signs):
    chat.steer(f"next?status={status}&skip=1")
    result = chat.fetch(tmp_path)
    assert result.stopped.trouble in signs and result.stopped.keep_window


def test_no_answer_stops_the_fetch_without_counting_as_trouble(tmp_path, chat):
    chat.steer("next?status=hang&skip=1")
    result = chat.fetch(tmp_path, answer_seconds=1.5)
    assert result.stopped is not None and result.stopped.trouble is None and "no answer" in str(result.stopped)


def test_a_chat_still_being_indexed_is_waited_for(tmp_path, chat):
    chat.steer("next?status=202&retry_after=1")
    result = chat.fetch(tmp_path)
    assert result.stopped is None and result.complete and any("indexing" in line for line in chat.said)


def test_saying_no_fetches_nothing(tmp_path, chat):
    chat.replies = ["n"]
    result = chat.fetch(tmp_path)
    assert result.declined and chat.downloads == [] and not list(tmp_path.iterdir())


def test_a_window_that_is_not_on_show_pauses_the_fetch(tmp_path, chat):
    states = [{"minimised": True, "share": 0.0, "tab_showing": True},
              {"minimised": False, "share": 0.0, "tab_showing": True}]
    seen = {"minimised": False, "share": 1.0, "tab_showing": True}
    result = chat.fetch(tmp_path, on_show=lambda port, tab: states.pop(0) if states else seen)
    pauses = [question for question in chat.asked if question.startswith("Paused:")]
    assert "minimised" in pauses[0] and "covered" in pauses[1] and len(pauses) == 2
    assert result.stopped is None and result.complete


def test_q_at_a_pause_stops_and_keeps_what_it_has(tmp_path, chat):
    answers = iter([{"minimised": False, "share": 1.0, "tab_showing": True}])  # on show when the fetch begins
    hidden = {"minimised": True, "share": 0.0, "tab_showing": True}            # and minimised from then on
    chat.replies = ["y", "q"]
    result = chat.fetch(tmp_path, on_show=lambda port, tab: next(answers, hidden))
    assert "at your word" in str(result.stopped) and result.pages == 1 and not result.complete
    assert result.files.downloaded > 0 and stored(tmp_path)["messages"]


def test_a_fetch_never_opens_a_frame_that_carries_the_login(tmp_path, chat, monkeypatch):
    opened, real = [], json.loads

    def loads(text, *args, **kwargs):
        opened.append(text if isinstance(text, str) else text.decode("utf-8", "replace"))
        return real(text, *args, **kwargs)

    monkeypatch.setattr(discord_window.json, "loads", loads)
    result = chat.fetch(tmp_path)
    assert result.complete and len(opened) > 20
    assert not [text[:60] for text in opened if "PLANTED" in text]


def test_trouble_is_remembered_for_the_wait_discord_named_or_an_hour(tmp_path):
    clock = [1000.0]
    assert staying_away(tmp_path, now=lambda: clock[0]) is None
    assert note_trouble(tmp_path, "a rate limit (429)", 7.0, now=lambda: clock[0]) == 1007.0
    left, sign = staying_away(tmp_path, now=lambda: clock[0])
    assert (left, sign) == (7.0, "a rate limit (429)")
    clock[0] = 1008.0
    assert staying_away(tmp_path, now=lambda: clock[0]) is None
    note_trouble(tmp_path, "a captcha", None, now=lambda: clock[0])
    assert staying_away(tmp_path, now=lambda: clock[0])[0] == fetch.AN_HOUR


def test_nothing_starts_without_a_chat_open(browser, tmp_path):
    edge_window, site_port = browser
    assert edge_window.ensure()
    port = edge_window.port
    for tab in discord_window.tabs(port):
        get(f"http://127.0.0.1:{port}/json/close/{tab['id']}")
    get(f"http://127.0.0.1:{port}/json/new?about:blank", "PUT")
    with pytest.raises(Stopped):
        fetch_chat(port, tmp_path, print, lambda question: "y", hosts=(f"127.0.0.1:{site_port}",), on_show=None)


# --- the command ---

@pytest.fixture
def command(chat, tmp_path, monkeypatch):
    """`python -m app fetch` on the stand-in: typed answers, a stand-in download, the stand-in model."""
    typed: list[str] = []
    monkeypatch.setattr("builtins.input", lambda question="": typed.pop(0) if typed else "q")
    monkeypatch.setattr(listing, "fetch_file", chat.download)
    real_index = indexer.index_library
    monkeypatch.setattr(indexer, "index_library",
                        lambda library, report: real_index(library, embedder=FakeEmbedder(), ocr=FakeOcr(), report=report))
    monkeypatch.setattr(discord_window, "default_profile", lambda: tmp_path / "no-such-profile")
    data = tmp_path / "data"

    def run(*answers: str) -> int:
        typed[:] = answers
        chat.open()
        return main(["fetch", "--data-dir", str(data), "--port", str(chat.port), "--also-host", chat.hosts[0]])

    run.data = data
    return run


def test_one_command_goes_from_an_empty_library_to_indexed_images(command, chat, capsys):
    assert command("yes", "", "y") == 0
    library = Library(command.data)
    counts = library.counts()
    assert (counts["chats"], counts["images"], counts["embedded"], counts["ocr_done"]) == (1, 62, 62, 62)
    printed = capsys.readouterr().out
    assert "at your own risk" in printed and "Discord lists 60 results" in printed
    assert "62 images listed, 62 downloaded, 0 already here." in printed and "Restart the app" in printed
    assert (command.data / "chats" / f"Discord image listing [{CHAT}].json").is_file()   # the fetch folder
    assert discord_window.browser_info(chat.port) is None   # the command closed the window it used


def test_without_yes_to_the_warning_nothing_happens(command, capsys):
    assert command("no") == 1
    assert "Nothing was fetched" in capsys.readouterr().out and not (command.data / "chats").exists()


def test_after_trouble_the_command_stays_away(command, chat, capsys):
    chat.steer("next?status=429&retry_after=600&skip=1")
    assert command("yes", "", "y") == 1
    assert "That is trouble: a rate limit (429)" in capsys.readouterr().err
    assert command("yes", "", "y") == 3
    assert "stays away until" in capsys.readouterr().err


def test_sign_out_deletes_the_profile_folder(tmp_path, monkeypatch, capsys):
    profile = tmp_path / "profile"
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Cookies").write_text("x")
    monkeypatch.setattr(discord_window, "default_profile", lambda: profile)
    assert main(["sign-out", "--port", "1"]) == 0 and not profile.exists()
    assert "Settings > Devices" in capsys.readouterr().out
    assert main(["sign-out", "--port", "1"]) == 0 and "no sign-in to forget" in capsys.readouterr().out
