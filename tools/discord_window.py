"""What can be seen of Discord's web client from outside its page. A probe, not part of the app.

    python -m tools.discord_window open                 start Edge on Discord, with a profile of its own
    python -m tools.discord_window look [label]         read how the open page is built; change nothing
                                       [--wait SECONDS]  ... after a pause, to switch to the window first
    python -m tools.discord_window again <snapshot>     print the report again from a saved snapshot
    python -m tools.discord_window close                close that Edge window

`open` starts Microsoft Edge with a separate profile folder and its remote-control interface
switched on, showing Discord's own web client. You sign in there, on Discord's page. This
program takes no part in that and never reads the profile folder.

`look` reads the page's structure through that interface: its elements, their roles and
where they are. It runs nothing inside the page and sends no click or key. It never switches
on the parts of the interface that report network traffic or read the browser's storage,
which is where a login lives; `Outside.call` refuses them.

    python -m tools.discord_window act --account NAME focus-search | type TEXT | key NAME | click NAME [--read]

`act` sends real keys and clicks, for trying the steps of a fetch by hand on a test account.
It is fenced three ways. It acts only when NAME, the test account's name, is what the page
shows as signed in. It types and presses Enter only while the chat's search box has the
focus, never the message box. And it clicks only the search box or a button whose name is
interface text. `--read` also reads the answer the click brings: the network part is on for
that one click, and of what Edge then sends, only notices of answers received are opened.

What `look` prints is made of ids, counts, roles and sizes. A control's name is printed only
when it is made of the client's own interface words ("Next", "Search", "Page 3"). Chat names,
user names, message text and file names are counted and never printed. The full snapshot,
which does hold that text, is saved in the data directory for reading on this PC only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from app.discord_window import (CLIENT_HOSTS, DEFAULT_PORT, DISCORD, KEYS, TYPEABLE, Outside, browser_info, chat_tab,
                                click, close_window, controls, default_profile, describe_address, find_edge,
                                focused_control, open_window, press, search_box, search_has_focus, signed_in_as,
                                slim, tabs, type_text, window_on_show)
from app.library import Library

FILE_LINK = re.compile(r"^https://(?:cdn\.discordapp\.com|media\.discordapp\.net)/attachments/(\d+)/(\d+)/")

# A control's name is shown when every word in it is one of these or a short number, and at
# least one is an anchor word. Anything else is somebody's text and is only counted.
ANCHOR_WORDS = {"search", "next", "back", "previous", "page", "pages", "result", "results", "pagination",
                "sort", "jump", "clear", "filter", "filters"}
PLAIN_WORDS = {"of", "to", "go", "first", "last", "by", "newest", "oldest", "new", "old", "most", "relevant",
               "relevance", "messages", "media", "files", "links", "pins", "has", "image", "from", "more",
               "close", "open", "show", "hide", "options", "no", "found", "loading", "tab", "tabs"}
SHOWN_ROLES = {"button", "link", "combobox", "searchbox", "textbox", "navigation", "search", "tab", "tablist",
               "heading", "dialog", "alert", "status", "complementary", "region", "menuitem"}
LISTED_ONE_BY_ONE = {"combobox", "searchbox", "textbox", "navigation", "search", "dialog", "alert", "complementary"}
RESULT_COUNT = re.compile(r"^\d[\d,.\u00a0\u202f ]{0,12} results?$", re.IGNORECASE)

# Discord's login is a long string in three dot-separated parts. It lives in the browser's
# storage, which is never read here; this is a second guard for what gets written to disk.
LOGIN_SHAPED = re.compile(r"[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{5,8}\.[A-Za-z0-9_-]{25,}")
TEXT_FREE_TAGS = {"SCRIPT", "STYLE", "NOSCRIPT"}
LISTING_ADDRESS = re.compile(r"/api/v\d+/channels/\d+/messages/search$")


def take_snapshot(port: int, hosts: tuple[str, ...] = CLIENT_HOSTS) -> dict | None:
    """The structure of the first tab that shows a chat. None when no browser answers; with
    `tab` left as None when no tab shows a chat."""
    info = browser_info(port)
    if info is None:
        return None
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))  # a page's elements nest deeply
    pages = tabs(port)
    described = [describe_address(page.get("url") or "", hosts) for page in pages]
    snapshot = {"taken": datetime.now().astimezone().isoformat(timespec="seconds"), "browser": info.get("Browser"),
                "headless": "Headless" in (info.get("User-Agent") or ""), "tabs": described,
                "tab": None, "window": None, "ax": [], "boxes": {}, "dom": None, "masked": 0}
    chosen = next((n for n, d in enumerate(described) if "chat" in d), None)
    if chosen is None:
        return snapshot
    snapshot["tab"] = chosen

    browser = Outside(info["webSocketDebuggerUrl"])
    try:
        window = browser.call("Browser.getWindowForTarget", targetId=pages[chosen]["id"])
        snapshot["window"] = window.get("bounds")
    except RuntimeError:
        pass
    finally:
        browser.close()

    page = Outside(pages[chosen]["webSocketDebuggerUrl"])
    try:
        nodes = page.call("Accessibility.getFullAXTree").get("nodes") or []
        snapshot["ax"] = [slim(node) for node in nodes]
        wanted = [n for n in snapshot["ax"] if not n["ignored"] and n["role"] in SHOWN_ROLES and n.get("dom")]
        for node in wanted[:600]:
            try:
                quad = page.call("DOM.getBoxModel", backendNodeId=node["dom"])["model"]["border"]
            except (RuntimeError, KeyError):
                continue  # not laid out: hidden, or scrolled out of a virtual list
            xs, ys = quad[0::2], quad[1::2]
            snapshot["boxes"][str(node["dom"])] = [round(min(xs)), round(min(ys)),
                                                   round(max(xs) - min(xs)), round(max(ys) - min(ys))]
        snapshot["dom"] = page.call("DOM.getDocument", depth=-1, pierce=True).get("root")
        try:
            page.call("DOM.disable")
        except RuntimeError:
            pass
    finally:
        page.close()
    snapshot["masked"] = scrub(snapshot)
    return snapshot


def scrub(snapshot: dict) -> int:
    """Empty the page's scripts and styles, and mask anything shaped like a login. Returns how
    many strings were masked."""
    masked = 0

    def clean(item):
        nonlocal masked
        if isinstance(item, dict):
            if item.get("nodeName") in TEXT_FREE_TAGS:
                item.pop("children", None)
            for key, inner in item.items():
                item[key] = clean(inner)
        elif isinstance(item, list):
            item[:] = [clean(inner) for inner in item]
        elif isinstance(item, str) and len(item) >= 55 and LOGIN_SHAPED.search(item):
            masked += 1
            return LOGIN_SHAPED.sub("<masked>", item)
        return item

    clean(snapshot)
    return masked


# --- acting, for trials on a test account ---

def read_answer(page: Outside, seconds: float) -> dict | None:
    """What the next listing answer holds, by counts. The network part must be on."""
    started = time.monotonic()
    notice = page.wait_for_answer(lambda a: LISTING_ADDRESS.search(urlsplit(a["response"]["url"]).path), seconds)
    if notice is None:
        return None
    response = notice["response"]
    query = dict(pair.split("=", 1) for pair in urlsplit(response["url"]).query.split("&") if "=" in pair)
    found = {"waited_ms": round((time.monotonic() - started) * 1000), "status": response["status"],
             "asked": {key: query[key] for key in ("has", "offset", "sort_by", "sort_order") if key in query},
             "other_query_keys": sorted(set(query) - {"has", "offset", "sort_by", "sort_order"}),
             "limit_headers": sorted(name.lower() for name in response["headers"]
                                     if name.lower().startswith(("x-ratelimit", "retry-after")))}
    listing = None
    for _ in range(60):  # the notice comes with the headers; the content may still be arriving
        try:
            body = page.call("Network.getResponseBody", requestId=notice["requestId"])
            text = body["body"]
            if body.get("base64Encoded"):
                import base64
                text = base64.b64decode(text).decode("utf-8")
            listing = json.loads(text)
            break
        except (RuntimeError, ValueError):
            time.sleep(0.05)
    if isinstance(listing, dict) and isinstance(listing.get("messages"), list):
        from app.images import SUFFIXES
        hits = [hit for group in listing["messages"] for hit in group if hit.get("hit", True)]
        files = [a for hit in hits for a in hit.get("attachments") or []]
        images = [a for a in files if Path(a.get("filename") or "").suffix.lower() in SUFFIXES]
        found |= {"results": len(listing["messages"]), "total_results": listing.get("total_results"),
                  "attachments": len(files), "image_attachments": len(images),
                  "results_without_an_image_attachment": sum(
                      not any(Path(a.get("filename") or "").suffix.lower() in SUFFIXES
                              for a in hit.get("attachments") or []) for hit in hits),
                  "top_level_keys": sorted(listing)}
    elif listing is not None:
        found["answer_keys"] = sorted(listing) if isinstance(listing, dict) else type(listing).__name__
    return found


def state_lines(nodes: list[dict], plain: bool) -> list[str]:
    """What matters after an action: where the focus is, the search box, the count, the page buttons."""
    lines = []
    focus, box = focused_control(nodes), search_box(nodes)
    lines.append("  focus: " + (f"{focus['role']} {shown(focus['name'], plain)}" if focus else "nothing")
                 + (" (the search box)" if search_has_focus(nodes) else ""))
    if box is not None:
        value = box.get("value") or ""
        lines.append(f"  search box: {'expanded, ' if box['properties'].get('expanded') else ''}"
                     + (f'value "{value}"' if plain or TYPEABLE.fullmatch(value) else f"value of {len(value)} characters"))
    else:
        lines.append("  search box: not found")
    counts = sorted({n["name"] for n in nodes if not n["ignored"] and RESULT_COUNT.match(n["name"])})
    lines.append("  result count: " + (", ".join(counts) or "none on the page"))
    buttons = [n for n in nodes if not n["ignored"] and n["role"] == "button" and is_interface_text(n["name"])]
    lines.append("  buttons named in interface text: " + (", ".join(
        f'"{n["name"]}"' + (" (disabled)" if n["properties"].get("disabled") else "") for n in buttons[:30]) or "none"))
    popups = Counter(n["role"] for n in nodes if not n["ignored"] and n["role"] in ("listbox", "option", "menu", "dialog", "alert"))
    lines.append("  lists and pop-ups: " + (", ".join(f"{role} {count}" for role, count in popups.items()) or "none"))
    return lines


# --- the report ---

def shown(name: str, plain: bool = False) -> str:
    """A name as the report prints it: itself when it is interface vocabulary, else its length."""
    if not name:
        return '""'
    if plain or is_interface_text(name):
        return f'"{name}"'
    return f"<name: {len(name)} characters>"


def is_interface_text(name: str) -> bool:
    if len(name) > 40:
        return False
    if RESULT_COUNT.match(name):
        return True
    words = re.findall(r"[A-Za-z]+|\d+", name.lower())
    if not words or re.sub(r"[A-Za-z0-9\s,.:()/-]", "", name):
        return False
    known = all(word in ANCHOR_WORDS or word in PLAIN_WORDS or (word.isdigit() and len(word) <= 6) for word in words)
    return known and any(word in ANCHOR_WORDS for word in words)


def id_shape(element_id: str) -> str | None:
    """`chat-messages-123-456` becomes `chat-messages-<n>-<n>`. None for an id that is not
    plainly made by the client's own code."""
    shape = re.sub(r"\d+", "<n>", element_id)
    if len(shape) > 48 or not re.fullmatch(r"[A-Za-z:_.<>-]+", shape) or not re.search(r"[A-Za-z]{3}", shape):
        return None
    return shape


