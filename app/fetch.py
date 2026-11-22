"""A fetch: one chat's images, from Discord's own listing in the Discord window to files on disk.

The user opens a chat in the Discord window. From outside the page, this module searches that
chat for `has:file`, turns the result pages with real clicks at an uneven pace, and reads each
page as Discord's client receives it. `app/listing.py` writes the pages into the fetch folder
and downloads the image files they name.

It reads no more than it needs. The network part of the remote-control interface is on from
the moment the search is sent until the listing ends, and of what Edge then sends, only
notices of answers received are opened (`app/discord_window.py`).

A fetch pauses and asks when its window is not on show or has been used. It stops, keeping
what it has, at the first sign of trouble: a rate limit, a refusal, a sign-out or a captcha.
"""
from __future__ import annotations

import json
import math
import random
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from . import discord_window as window
from .discord_window import CLIENT_HOSTS, Outside
from .listing import CHAT_SEARCH, ChatListing, ListingResult

FILTER = "file"            # the listing a fetch pages: every message with a file attached
PAGE_SIZE = 25
ANSWER_SECONDS = 30.0      # how long a page turn may go unanswered
INDEXING_SECONDS = 300.0   # how long Discord may take to index a chat it has not searched before
SLOW_CLICK_SECONDS = 2.5   # a click that takes this long was sent to a window nobody can see
ON_SHOW = 0.05             # the share of the window that must be visible
UNMET = 2 * PAGE_SIZE      # Discord's count may drift by a few; this many short means its paging ended early
TROUBLE_FILE = "fetch-trouble.json"
AN_HOUR = 3600.0
INVISIBLE = dict.fromkeys(map(ord, "﻿​‌‍"))


class Stopped(Exception):
    """The fetch cannot go on. `trouble` names the sign when the reason is Discord objecting,
    and `wait` is the number of seconds Discord asked for, if it named one."""

    def __init__(self, message: str, *, trouble: str | None = None, wait: float | None = None,
                 keep_window: bool = False):
        super().__init__(message)
        self.trouble, self.wait, self.keep_window = trouble, wait, keep_window


@dataclass
class FetchResult:
    chat: int
    listed: int = 0                       # results Discord counted
    pages: int = 0                        # pages read in this run
    complete: bool = False                # the stored listing now reaches from the newest end to the last page
    files: ListingResult | None = None
    stopped: Stopped | None = None        # why it ended early; None when it ran to its end
    declined: bool = False                # the user said no at the question


def note_trouble(data_dir: Path, sign: str, wait: float | None, now: Callable[[], float] = time.time) -> float:
    """Remember that Discord objected, and until when to stay away: the wait it named, or an hour."""
    until = now() + (wait if wait else AN_HOUR)
    record = {"sign": sign, "at": datetime.fromtimestamp(now(), timezone.utc).isoformat(timespec="seconds"),
              "until": until}
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    (Path(data_dir) / TROUBLE_FILE).write_text(json.dumps(record), encoding="utf-8")
    return until


def staying_away(data_dir: Path, now: Callable[[], float] = time.time) -> tuple[float, str] | None:
    """Seconds left to stay away after trouble, and its sign. None when a fetch may start."""
    try:
        record = json.loads((Path(data_dir) / TROUBLE_FILE).read_text(encoding="utf-8"))
        left = float(record["until"]) - now()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (left, str(record.get("sign"))) if left > 0 else None


def fetch_chat(port: int, folder: Path, say: Callable[[str], None], ask: Callable[[str], str], *,
               hosts: tuple[str, ...] = CLIENT_HOSTS, pace: tuple[float, float] = (1.0, 3.0),
               download: Callable[[str, Path], None] | None = None,
               on_show: Callable[[int, dict], dict | None] | None = window.window_on_show,
               answer_seconds: float = ANSWER_SECONDS, confirm: bool = True) -> FetchResult:
    """Fetch the chat that is open in the Discord window on `port` into `folder`.

    `say` prints a line and `ask` puts a question and returns the reply. Lines name the chat
    by its id, never by its name. Raises Stopped when no fetch could begin.
    """
    found = window.chat_tab(port, hosts)
    if found is None:
        raise Stopped("No direct or group chat is open in the Discord window.")
    tab, described = found
    if "server" in described:
        raise Stopped("A server channel is open. This version fetches direct and group chats only.")
    page = Outside(tab["webSocketDebuggerUrl"], act=True, answers=True)
    run = _Fetch(page, port, tab, int(described["chat"]), Path(folder), say, ask, hosts, pace, download, on_show,
                 answer_seconds, confirm)
    try:
        return run.go()
    finally:
        try:
            page.call("Network.disable")
        except Exception:  # the window was closed, or the network part was never switched on
            pass
        page.close()


