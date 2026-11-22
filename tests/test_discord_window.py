"""The probe that looks at Discord's page from outside: what it may send, and what it may print.

No test starts a browser. The page here is a hand-built snapshot with made-up names in it.
"""
from __future__ import annotations

import json

import pytest

from app import discord_window
from app.discord_window import (Outside, describe_address, search_box, search_has_focus, signed_in_as, type_text)
from tools.discord_window import id_shape, is_interface_text, main, read_answer, report, scrub

CHAT = "1100000000000000007"
PRIVATE = ["Avery Example", "see you at the raid tonight", "holiday-photo.png", "Message @Avery Example"]
LOGIN = "MTEwMDAwMDAwMDAwMDAwMDAwNw.GaBcDe.abcdefghijklmnopqrstuvwxyz0123456789AB"


def ax(node_id: int, role: str, name: str = "", dom: int | None = None, value: str | None = None, **properties) -> dict:
    return {"id": str(node_id), "parent": "1", "ignored": False, "role": role, "name": name, "value": value,
            "properties": properties, "dom": dom}


def element(tag: str, *children: dict, backend: int = 0, **attributes: str) -> dict:
    flat = [part for name, value in attributes.items() for part in (name.replace("_", "-"), value)]
    return {"nodeType": 1, "nodeName": tag.upper(), "backendNodeId": backend, "attributes": flat,
            "children": list(children)}


def text(value: str) -> dict:
    return {"nodeType": 3, "nodeName": "#text", "nodeValue": value}


def snapshot() -> dict:
    file_link = f"https://cdn.discordapp.com/attachments/{CHAT}/1200000000000000001/{PRIVATE[2]}?ex=6a&is=69&hm=a1"
    results = [element("li", element("span", text(PRIVATE[0])), element("div", text(PRIVATE[1])),
                       element("a", href=file_link.replace("0001/", f"000{n}/"), aria_label=PRIVATE[2]),
                       id=f"search-result-13000000000000000{n}") for n in range(3)]
    dom = {"nodeType": 9, "nodeName": "#document", "children": [element(
        "html", element("head", element("script", text(f'token = "{LOGIN}"'))),
        element("body",
                element("div", id="search", role="combobox", backend=11),
                element("ul", *results),
                element("nav", element("button", text("1"), aria_current="page", backend=21),
                        element("button", text("Next"), backend=22)),
                element("iframe", src="https://newassets.hcaptcha.com/captcha/v1/x")))]}
    nodes = [ax(1, "RootWebArea", "Discord | @" + PRIVATE[0]),
             ax(2, "combobox", "Search", dom=11, value="has: image", focused=True, editable="richtext"),
             ax(3, "textbox", PRIVATE[3], dom=12, value=PRIVATE[1], editable="richtext", multiline=True),
             ax(4, "button", "Page 1", dom=21), ax(5, "button", "Next", dom=22),
             ax(6, "button", PRIVATE[0], dom=23), ax(7, "link", PRIVATE[2], dom=24),
             ax(8, "heading", "7,209 Results", dom=25), ax(9, "StaticText", PRIVATE[1])]
    return {"taken": "2026-11-22T10:00:00+00:00", "browser": "Edg/158", "headless": False,
            "tabs": [{"kind": "a direct or group chat", "chat": CHAT}], "tab": 0,
            "window": {"windowState": "normal", "width": 1100, "height": 800}, "ax": nodes,
            "boxes": {"11": [800, 20, 240, 32], "22": [900, 700, 40, 24]}, "dom": dom, "masked": 0}


@pytest.mark.parametrize("address, kind", [
    (f"https://discord.com/channels/@me/{CHAT}", "a direct or group chat"),
    (f"https://discord.com/channels/@me/{CHAT}/1300000000000000001", "a direct or group chat"),
    ("https://discord.com/channels/900000000000000001/900000000000000002", "a server channel"),
    ("https://discord.com/channels/@me", "Discord, with no chat open"),
    ("https://discord.com/login?redirect_to=%2Fchannels%2F%40me", "Discord's sign-in page"),
    (f"https://discord.com.example.net/channels/@me/{CHAT}", "another site"),
    (f"https://notdiscord.com/channels/@me/{CHAT}", "another site"),
    ("edge://settings/", "a browser page"),
])
def test_an_address_is_described_by_its_kind_and_ids_only(address, kind):
    described = describe_address(address)
    assert described["kind"] == kind
    assert set(described) <= {"kind", "chat", "server"}
    assert all(value.isdigit() for key, value in described.items() if key != "kind")