def elements(root: dict | None):
    """Every element of a saved page, with its attributes and the elements above it."""
    stack = [(root, ())] if root else []
    while stack:
        node, above = stack.pop()
        here = above
        if node.get("nodeType") == 1:
            flat = node.get("attributes") or []
            attributes = dict(zip(flat[0::2], flat[1::2]))
            yield node, attributes, above
            here = above + ((node.get("nodeName"), attributes.get("id") or ""),)
        for key in ("children", "shadowRoots"):
            for child in reversed(node.get(key) or []):
                stack.append((child, here))
        for key in ("contentDocument", "templateContent"):
            if node.get(key):
                stack.append((node[key], here))


def report(snapshot: dict, plain: bool = False) -> list[str]:
    lines = [f"Taken {snapshot['taken']} from {snapshot['browser']}"
             + (" (no window: this was a headless test)" if snapshot.get("headless") else "")]
    kinds = Counter(tab["kind"] for tab in snapshot["tabs"])
    lines.append("Tabs: " + (", ".join(f"{count} x {kind}" for kind, count in kinds.items()) or "none"))
    if snapshot["tab"] is None:
        lines.append("No tab shows a chat. Open a direct or group chat in the Discord window and look again.")
        return lines
    tab = snapshot["tabs"][snapshot["tab"]]
    lines.append(f"Read: {tab['kind']}, id {tab['chat']}" + (f" in server {tab['server']}" if "server" in tab else ""))
    if snapshot.get("window"):
        w = snapshot["window"]
        lines.append(f"Window: {w.get('windowState')}, {w.get('width')} x {w.get('height')}")
    if snapshot.get("masked"):
        lines.append(f"{snapshot['masked']} string(s) shaped like a login were masked before saving.")

    nodes = [node for node in snapshot["ax"] if not node["ignored"]]
    lines.append(f"Accessibility tree: {len(snapshot['ax'])} nodes, {len(nodes)} of them exposed")
    roles = Counter(node["role"] for node in nodes)
    lines.append("  roles: " + ", ".join(f"{role} {count}" for role, count in roles.most_common(30)))

    def state(node: dict) -> str:
        notes = [key for key in ("focused", "disabled", "expanded", "selected", "multiline", "readonly", "pressed")
                 if node["properties"].get(key) is True]
        if node["properties"].get("editable"):
            notes.append("editable")
        if isinstance(node.get("value"), str) and node["value"]:
            is_search = node["value"].replace(" ", "").lower() == "has:image"
            notes.append('value is "has:image"' if is_search else f"value of {len(node['value'])} characters")
        box = snapshot["boxes"].get(str(node.get("dom")))
        if box:
            notes.append(f"at {box[0]},{box[1]} size {box[2]}x{box[3]}")
        else:
            notes.append("not laid out")
        return ", ".join(notes)

    focused = [node for node in nodes if node["properties"].get("focused") and node["role"] not in ("RootWebArea", "WebArea")]
    lines.append("Focused: " + ("; ".join(f"{n['role']} {shown(n['name'], plain)}" for n in focused) or "nothing"))

    lines.append("Controls listed one by one:")
    for node in nodes:
        if node["role"] in LISTED_ONE_BY_ONE:
            lines.append(f"  {node['role']} {shown(node['name'], plain)}: {state(node)}")
    lines.append("Controls whose name is interface text:")
    named = [node for node in nodes if node["role"] in SHOWN_ROLES and node["role"] not in LISTED_ONE_BY_ONE
             and node["name"] and (plain or is_interface_text(node["name"]))]
    for node in named[:80]:
        lines.append(f"  {node['role']} {shown(node['name'], plain)}: {state(node)}")
    if len(named) > 80:
        lines.append(f"  ... and {len(named) - 80} more")
    hidden = Counter(node["role"] for node in nodes if node["role"] in SHOWN_ROLES
                     and node["role"] not in LISTED_ONE_BY_ONE and node["name"] and node not in named)
    lines.append("Controls whose name was not printed: " + (", ".join(f"{r} {c}" for r, c in hidden.most_common()) or "none"))
    counts = sorted({node["name"] for node in nodes if RESULT_COUNT.match(node["name"])})
    lines.append("Result count on the page: " + (", ".join(f'"{c}"' for c in counts) or "not found"))

    by_element = {node["dom"]: node for node in nodes if node.get("dom")}
    shapes, role_attributes, frames, times, current = Counter(), Counter(), Counter(), 0, Counter()
    links, link_homes, pictures = set(), Counter(), 0
    total = 0
    for node, attributes, above in elements(snapshot.get("dom")):
        total += 1
        if attributes.get("id") and (shape := id_shape(attributes["id"])):
            shapes[shape] += 1
        if re.fullmatch(r"[a-z]{2,20}", attributes.get("role") or ""):
            role_attributes[attributes["role"]] += 1
        if re.fullmatch(r"[a-z]{1,12}", attributes.get("aria-current") or ""):
            name = by_element.get(node.get("backendNodeId"), {}).get("name", "")
            current[f"{node['nodeName'].lower()} {shown(name, plain)} aria-current={attributes['aria-current']}"] += 1
        if node["nodeName"] == "TIME" and attributes.get("datetime"):
            times += 1
        if node["nodeName"] == "IFRAME":
            frames[urlsplit(attributes.get("src") or "").netloc or "(no address)"] += 1
        if node["nodeName"] == "IMG" and FILE_LINK.match(attributes.get("src") or ""):
            pictures += 1
        if node["nodeName"] == "A" and (match := FILE_LINK.match(attributes.get("href") or "")):
            links.add(match.group(2))
            home = next((id_shape(element_id) for _, element_id in reversed(above) if element_id and id_shape(element_id)), None)
            link_homes[home or "(no element with an id above it)"] += 1
    lines.append(f"Page: {total} elements, {times} time stamps, {pictures} pictures served from Discord's attachment hosts")
    lines.append(f"  links to attachment files: {sum(link_homes.values())} ({len(links)} different attachment ids), "
                 "by the nearest element with an id above them: "
                 + (", ".join(f"{home} {count}" for home, count in link_homes.most_common(6)) or "none"))
    repeated = [(shape, count) for shape, count in shapes.most_common(40) if count >= 2]
    lines.append("  element id shapes seen twice or more: " + (", ".join(f"{s} {c}" for s, c in repeated) or "none"))
    lines.append("  role attributes: " + (", ".join(f"{r} {c}" for r, c in role_attributes.most_common(25)) or "none"))
    lines.append("  current-item marks: " + (", ".join(f"{k} {c}" for k, c in current.items()) or "none"))
    lines.append("  frames from: " + (", ".join(f"{host} {count}" for host, count in frames.items()) or "none"))
    return lines


