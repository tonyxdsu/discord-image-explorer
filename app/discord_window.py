"""The Discord window: Microsoft Edge on Discord's own web client, with a profile of its own.

The user signs in there, on Discord's page. This module starts that window, and reads and
drives its page from outside through Edge's remote-control interface: it reads the page's
structure, sends real clicks and keys, and reads the answers the page receives. It runs
nothing inside the page and never reads the profile folder.

The login travels in the notices Edge sends about requests. `Outside` is the fence around
that: a connection sends only the commands it was opened for, and of what comes back it opens
replies to its own commands and, when asked to read answers, notices that an answer was
received. Every other frame is dropped by its first bytes, unread.
"""
from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PORT = 42873  # above Windows' ephemeral range, like the app's own port
DISCORD = "https://discord.com/app"
CLIENT_HOSTS = ("discord.com", "canary.discord.com", "ptb.discord.com")

# Edge's own first-run prompts, which would otherwise offer to sign the new profile in to a
# Microsoft account and sync it. Nothing here changes how Edge treats a page in the background:
# the window is meant to stay on show.
EDGE_SWITCHES = ["--no-first-run", "--no-default-browser-check", "--disable-features=msImplicitSignin",
                 "--disable-sync"]

# What a connection may send. LOOK reports no network traffic, reads no storage and runs
# nothing in the page. ACT adds real keys and clicks. ANSWER_COMMANDS are the three commands
# that read the answers a page receives; while they are in use Edge also sends notices that
# carry the login, and `Outside` drops those unread.
LOOK = frozenset({"Accessibility", "Browser", "DOM"})
ACT = LOOK | {"Input"}
ALWAYS = frozenset({"SystemInfo.getProcessInfo"})  # which process the browser is, to find its window
ANSWER_COMMANDS = frozenset({"Network.enable", "Network.disable", "Network.getResponseBody"})
ANSWER_NOTICE = '{"method":"Network.responseReceived",'

KEPT_PROPERTIES = {"focused", "disabled", "editable", "expanded", "selected", "checked", "multiline", "readonly",
                   "level", "hidden", "invalid", "modal", "pressed", "hasPopup", "autocomplete"}
KEYS = {"enter": ("Enter", "Enter", 13), "escape": ("Escape", "Escape", 27)}
TYPEABLE = re.compile(r"[a-z0-9: -]{1,40}")  # a search filter such as has:file, and nothing longer
SEARCH_WORD = "Search"                       # how an English client begins the search box's name
USER_AREA = "User status and settings"       # the region that shows who is signed in


def default_profile() -> Path:
    """Edge's profile for the Discord window: per user, and never inside the data directory."""
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / "DiscordImageExplorer-EdgeProfile"