@pytest.mark.parametrize("name", ["Next", "Back", "Search", "Page 12", "Page 2 of 289", "7,209 Results",
                                  "1 result", "Search Results", "Pagination", "Clear search", "Sort by newest"])
def test_interface_names_are_shown(name):
    assert is_interface_text(name)


@pytest.mark.parametrize("name", [*PRIVATE, "more", "go", "no", "1234", "Search Avery", "next café", "Page @home",
                                  "back to the results we saw last night in the other chat, page 3", ""])
def test_anything_else_is_not(name):
    assert not is_interface_text(name)


def test_id_shapes_keep_the_words_and_drop_the_numbers():
    assert id_shape("chat-messages-123-456") == "chat-messages-<n>-<n>"
    assert id_shape("search-result-99") == "search-result-<n>"
    assert id_shape("12345") is None                      # no word in it
    assert id_shape("Avery Example") is None              # a space: not made by the client's code
    assert id_shape("x" * 60) is None


def test_scrub_empties_scripts_and_masks_what_looks_like_a_login():
    shot = snapshot()
    shot["ax"].append(ax(10, "StaticText", f"someone pasted {LOGIN} into the chat"))
    masked = scrub(shot)
    saved = json.dumps(shot)
    assert masked == 1 and LOGIN not in saved and "<masked>" in saved
    assert PRIVATE[1] in saved  # ordinary text is kept: the snapshot is the private copy


def test_the_report_prints_no_name_text_or_file_name():
    shot = snapshot()
    scrub(shot)
    printed = "\n".join(report(shot))
    for private in PRIVATE:
        assert private not in printed
    assert LOGIN not in printed and "Avery" not in printed and "holiday" not in printed
    # What it is for: the controls a fetch needs, found by role and by the client's own words.
    assert 'combobox "Search": focused, editable, value is "has:image", at 800,20 size 240x32' in printed
    assert 'button "Next": at 900,700 size 40x24' in printed
    assert 'button "Page 1" aria-current=page 1' in printed
    assert 'Result count on the page: "7,209 Results"' in printed
    assert f"id {CHAT}" in printed
    assert "links to attachment files: 3 (3 different attachment ids)" in printed
    assert "search-result-<n> 3" in printed
    assert "newassets.hcaptcha.com 1" in printed
    assert "textbox <name: 22 characters>: multiline, editable, value of 27 characters, not laid out" in printed
    assert "Controls whose name was not printed: button 1, link 1" in printed


def test_plain_mode_is_the_only_way_names_are_printed():
    printed = "\n".join(report(snapshot(), plain=True))
    assert PRIVATE[0] in printed and PRIVATE[3] in printed


def test_a_snapshot_without_a_chat_says_what_to_do():
    shot = snapshot() | {"tab": None, "tabs": [{"kind": "Discord's sign-in page"}]}
    printed = "\n".join(report(shot))
    assert "No tab shows a chat" in printed and "1 x Discord's sign-in page" in printed


@pytest.mark.parametrize("method", ["Network.enable", "Network.getResponseBody", "Fetch.enable", "Runtime.evaluate",
                                    "Runtime.enable", "Storage.getCookies", "DOMStorage.getDOMStorageItems",
                                    "Page.addScriptToEvaluateOnNewDocument", "Input.dispatchKeyEvent",
                                    "IndexedDB.requestData", "Debugger.enable"])
def test_the_probe_cannot_ask_for_traffic_storage_scripts_or_input(method):
    outside = Outside.__new__(Outside)  # no connection: the refusal comes before anything is sent
    with pytest.raises(ValueError):
        outside.call(method)


def test_again_reprints_a_saved_snapshot(tmp_path, capsys):
    path = tmp_path / "look.json"
    path.write_text(json.dumps(snapshot()), encoding="utf-8")
    assert main(["again", str(path)]) == 0
    printed = capsys.readouterr().out
    assert 'button "Next"' in printed and PRIVATE[0] not in printed