# --- commands ---

def run_open(args: argparse.Namespace) -> int:
    info = browser_info(args.port)
    if info is not None:
        print(f"A browser already answers on port {args.port} ({info.get('Browser')}). Use that window.")
        return 0
    if find_edge() is None:
        print("Microsoft Edge was not found on this PC.", file=sys.stderr)
        return 1
    profile = Path(args.profile) if args.profile else default_profile()
    if not open_window(args.port, profile, args.url):
        print("Edge started but its remote-control port did not open. If a window with this profile was already "
              "open, close it and run this again.", file=sys.stderr)
        return 1
    print("The Discord window is open: Microsoft Edge, with a profile of its own.")
    print(f"  Profile folder (Edge's; this program never reads it): {profile}")
    print("  Sign in there, on Discord's own page. Scanning the QR code with the phone app avoids typing a password.")
    print("  Edge keeps the sign-in in that folder, so the next `open` starts signed in.")
    print(f"  While the window is open, programs on this PC can control it through port {args.port} on 127.0.0.1.")
    print("  Close it with:  python -m tools.discord_window close")
    return 0


def run_look(args: argparse.Namespace) -> int:
    hosts = (*CLIENT_HOSTS, *args.also_host)
    if args.wait:
        print(f"Looking in {args.wait:g} seconds: switch to the Discord window now.", flush=True)
        time.sleep(args.wait)
    snapshot = take_snapshot(args.port, hosts)
    if snapshot is None:
        print(f"No browser answers on port {args.port}. Start it with:  python -m tools.discord_window open",
              file=sys.stderr)
        return 1
    lines = report(snapshot, plain=args.plain)
    seen = window_on_show(args.port)
    if seen is not None:
        lines.append("On the desktop: " + ("minimised" if seen["minimised"] else f"{seen['share']:.0%} of the window is on show"))
    if snapshot["tab"] is not None:
        folder = Library(args.data_dir).dir / "discord-window"
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{re.sub(r'[^A-Za-z0-9_-]', '_', args.label)}-{datetime.now():%Y%m%d-%H%M%S}"
        (folder / f"{stem}.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        (folder / f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        lines.append(f"Saved: {folder / (stem + '.txt')} (this report) and {stem}.json (the full snapshot; private)")
    print("\n".join(lines))
    return 0 if snapshot["tab"] is not None else 1


def run_again(args: argparse.Namespace) -> int:
    snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
    print("\n".join(report(snapshot, plain=args.plain)))
    return 0


def run_act(args: argparse.Namespace) -> int:
    hosts = (*CLIENT_HOSTS, *args.also_host)
    if browser_info(args.port) is None:
        print(f"No browser answers on port {args.port}.", file=sys.stderr)
        return 1
    found = chat_tab(args.port, hosts)
    if found is None:
        print("No tab shows a chat.", file=sys.stderr)
        return 1
    tab, described = found
    page = Outside(tab["webSocketDebuggerUrl"], act=True, answers=args.read)
    try:
        nodes = controls(page)
        if not signed_in_as(nodes, args.account):
            print(f"Refused: the page does not show {args.account!r} as the account signed in.", file=sys.stderr)
            return 2
        print(f"Chat {described['chat']}, signed in as the test account. Before:")
        print("\n".join(state_lines(nodes, args.plain)))
        answer = None
        if args.action == "focus-search":
            box = search_box(nodes)
            if box is None:
                print("Refused: no single search box was found.", file=sys.stderr)
                return 2
            click(page, box)
        elif args.action == "type":
            if not search_has_focus(nodes):
                print("Refused: the search box does not have the focus.", file=sys.stderr)
                return 2
            type_text(page, args.value)
        elif args.action == "key":
            if args.value not in KEYS:
                print(f"Refused: the keys are {', '.join(KEYS)}.", file=sys.stderr)
                return 2
            if args.value == "enter" and not search_has_focus(nodes):
                print("Refused: Enter is sent only while the search box has the focus.", file=sys.stderr)
                return 2
            press(page, args.value)
        elif args.action == "click":
            targets = [n for n in nodes if not n["ignored"] and n["role"] == "button" and n["name"] == args.value
                       and is_interface_text(n["name"]) and not n["properties"].get("disabled")]
            if len(targets) != 1:
                print(f"Refused: {len(targets)} enabled buttons are named {args.value!r} in interface text.", file=sys.stderr)
                return 2
            if args.read:
                page.call("Network.enable")
            print(f"  click sent in {round(click(page, targets[0]) * 1000)} ms")
            if args.read:
                answer = read_answer(page, args.settle + 8)
                page.call("Network.disable")
        time.sleep(args.settle)
        print("After:")
        print("\n".join(state_lines(controls(page), args.plain)))
        if args.read:
            print(f"  the listing answer: {answer if answer else 'none arrived'}")
            print(f"  notices dropped unread while the network part was on: {page.dropped}")
        return 0
    finally:
        page.close()


def run_close(args: argparse.Namespace) -> int:
    print("Closed." if close_window(args.port) else f"No browser answers on port {args.port}; nothing to close.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="python -m tools.discord_window", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, run, help_text: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--port", type=int, default=DEFAULT_PORT, help="remote-control port (default: %(default)s)")
        command.set_defaults(run=run)
        return command

    opening = add("open", run_open, "start Edge on Discord with a profile of its own")
    opening.add_argument("--profile", help="profile folder for Edge (default: one under %%LOCALAPPDATA%%)")
    opening.add_argument("--url", default=DISCORD, help="page to open instead of Discord, for a test page")

    looking = add("look", run_look, "read how the open page is built, and change nothing")
    looking.add_argument("label", nargs="?", default="look", help="a word for the saved files, e.g. first, second, last")
    looking.add_argument("--data-dir", help="the app's data directory; the snapshot is saved inside it")
    looking.add_argument("--wait", type=float, default=0, metavar="SECONDS",
                         help="look after this many seconds, to catch the page while its window has the focus")
    looking.add_argument("--plain", action="store_true",
                         help="print every control's name as it is. NOT for a private account: only for a test page")
    looking.add_argument("--also-host", action="append", default=[], metavar="HOST:PORT",
                         help="treat this address as the client's too, for a test page")

    again = commands.add_parser("again", help="print the report again from a saved snapshot")
    again.add_argument("snapshot")
    again.add_argument("--plain", action="store_true", help=argparse.SUPPRESS)
    again.set_defaults(run=run_again)

    acting = add("act", run_act, "send real keys or clicks to the page, for trials on a test account")
    acting.add_argument("--account", required=True, help="the test account's name; nothing is sent unless the page shows it as signed in")
    acting.add_argument("action", choices=["focus-search", "type", "key", "click"])
    acting.add_argument("value", nargs="?", default="", help="the text to type, the key (enter, escape), or the button's name")
    acting.add_argument("--read", action="store_true", help="with click: also read the listing answer the click brings")
    acting.add_argument("--settle", type=float, default=1.5, metavar="SECONDS", help="wait before reading the page again")
    acting.add_argument("--plain", action="store_true", help="print names and the search box's value as they are (test account only)")
    acting.add_argument("--also-host", action="append", default=[], metavar="HOST:PORT", help="for a test page")

    add("close", run_close, "close that Edge window")
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