def find_edge() -> Path | None:
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if base and (path := Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe").is_file():
            return path
    return None


def browser_info(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def tabs(port: int) -> list[dict]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
        return [target for target in json.load(response) if target.get("type") == "page"]


def open_window(port: int = DEFAULT_PORT, profile: Path | None = None, url: str = DISCORD,
                extra: tuple[str, ...] = ()) -> bool:
    """Start Edge with the Discord window's profile and its remote-control port. True once
    the port answers; False when Edge is missing or the port never opened."""
    edge = find_edge()
    if edge is None:
        return False
    command = [str(edge), f"--remote-debugging-port={port}", f"--user-data-dir={profile or default_profile()}",
               *EDGE_SWITCHES, *extra, url]
    detached = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=detached)
    for _ in range(100):
        if browser_info(port) is not None:
            return True
        time.sleep(0.2)
    return False


def close_window(port: int = DEFAULT_PORT) -> bool:
    """Close the browser on this port. False when none answers."""
    info = browser_info(port)
    if info is None:
        return False
    browser = Outside(info["webSocketDebuggerUrl"])
    try:
        browser.call("Browser.close")
    except Exception:  # the connection ends as the browser goes
        pass
    return True


class Outside:
    """One connection to a tab or to the browser.

    It sends only what it was opened for: commands that read structure; with `act`, real keys
    and clicks; with `answers`, the three commands that read the answers a page receives.
    Of what the browser sends back it opens replies to its own commands and, with `answers`,
    notices that an answer was received. Everything else is dropped by its first bytes,
    unread. With the network part on, that is where every notice carrying the login goes.
    """
    may = LOOK
    commands: frozenset = ALWAYS
    received: list | None = None
    dropped = 0

    def __init__(self, address: str, act: bool = False, answers: bool = False, socket=None):
        if socket is None:
            import websocket  # the `websocket-client` package
            socket = websocket.create_connection(address, suppress_origin=True, timeout=60)
            self.timed_out = websocket.WebSocketTimeoutException
        else:  # a test's stand-in for the connection
            self.timed_out = TimeoutError
        self.socket = socket
        self.sent = 0
        self.may = ACT if act else LOOK
        self.commands = ALWAYS | ANSWER_COMMANDS if answers else ALWAYS
        self.received = [] if answers else None

    def take(self, frame) -> dict | None:
        """A reply to one of this connection's commands, or None. A notice of an answer
        received is kept on the side; any other frame is counted and left unopened."""
        if isinstance(frame, str) and frame.startswith('{"id":'):
            return json.loads(frame)
        if self.received is not None and isinstance(frame, str) and frame.startswith(ANSWER_NOTICE):
            self.received.append(json.loads(frame)["params"])
        else:
            self.dropped += 1
        return None

    def call(self, method: str, **params):
        if method.split(".")[0] not in self.may and method not in self.commands:
            raise ValueError(f"{method} is not a command this connection may send")
        self.sent += 1
        self.socket.send(json.dumps({"id": self.sent, "method": method, "params": params}))
        while True:
            answer = self.take(self.socket.recv())
            if answer is None or answer.get("id") != self.sent:
                continue
            if "error" in answer:
                raise RuntimeError(f"{method}: {answer['error'].get('message')}")
            return answer.get("result") or {}

    def wait_for_answer(self, wanted, seconds: float) -> dict | None:
        """The first answer received, and not yet handed out, that `wanted` accepts; waits up
        to `seconds` for it. Answers it passes over are forgotten."""
        end = time.monotonic() + seconds
        while True:
            while self.received:
                notice = self.received.pop(0)
                if wanted(notice):
                    return notice
            left = end - time.monotonic()
            if left <= 0:
                return None
            self.socket.settimeout(min(left, 0.2))
            try:
                self.take(self.socket.recv())
            except self.timed_out:
                pass
            finally:
                self.socket.settimeout(60)

    def close(self) -> None:
        self.socket.close()


def describe_address(address: str, hosts: tuple[str, ...] = CLIENT_HOSTS) -> dict:
    """What a tab's address says, without the address itself: ids are kept, nothing else."""
    url = urlsplit(address)
    if url.netloc not in hosts:
        return {"kind": "another site" if url.scheme in ("http", "https") else "a browser page"}
    parts = [part for part in url.path.split("/") if part]
    if parts[:1] == ["channels"] and len(parts) >= 3 and parts[1] == "@me" and parts[2].isdigit():
        return {"kind": "a direct or group chat", "chat": parts[2]}
    if parts[:1] == ["channels"] and len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
        return {"kind": "a server channel", "server": parts[1], "chat": parts[2]}
    if parts[:1] == ["channels"]:
        return {"kind": "Discord, with no chat open"}
    if parts[:1] in (["login"], ["register"]):
        return {"kind": "Discord's sign-in page"}
    return {"kind": "another Discord page"}


def chat_tab(port: int, hosts: tuple[str, ...] = CLIENT_HOSTS) -> tuple[dict, dict] | None:
    """The first tab that shows a chat, and what its address says. None when there is none."""
    for page in tabs(port):
        described = describe_address(page.get("url") or "", hosts)
        if "chat" in described:
            return page, described
    return None


# --- reading the page ---

def slim(node: dict) -> dict:
    """The parts of an accessibility node that are kept."""
    def value(key: str):
        return (node.get(key) or {}).get("value")

    properties = {item["name"]: (item.get("value") or {}).get("value") for item in node.get("properties") or []
                  if item.get("name") in KEPT_PROPERTIES}
    return {"id": node.get("nodeId"), "parent": node.get("parentId"), "ignored": bool(node.get("ignored")),
            "role": value("role") or "", "name": value("name") or "", "value": value("value"),
            "properties": properties, "dom": node.get("backendDOMNodeId")}


def controls(page: Outside) -> list[dict]:
    """Every node of the page's accessibility tree as it is now, slimmed."""
    return [slim(node) for node in page.call("Accessibility.getFullAXTree").get("nodes") or []]


def signed_in_as(nodes: list[dict], account: str) -> bool:
    """Whether the region that shows who is signed in names this account."""
    by_id = {node["id"]: node for node in nodes}
    for node in nodes:
        if node["ignored"] or account.lower() not in node["name"].lower():
            continue
        above = node
        for _ in range(200):  # a tree is never this deep; the bound keeps a malformed one from looping
            if above is None:
                break
            if above["role"] == "region" and above["name"] == USER_AREA:
                return True
            above = by_id.get(above["parent"])
    return False


def search_box(nodes: list[dict]) -> dict | None:
    """The chat's search box: the one combobox an English client names "Search <chat>"."""
    boxes = [n for n in nodes if not n["ignored"] and n["role"] == "combobox" and n["name"].split(" ")[0] == SEARCH_WORD]
    return boxes[0] if len(boxes) == 1 else None


def focused_control(nodes: list[dict]) -> dict | None:
    return next((n for n in nodes if not n["ignored"] and n["properties"].get("focused")
                 and n["role"] not in ("RootWebArea", "WebArea")), None)


def search_has_focus(nodes: list[dict]) -> bool:
    box, focus = search_box(nodes), focused_control(nodes)
    return box is not None and focus is not None and focus["id"] == box["id"]


def page_buttons(page: Outside) -> dict:
    """The buttons that turn result pages, found by how they are built and not by their names:
    `rel="next"` and `rel="prev"` on the two end buttons, and between them one button per
    page, the one showing marked `aria-current="page"`. Empty when no results are showing."""
    root = page.call("DOM.getDocument", depth=0)["root"]["nodeId"]
    found: dict = {"numbers": []}
    for rel, key in (("next", "next"), ("prev", "previous")):
        ids = page.call("DOM.querySelectorAll", nodeId=root, selector=f'nav button[rel="{rel}"]').get("nodeIds") or []
        if len(ids) == 1:
            flat = page.call("DOM.getAttributes", nodeId=ids[0]).get("attributes") or []
            found[key] = {"node": ids[0], "disabled": "disabled" in flat[0::2]}
    if "next" not in found:
        return {}
    for node_id in page.call("DOM.querySelectorAll", nodeId=root,
                             selector='nav:has(button[rel="next"]) [role="button"]').get("nodeIds") or []:
        flat = page.call("DOM.getAttributes", nodeId=node_id).get("attributes") or []
        attributes = dict(zip(flat[0::2], flat[1::2]))
        digits = re.findall(r"\d+", attributes.get("aria-label") or "")
        if len(digits) == 1:
            found["numbers"].append({"node": node_id, "page": int(digits[0]),
                                     "current": attributes.get("aria-current") == "page"})
    return found


# --- real input ---

def press(page: Outside, key: str) -> None:
    name, code, virtual = KEYS[key]
    common = dict(key=name, code=code, windowsVirtualKeyCode=virtual, nativeVirtualKeyCode=virtual)
    text = {"text": "\r", "unmodifiedText": "\r"} if key == "enter" else {}
    page.call("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", **common, **text)
    time.sleep(random.uniform(0.04, 0.10))
    page.call("Input.dispatchKeyEvent", type="keyUp", **common)


def type_text(page: Outside, text: str) -> None:
    """Type as a keyboard does: a key down that carries the character, then the key up, with
    a person's uneven gaps. Shift is held for a colon."""
    if not TYPEABLE.fullmatch(text):
        raise ValueError("only a short search filter can be typed: lower-case letters, digits, colon, space, hyphen")
    shift = dict(key="Shift", code="ShiftLeft", windowsVirtualKeyCode=16, nativeVirtualKeyCode=16)
    for character in text:
        if character == ":":
            key, held = dict(key=":", code="Semicolon", windowsVirtualKeyCode=186), True
        elif character == " ":
            key, held = dict(key=" ", code="Space", windowsVirtualKeyCode=32), False
        elif character == "-":
            key, held = dict(key="-", code="Minus", windowsVirtualKeyCode=189), False
        elif character.isdigit():
            key, held = dict(key=character, code="Digit" + character, windowsVirtualKeyCode=ord(character)), False
        else:
            key, held = dict(key=character, code="Key" + character.upper(), windowsVirtualKeyCode=ord(character.upper())), False
        key["nativeVirtualKeyCode"] = key["windowsVirtualKeyCode"]
        modifiers = 8 if held else 0
        if held:
            page.call("Input.dispatchKeyEvent", type="rawKeyDown", modifiers=8, **shift)
        page.call("Input.dispatchKeyEvent", type="keyDown", text=character, unmodifiedText=character,
                  modifiers=modifiers, **key)
        time.sleep(random.uniform(0.03, 0.08))
        page.call("Input.dispatchKeyEvent", type="keyUp", modifiers=modifiers, **key)
        if held:
            page.call("Input.dispatchKeyEvent", type="keyUp", modifiers=0, **shift)
        time.sleep(random.uniform(0.06, 0.18))


def select_all_and_delete(page: Outside) -> None:
    """Empty the box that has the focus, the way a person does: Ctrl+A, then Backspace."""
    control = dict(key="Control", code="ControlLeft", windowsVirtualKeyCode=17, nativeVirtualKeyCode=17)
    letter = dict(key="a", code="KeyA", windowsVirtualKeyCode=65, nativeVirtualKeyCode=65, modifiers=2)
    back = dict(key="Backspace", code="Backspace", windowsVirtualKeyCode=8, nativeVirtualKeyCode=8)
    page.call("Input.dispatchKeyEvent", type="rawKeyDown", modifiers=2, **control)
    page.call("Input.dispatchKeyEvent", type="rawKeyDown", commands=["selectAll"], **letter)
    time.sleep(random.uniform(0.04, 0.09))
    page.call("Input.dispatchKeyEvent", type="keyUp", **letter)
    page.call("Input.dispatchKeyEvent", type="keyUp", modifiers=0, **control)
    time.sleep(random.uniform(0.08, 0.2))
    page.call("Input.dispatchKeyEvent", type="rawKeyDown", **back)
    time.sleep(random.uniform(0.04, 0.09))
    page.call("Input.dispatchKeyEvent", type="keyUp", **back)


def click(page: Outside, node: dict | None = None, node_id: int | None = None) -> float:
    """A real click somewhere inside a control: bring it on screen, move there, press, release.
    The control is an accessibility node, or a DOM node id. Returns the seconds it took, which
    run to several when nobody can see the window."""
    where = {"nodeId": node_id} if node_id is not None else {"backendNodeId": node["dom"]}
    started = time.monotonic()
    page.call("DOM.scrollIntoViewIfNeeded", **where)
    quad = page.call("DOM.getBoxModel", **where)["model"]["border"]
    xs, ys = quad[0::2], quad[1::2]
    x = min(xs) + (max(xs) - min(xs)) * random.uniform(0.3, 0.7)
    y = min(ys) + (max(ys) - min(ys)) * random.uniform(0.3, 0.7)
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    time.sleep(random.uniform(0.05, 0.15))
    page.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
    time.sleep(random.uniform(0.04, 0.11))
    page.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", buttons=0, clickCount=1)
    return time.monotonic() - started


# --- the window on the desktop, asked of Windows itself ---

def window_on_show(port: int, tab: dict | None = None, grid: int = 6) -> dict | None:
    """Whether the Discord window can be seen: `{"minimised", "share", "tab_showing", "handle", "rect"}`.

    `share` is the part of the window, from 0 to 1, where it is the topmost window on screen.
    `tab_showing` is whether the given tab is the one in front in its window. `handle` and
    `rect` are Windows' own name for the window and where it is. None when this is not
    Windows or the window cannot be found, and then nothing is known.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    info = browser_info(port)
    if info is None:
        return None
    browser = Outside(info["webSocketDebuggerUrl"])
    try:
        processes = browser.call("SystemInfo.getProcessInfo").get("processInfo") or []
    except RuntimeError:
        return None
    finally:
        browser.close()
    pid = next((p["id"] for p in processes if p.get("type") == "browser"), None)
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    user32.GetAncestor.argtypes, user32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    user32.GetWindow.argtypes, user32.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    windows: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(handle, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(owner))
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(handle, name, 64)
        if owner.value == pid and user32.IsWindowVisible(handle) and name.value == "Chrome_WidgetWin_1" \
                and not user32.GetWindow(handle, 4):  # 4: its owner; a browser window has none
            windows.append(handle)
        return True

    user32.EnumWindows(each, 0)
    if not windows:
        return None

    def title(handle) -> str:
        text = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(handle, text, 512)
        return text.value

    # The window's title begins with the title of the tab in front. Titles are compared here
    # and go nowhere else: they name the chat.
    tab_title = (tab or {}).get("title") or ""
    handle = next((h for h in windows if tab_title and title(h).startswith(tab_title)), None)
    tab_showing = handle is not None if tab_title else None
    handle = handle or windows[0]
    rect = wintypes.RECT()
    user32.GetWindowRect(handle, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    place = {"handle": handle, "rect": (rect.left, rect.top, width, height)}
    if user32.IsIconic(handle):
        return {"minimised": True, "share": 0.0, "tab_showing": tab_showing, **place}
    seen = 0
    for column in range(grid):
        for row in range(grid):
            point = wintypes.POINT(rect.left + int(width * (column + 0.5) / grid),
                                   rect.top + int(height * (row + 0.5) / grid))
            top = user32.WindowFromPoint(point)
            seen += bool(top) and user32.GetAncestor(top, 2) == handle  # 2: the top-level window it belongs to
    return {"minimised": False, "share": seen / (grid * grid), "tab_showing": tab_showing, **place}


def bring_to_front(handle: int) -> None:
    """Put the Discord window on top of the others, without giving it the keyboard."""
    if sys.platform == "win32":
        import ctypes
        # 0: the top of the pile. 0x0053: keep its place and size, do not activate it, show it.
        ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(handle), ctypes.c_void_p(0), 0, 0, 0, 0, 0x0053)