def test_look_without_a_browser_says_how_to_start_one(capsys):
    assert main(["look", "--port", "1"]) == 1
    assert "open" in capsys.readouterr().err


# --- acting and reading answers: the fences ---

LISTING = "https://discord.com/api/v9/channels/1100000000000000007/messages/search?has=image&sort_by=timestamp&sort_order=desc&offset=25"
PARSE = json.loads  # the real one, kept for the test's own use


def frame(message: dict) -> str:
    """A frame as the browser writes it: compact, with the method or the id first."""
    return json.dumps(message, separators=(",", ":"))


REQUEST = frame({"method": "Network.requestWillBeSent", "params": {"requestId": "7", "request": {
    "url": LISTING, "headers": {"Authorization": LOGIN}, "postData": "password=hunter2-planted"}}})
REQUEST_EXTRA = frame({"method": "Network.requestWillBeSentExtraInfo", "params": {
    "requestId": "7", "headers": {"authorization": LOGIN, "cookie": "session=planted-cookie"}}})
SOCKET_FRAME = frame({"method": "Network.webSocketFrameSent", "params": {
    "response": {"payloadData": json.dumps({"op": 2, "d": {"token": LOGIN}})}}})
RECEIVED = frame({"method": "Network.responseReceived", "params": {"requestId": "7", "response": {
    "url": LISTING, "status": 200, "headers": {"content-type": "application/json", "Retry-After": "3"}}}})
OTHER_ANSWER = frame({"method": "Network.responseReceived", "params": {"requestId": "8", "response": {
    "url": "https://discord.com/api/v9/science", "status": 204, "headers": {}}}})


class Wire:
    """Stands in for the connection to the browser: hands out prepared frames and keeps what was sent."""

    def __init__(self, frames=()):
        self.frames, self.sent = list(frames), []

    def send(self, text: str) -> None:
        self.sent.append(PARSE(text))

    def recv(self) -> str:
        if not self.frames:
            raise TimeoutError
        item = self.frames.pop(0)
        return item(self) if callable(item) else item

    def settimeout(self, seconds) -> None:
        pass

    def close(self) -> None:
        pass


def reply(result: dict):
    """A frame that answers whatever command was sent last."""
    return lambda wire: frame({"id": wire.sent[-1]["id"], "result": result})


@pytest.fixture
def opened(monkeypatch):
    """Every string the probe hands to its JSON parser, which is the only way it opens a frame."""
    seen, real = [], json.loads

    def loads(text, *args, **kwargs):
        seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(discord_window.json, "loads", loads)
    return seen


def test_notices_that_carry_a_login_are_dropped_without_being_opened(opened):
    wire = Wire([REQUEST, REQUEST_EXTRA, SOCKET_FRAME, RECEIVED, reply({})])
    page = Outside("", act=True, answers=True, socket=wire)
    page.call("Network.enable")
    assert page.dropped == 3
    assert [notice["requestId"] for notice in page.received] == ["7"]
    assert len(opened) == 2  # the notice of the answer received, and the reply to the command
    for text in opened:
        assert LOGIN not in text and "planted" not in text
    assert LOGIN not in json.dumps(page.received)


def test_without_the_answers_fence_open_no_notice_is_opened_at_all(opened):
    wire = Wire([REQUEST, RECEIVED, reply({"nodes": []})])
    page = Outside("", socket=wire)
    page.call("Accessibility.getFullAXTree")
    assert page.dropped == 2 and page.received is None and len(opened) == 1


@pytest.mark.parametrize("act, answers, method", [
    (False, False, "Input.dispatchMouseEvent"),      # a look sends no click or key
    (True, False, "Network.enable"),                 # acting alone cannot switch the network part on
    (True, True, "Network.getCookies"),              # with it on, only three commands exist
    (True, True, "Network.getAllCookies"),
    (True, True, "Network.getRequestPostData"),
    (True, True, "Network.setExtraHTTPHeaders"),
    (True, True, "Fetch.enable"),
    (True, True, "Runtime.evaluate"),
    (True, True, "Storage.getCookies"),
    (True, True, "Page.navigate"),
])
def test_a_connection_sends_only_what_it_was_opened_for(act, answers, method):
    wire = Wire()
    with pytest.raises(ValueError):
        Outside("", act=act, answers=answers, socket=wire).call(method)
    assert wire.sent == []