class _Fetch:
    def __init__(self, page, port, tab, chat, folder, say, ask, hosts, pace, download, on_show, answer_seconds, confirm):
        self.page, self.port, self.tab, self.chat, self.folder = page, port, tab, chat, folder
        self.say, self.ask, self.hosts, self.pace, self.download = say, ask, hosts, pace, download
        self.on_show, self.answer_seconds, self.confirm = on_show, answer_seconds, confirm
        self.listing: ChatListing | None = None
        self.result = FetchResult(chat=chat)
        self.saved_at = time.monotonic()

    # --- the whole run ---

    def go(self) -> FetchResult:
        try:
            self.until_on_show()
            body = self.search()
            self.result.listed = int(body.get("total_results") or 0)
            self.listing = ChatListing(self.chat, self.folder, has=FILTER, fetch=self.download, fresh_links=True)
            if not self.agreed():
                self.result.declined = True
                if self.listing.pool is not None:
                    self.listing.pool.shutdown(wait=False)
                return self.result
            self.read_pages(body)
        except Stopped as stop:
            self.result.stopped = stop
        except KeyboardInterrupt:
            self.result.stopped = Stopped("Stopped.")
        if self.listing is not None and not self.result.declined:
            self.result.complete = self.listing.complete
            waiting = self.listing.progress()["waiting"]
            if waiting:
                self.say(f"The listing is read. Waiting for {waiting:,} download(s); Ctrl+C keeps what is done.")
            try:
                self.result.files = self.listing.finish()
            except KeyboardInterrupt:
                self.result.stopped = self.result.stopped or Stopped("Stopped while downloading.")
        return self.result

    def agreed(self) -> bool:
        total, listing = self.result.listed, self.listing
        pages = max(1, math.ceil(total / PAGE_SIZE))
        self.say(f"Chat {self.chat}: Discord lists {total:,} results, about {pages:,} pages.")
        if listing.complete and listing.floor() is None:
            self.say("An earlier fetch of this chat is complete, so only the pages with something new are read.")
        elif listing.top:
            self.say("An earlier fetch of this chat was cut short. This one reads what is new, then continues "
                     "from the old end.")
        else:
            minutes = pages * (sum(self.pace) / 2 + 0.4) / 60
            self.say(f"About {max(1, round(minutes))} minute(s) of paging; downloads may take longer.")
        return not self.confirm or self.ask("Fetch this chat? [y/N] ").strip().lower() in ("y", "yes")

    # --- the search ---

    def search(self) -> dict:
        """Type the filter into the chat's search box and send it. Returns the first page."""
        page = self.page
        box = window.search_box(window.controls(page))
        if box is None:
            raise Stopped("No search box named as an English client names it was found. "
                          "This version needs Discord set to English.")
        window.click(page, box)
        time.sleep(random.uniform(0.4, 0.9))
        box = self.focused_search_box()
        if self.text_in(box):  # an earlier search is still in the box
            window.select_all_and_delete(page)
            time.sleep(random.uniform(0.3, 0.6))
            box = self.focused_search_box()
            if self.text_in(box):
                raise Stopped("The search box could not be emptied. Clear it in the Discord window and run this again.")
        window.type_text(page, f"has:{FILTER}")
        time.sleep(random.uniform(0.4, 0.8))
        box = self.focused_search_box()
        if self.text_in(box) != f"has:{FILTER}":
            raise Stopped("The search box did not take the filter as typed. Nothing was searched.")
        page.call("Network.enable")
        window.press(page, "enter")
        body, _ = self.answer(0)
        return body

    def focused_search_box(self) -> dict:
        """The search box, which must have the focus: the next keys go wherever the focus is."""
        nodes = window.controls(self.page)
        if not window.search_has_focus(nodes):
            raise Stopped("The search box does not have the focus, so nothing was typed.")
        return window.search_box(nodes)

    @staticmethod
    def text_in(box: dict) -> str:
        """What the search box holds, without spaces. Empty, it reads as its own name."""
        squeeze = lambda text: "".join((text or "").translate(INVISIBLE).split())
        value = squeeze(box.get("value"))
        return "" if value == squeeze(box["name"]) else value

    # --- reading answers ---

    def answer(self, offset: int | None) -> tuple[dict, dict]:
        """The next listing answer, which must be for `offset`. Returns the page and what was asked."""
        waited = 0.0
        while True:
            notice = self.page.wait_for_answer(self.is_listing, self.answer_seconds)
            if notice is None:
                self.what_went_wrong()
                raise Stopped(f"Discord gave no answer within {self.answer_seconds:g} seconds.")
            response = notice["response"]
            status = response["status"]
            asked = dict(pair.split("=", 1) for pair in urlsplit(response["url"]).query.split("&") if "=" in pair)
            if status == 202:  # the chat is being indexed, and the client asks again by itself
                waited += self.answer_seconds
                if waited > INDEXING_SECONDS:
                    raise Stopped("Discord is still indexing this chat. Try again later.")
                self.say("Discord is indexing this chat; waiting for it.")
                continue
            if status == 429:
                headers = {name.lower(): value for name, value in response["headers"].items()}
                named = headers.get("retry-after") or (self.content(notice) or {}).get("retry_after")
                raise Stopped("Discord answered with a rate limit.", trouble="a rate limit (429)",
                              wait=float(named) if named else None)
            if status in (401, 403):
                time.sleep(0.7)  # give the page a moment to show what the refusal means
                self.what_went_wrong()
                raise Stopped(f"Discord refused the request ({status}).", trouble=f"a refusal ({status})",
                              keep_window=True)
            if status != 200:
                raise Stopped(f"Discord answered {status}. Nothing is wrong with the account; try again later.")
            if asked.get("has") != FILTER or asked.get("sort_by", "timestamp") != "timestamp" \
                    or asked.get("sort_order", "desc") != "desc":
                raise Stopped("The results are not the newest-first listing this fetch asked for. "
                              "Set the results' Sort to the newest first and run this again.")
            if offset is not None and int(asked.get("offset") or 0) != offset:
                raise Stopped("The results moved to another page than the one the fetch asked for. "
                              "Run this again to continue.")
            body = self.content(notice)
            if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
                raise Stopped("A result page arrived that could not be read.")
            return body, asked

    def is_listing(self, notice: dict) -> bool:
        match = CHAT_SEARCH.search(urlsplit(notice["response"]["url"]).path)
        return bool(match) and int(match.group(1)) == self.chat

    def content(self, notice: dict):
        """An answer's content. Its notice comes with the headers, so ask until it is whole."""
        for _ in range(100):
            try:
                body = self.page.call("Network.getResponseBody", requestId=notice["requestId"])
                text = body["body"]
                if body.get("base64Encoded"):
                    import base64
                    text = base64.b64decode(text).decode("utf-8")
                return json.loads(text)
            except (RuntimeError, ValueError):
                time.sleep(0.05)
        return None

    def what_went_wrong(self) -> None:
        """Look for a sign-out or a captcha. Raises Stopped with the sign when there is one."""
        try:
            address = next((t.get("url") or "" for t in window.tabs(self.port) if t.get("id") == self.tab["id"]), "")
        except OSError:
            raise Stopped("The Discord window was closed.") from None
        if window.describe_address(address, self.hosts)["kind"] == "Discord's sign-in page":
            raise Stopped("The Discord window is back at the sign-in page.", trouble="a sign-out", keep_window=True)
        try:
            root = self.page.call("DOM.getDocument", depth=0)["root"]["nodeId"]
            frames = self.page.call("DOM.querySelectorAll", nodeId=root, selector='iframe[src*="hcaptcha.com"]')
        except RuntimeError:
            return
        if frames.get("nodeIds"):
            raise Stopped("Discord is showing a captcha in the Discord window.", trouble="a captcha", keep_window=True)

    # --- turning pages ---

    def read_pages(self, body: dict) -> None:
        """Take in the first page, then turn pages until the stored listing has no gap."""
        listing, offset, total = self.listing, 0, self.result.listed
        earlier_top, was_complete = listing.top, listing.complete
        newest = end = None       # this run's newest message, and the listing's oldest once the last page is read
        backwards = False
        while True:
            page = listing.add_page(body)
            self.result.pages += 1
            number = offset // PAGE_SIZE + 1
            buttons = self.buttons(number, total > PAGE_SIZE) if page.results else {}
            self.progress(number, total)
            last_page = not buttons or buttons["next"]["disabled"]
            short = total - (offset + page.results) >= UNMET
            if not page.results:
                listing.complete = offset == 0 or listing.complete
                return
            if not backwards:
                newest = newest or page.newest
                met = earlier_top is not None and page.oldest <= earlier_top[0]
                floor = listing.floor()
                settled = met and (floor is None or page.oldest <= floor)
                if earlier_top is None or met:
                    listing.top = [newest, min(page.oldest, earlier_top[1]) if met else page.oldest]
                if last_page:
                    if short:
                        raise Stopped(f"Discord's own paging ends here, {total - offset - page.results:,} results "
                                      "short of its count. This chat is longer than this version can fetch.")
                    listing.top = listing.bottom = [newest, page.oldest]
                    listing.complete = True
                    self.say(f"Reached the last page ({number:,}).")
                    return
                if settled and was_complete:
                    listing.top = listing.bottom = [newest, earlier_top[1]]
                    listing.complete = True
                    self.say(f"Nothing new from page {number:,} on.")
                    return
                if settled:  # the gap is at the old end: go there, and read back up to what is stored
                    last = max((n["page"] for n in buttons["numbers"]), default=number)
                    if last <= number:
                        raise Stopped("The last page of the results could not be found to continue from.")
                    self.say(f"Up to date at the newest end. Continuing from the last page ({last:,}).")
                    offset, backwards = (last - 1) * PAGE_SIZE, True
                    body = self.turn(lambda b, last=last: next(n["node"] for n in b["numbers"] if n["page"] == last),
                                     number, offset)
                    continue
                offset += PAGE_SIZE
                body = self.turn(lambda b: b["next"]["node"], number, offset)
            else:
                if end is None:
                    if short:
                        raise Stopped("Discord's own paging ends before its count is met. "
                                      "This chat is longer than this version can fetch.")
                    end = page.oldest
                if page.newest >= listing.top[1] or offset == 0:
                    listing.top = listing.bottom = [listing.top[0], end]
                    listing.complete = True
                    self.say("Met the pages already stored: the listing is complete.")
                    return
                listing.bottom = [max(page.newest, (listing.bottom or [0])[0]), end]
                offset -= PAGE_SIZE
                body = self.turn(lambda b: b["previous"]["node"], number, offset)

    def buttons(self, number: int, several: bool) -> dict:
        """The page buttons, once the page shows the results just received as page `number`.
        Results that fit on one page may come with no page buttons at all."""
        for attempt in range(60):
            found = window.page_buttons(self.page)
            if any(n["current"] and n["page"] == number for n in found.get("numbers", [])):
                return found
            if not found and not several and attempt >= 15:
                return {}
            time.sleep(0.1)
        raise Stopped("The Discord window did not show the page of results it had just received.")

    def turn(self, pick: Callable[[dict], int], showing: int, offset: int) -> dict:
        """Wait as a person might, make sure the window is as it was left, click, read the answer."""
        time.sleep(random.uniform(*self.pace))
        self.save_now_and_then()
        while True:
            self.until_on_show()
            found = window.page_buttons(self.page)
            if any(n["current"] and n["page"] == showing for n in found.get("numbers", [])):
                break
            self.pause("the results are no longer showing the page the fetch left them on. "
                       f"Bring page {showing:,} of the results back in the Discord window.")
        took = window.click(self.page, node_id=pick(found))
        body, _ = self.answer(offset)
        if took > SLOW_CLICK_SECONDS:
            self.pause(f"that page turn took {took:.0f} seconds, which happens when nobody can see the Discord window.")
        return body

    # --- the window, and the user ---

    def until_on_show(self) -> None:
        """Hold until the Discord window can be seen and still shows this chat."""
        while True:
            try:
                tab = next((t for t in window.tabs(self.port) if t.get("id") == self.tab["id"]), None)
            except OSError:
                tab = None
            if tab is None:
                raise Stopped("The Discord window was closed.")
            described = window.describe_address(tab.get("url") or "", self.hosts)
            if described["kind"] == "Discord's sign-in page":
                raise Stopped("The Discord window is back at the sign-in page.", trouble="a sign-out", keep_window=True)
            state = self.on_show(self.port, tab) if self.on_show else None  # the tab as it is now: its title changes
            if described.get("chat") != str(self.chat):
                why = "the Discord window shows another page than the chat being fetched."
            elif state is None:
                return
            elif state["minimised"]:
                why = "the Discord window is minimised."
            elif state["tab_showing"] is False:
                why = "another tab is in front in the Discord window."
            elif state["share"] < ON_SHOW:
                why = "the Discord window is covered by other windows."
            else:
                return
            self.pause(why)

    def pause(self, why: str) -> None:
        if self.listing is not None:
            self.listing.save()
        reply = self.ask(f"Paused: {why} Put it right and press Enter to continue, or type q to stop: ")
        if reply.strip().lower() == "q":
            raise Stopped("Stopped at your word.")

    def save_now_and_then(self) -> None:
        if time.monotonic() - self.saved_at > 15:
            self.listing.save()
            self.saved_at = time.monotonic()

    def progress(self, number: int, total: int) -> None:
        counts = self.listing.progress()
        pages = max(1, math.ceil(total / PAGE_SIZE))
        self.say(f"page {number:,} of {pages:,}   {counts['images']:,} images listed   "
                 f"{counts['downloaded']:,} downloaded   {counts['failed']:,} failed")