def test_waiting_for_an_answer_takes_the_one_asked_for_and_gives_up_in_time():
    page = Outside("", answers=True, socket=Wire([OTHER_ANSWER, REQUEST, RECEIVED]))
    wanted = lambda notice: "/messages/search" in notice["response"]["url"]
    assert page.wait_for_answer(wanted, 0.5)["requestId"] == "7"
    assert Outside("", answers=True, socket=Wire([OTHER_ANSWER])).wait_for_answer(wanted, 0.05) is None


def test_read_answer_reports_a_listing_page_by_counts():
    page_body = {"total_results": 81, "analytics_id": "x", "messages": [
        [{"id": "1", "hit": True, "content": PRIVATE[1], "attachments": [{"filename": PRIVATE[2]}, {"filename": "clip.mp4"}]}],
        [{"id": "2", "hit": True, "content": "", "attachments": []}]]}
    wire = Wire([REQUEST, RECEIVED, reply({"body": json.dumps(page_body), "base64Encoded": False})])
    found = read_answer(Outside("", answers=True, socket=wire), 0.5)
    assert found["status"] == 200 and found["asked"] == {"has": "image", "offset": "25", "sort_by": "timestamp", "sort_order": "desc"}
    assert found["limit_headers"] == ["retry-after"]
    assert (found["results"], found["total_results"], found["attachments"], found["image_attachments"]) == (2, 81, 2, 1)
    assert found["results_without_an_image_attachment"] == 1
    assert all(private not in json.dumps(found) for private in PRIVATE)


def page_nodes(focus: str) -> list[dict]:
    """A chat page's controls, with the focus in the search box or in the message box."""
    return [{**ax(1, "RootWebArea", "Discord"), "parent": None},
            ax(2, "combobox", "Search Avery Example", dom=11, focused=focus == "search"),
            ax(3, "textbox", PRIVATE[3], dom=12, focused=focus == "message"),
            {**ax(4, "region", "User status and settings"), "parent": "1"},
            {**ax(5, "StaticText", "test_account, Online"), "parent": "4"},
            {**ax(6, "link", "main_account (direct message)"), "parent": "1"}]


def test_the_search_box_is_told_from_the_message_box_by_role_and_focus():
    assert search_box(page_nodes("search"))["dom"] == 11
    assert search_has_focus(page_nodes("search")) and not search_has_focus(page_nodes("message"))
    two = page_nodes("search") + [ax(9, "combobox", "Search servers", dom=19)]
    assert search_box(two) is None and not search_has_focus(two)  # not sure which: do nothing


def test_the_account_is_read_from_the_region_that_shows_who_is_signed_in():
    nodes = page_nodes("message")
    assert signed_in_as(nodes, "test_account")
    assert not signed_in_as(nodes, "main_account")  # named on the page, but as the other side of the chat


@pytest.mark.parametrize("text", ["Hello there", "has:image; drop", "x" * 41, "", "see you at the raid tonight!"])
def test_only_a_short_search_filter_can_be_typed(text):
    wire = Wire()
    with pytest.raises(ValueError):
        type_text(Outside("", act=True, socket=wire), text)
    assert wire.sent == []


def test_typing_sends_a_key_down_and_up_per_character_and_holds_shift_for_the_colon(monkeypatch):
    monkeypatch.setattr(discord_window.time, "sleep", lambda seconds: None)
    wire = Wire([reply({})] * 40)
    type_text(Outside("", act=True, socket=wire), "has:file")
    events = [(sent["params"]["type"], sent["params"]["key"]) for sent in wire.sent]
    assert all(sent["method"] == "Input.dispatchKeyEvent" for sent in wire.sent)
    assert events[:6] == [("keyDown", "h"), ("keyUp", "h"), ("keyDown", "a"), ("keyUp", "a"), ("keyDown", "s"), ("keyUp", "s")]
    assert events[6:10] == [("rawKeyDown", "Shift"), ("keyDown", ":"), ("keyUp", ":"), ("keyUp", "Shift")]
    assert "".join(sent["params"].get("text", "") for sent in wire.sent) == "has:file"
