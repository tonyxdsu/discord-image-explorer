"""A local page that stands in for Discord's search panel, for trying things without Discord.

    python -m tools.discord_standin [port]

It serves one made-up chat at http://127.0.0.1:<port>/channels/@me/<id>, built the way the
real page was found to be built: a message box that has the focus, a search box that is the
page's only combobox, a "Search Results" region, and page buttons marked `rel="prev"`,
`rel="next"` and `aria-current="page"`. Names and message text are placeholders that start
with PRIVATE, so a report that prints one is easy to catch.

The page also keeps a login the way a web client does: a header on its API requests, a
cookie, a token in its first WebSocket frame and a password in a sign-in request. Their
values start with PLANTED, so a test can count where they turn up. Nothing here is Discord's
code or content, and nothing here contacts Discord.

A test steers it through addresses under /standin/:

    /standin/reset?total=60     start again with this many messages
    /standin/add?n=3            that many newer messages arrive
    /standin/next?status=429&retry_after=7&skip=1
                                answer one coming listing request (after skipping `skip`) with
                                429, 202, 401, 403, 500, or `hang` to give no answer at all

To look at it the way the probe looks at Discord:

    python -m tools.discord_window open --port 9338 --profile <a temporary folder> --url <the address above>
    python -m tools.discord_window look --port 9338 --also-host 127.0.0.1:<port> --data-dir <a temporary folder>
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

DEFAULT_PORT = 42874
TOKEN = "PLANTED-TOKEN-0001"
CHAT = 1100000000000000007
EPOCH_MS = 1420070400000
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")

STATE = {"total": 60, "next": []}  # how many messages exist, and answers ordered for coming requests
LOCK = threading.Lock()


def message(k: int) -> dict:
    """Message k, counted from the oldest, so a newer arrival changes none before it.

    Most carry one picture. Every seventh carries two, and every tenth carries only a video,
    which a `has:file` search lists and a `has:image` search does not.
    """
    ms = 1_790_000_000_000 + (k + 1) * 60_000
    message_id = ((ms - EPOCH_MS) << 22) | (k + 1)
    names = [f"PRIVATE-CLIP-{k}.mp4"] if k % 10 == 9 else [f"PRIVATE-FILE-NAME-{k}-{n}.png" for n in range(2 if k % 7 == 6 else 1)]
    attachments = []
    for n, name in enumerate(names):
        attachment_id = message_id + ((n + 1) << 12)
        url = f"https://cdn.discordapp.com/attachments/{CHAT}/{attachment_id}/{name}?ex=6a&is=69&hm=a1"
        attachments.append({"id": str(attachment_id), "filename": name, "size": len(PNG), "url": url,
                            "proxy_url": url.replace("cdn.discordapp.com", "media.discordapp.net"),
                            "content_type": "video/mp4" if name.endswith(".mp4") else "image/png", "width": 1, "height": 1})
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000)) + ".000000+00:00"
    return {"id": str(message_id), "type": 0, "content": f"PRIVATE-MESSAGE-TEXT-{k}", "channel_id": str(CHAT),
            "author": {"id": "200000000000000001", "username": "PRIVATE-USER-NAME",
                       "global_name": "PRIVATE-DISPLAY-NAME", "discriminator": "0"},
            "attachments": attachments, "embeds": [], "mentions": [], "pinned": False, "timestamp": stamp,
            "edited_timestamp": None, "flags": 0, "hit": True}


def listed(has: str) -> list[dict]:
    """Every message the search lists, newest first."""
    with LOCK:
        total = STATE["total"]
    found = [message(k) for k in range(total - 1, -1, -1)]
    if has == "image":
        found = [m for m in found if not m["attachments"][0]["filename"].endswith(".mp4")]
    return found


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Stand-in | @PRIVATE-DISPLAY-NAME</title>
<style>
 body { font: 14px sans-serif; margin: 0; display: grid; grid-template-columns: 180px 1fr 420px; height: 100vh; }
 nav, main, section { overflow: auto; padding: 8px; }
 [contenteditable] { border: 1px solid #888; min-height: 1.4em; padding: 2px 4px; }
 #pager button, #pager [role=button] { margin: 2px; display: inline-block; padding: 2px 6px; border: 1px solid #888; cursor: pointer; }
 #pager [aria-current] { background: #ccd; }
 pre { white-space: pre-wrap; font-size: 11px; }
</style></head>
<body>
<nav aria-label="Private channels">
  <a href="/channels/@me/1100000000000000007" aria-label="PRIVATE-DISPLAY-NAME (direct message)">PRIVATE-DISPLAY-NAME</a>
  <section aria-label="User status and settings"><span>PRIVATE-OWN-NAME</span></section>
</nav>
<main>
  <section aria-label="Channel header">
    <div id="search" role="combobox" aria-label="Search PRIVATE-USER-NAME" aria-expanded="false" contenteditable="true"></div>
  </section>
  <ol id="chat" aria-label="Messages in PRIVATE-DISPLAY-NAME"></ol>
  <div id="composer" role="textbox" aria-label="Message @PRIVATE-DISPLAY-NAME" aria-multiline="true" contenteditable="true"></div>
</main>
<section id="panel" aria-label="Search Results" hidden>
  <header><div id="count" role="status"></div></header>
  <ul id="results"></ul>
  <div><div><nav id="pager"></nav></div></div>
</section>
<pre id="seen">[]</pre>
<pre id="pulse">{}</pre>
<script>
const TOKEN = "PLANTED-TOKEN-0001";
const CHAT = "1100000000000000007";
const seen = [];
let moves = 0, ticks = 0, frames = 0, page = 0, total = 0, filter = "file";
const byId = (id) => document.getElementById(id);
function note(kind, data) {
  seen.push(Object.assign({ kind, t: Math.round(performance.now()) }, data));
  byId("seen").textContent = JSON.stringify(seen);
}
addEventListener("mousemove", () => moves++, true);
setInterval(() => ticks++, 100);
(function raf() { frames++; requestAnimationFrame(raf); })();
setInterval(() => {
  byId("pulse").textContent = JSON.stringify({ t: Math.round(performance.now()), ticks, frames,
    visible: document.visibilityState, focus: document.hasFocus(), webdriver: navigator.webdriver });
}, 250);

async function load(to) {
  const started = performance.now();
  const response = await fetch(`/api/v9/channels/${CHAT}/messages/search?has=${filter}&sort_by=timestamp&sort_order=desc&offset=${to * 25}`,
    { headers: { Authorization: TOKEN, "X-Super-Properties": "e30=" } });
  if (response.status === 202) {  // the chat is still being indexed: ask again, as the client does
    const wait = (await response.json()).retry_after || 1;
    note("indexing", { wait });
    return setTimeout(() => load(to), wait * 1000);
  }
  if (response.status === 401) { location.href = "/login"; return; }
  if (response.status === 403) {
    const frame = document.createElement("iframe");
    frame.src = "https://newassets.hcaptcha.com/captcha/v1/stand-in"; frame.title = "captcha";
    document.body.append(frame);
    return note("captcha", {});
  }
  if (!response.ok) return note("refused", { status: response.status });
  const body = await response.json();
  page = to; total = body.total_results;
  byId("panel").hidden = false;
  byId("count").textContent = `${total} Results`;
  const list = byId("results"); list.textContent = "";
  for (const [m] of body.messages) {
    const item = document.createElement("li");
    item.className = "searchResult_ab12cd"; item.id = `search-result-${m.id}`;
    item.innerHTML = `<h3 class="header_9f8e7d"><span class="username_55aa11"></span> <time></time></h3><div class="messageContent_c0ffee"></div>`;
    item.querySelector("span").textContent = m.author.global_name;
    item.querySelector("time").dateTime = m.timestamp; item.querySelector("time").textContent = "PRIVATE-DATE-TEXT";
    item.querySelector("div").textContent = m.content;
    for (const a of m.attachments) {
      const link = document.createElement("a");
      link.className = "originalLink_77bb22"; link.href = a.url; link.setAttribute("aria-label", a.filename);
      const img = document.createElement("img"); img.src = "/img/x.png"; img.alt = a.filename;
      link.append(img); item.append(link);
    }
    list.append(item);
  }
  const pages = Math.max(1, Math.ceil(total / 25)), pager = byId("pager"); pager.textContent = "";
  const turn = (label, target) => (e) => {
    note("click", { label, trusted: e.isTrusted, dx: e.screenX - e.clientX, dy: e.screenY - e.clientY,
      focus: document.hasFocus(), visible: document.visibilityState, webdriver: navigator.webdriver, moves,
      pointerType: e.pointerType });
    load(target);
  };
  const end = (rel, text, target, off) => {
    const b = document.createElement("button");
    b.type = "button"; b.rel = rel; b.textContent = text; b.disabled = off;
    b.setAttribute("rel", rel);
    b.addEventListener("click", turn(text, target));
    pager.append(b);
  };
  end("prev", "Previous", page - 1, page === 0);
  for (let p = 0; p < pages; p++) {
    const b = document.createElement("div");
    b.setAttribute("role", "button"); b.setAttribute("aria-label", `Page ${p + 1}`); b.tabIndex = 0;
    b.textContent = String(p + 1);
    if (p === page) b.setAttribute("aria-current", "page");
    b.addEventListener("click", turn(`Page ${p + 1}`, p));
    pager.append(b);
  }
  end("next", "Next", page + 1, page >= pages - 1);
  note("page", { page: page + 1, ms: Math.round(performance.now() - started), visible: document.visibilityState });
}

addEventListener("keydown", (e) => {
  if (e.ctrlKey && e.key.toLowerCase() === "f") { e.preventDefault(); byId("search").focus(); note("ctrl-f", { trusted: e.isTrusted }); }
  if (e.key === "Enter") {
    e.preventDefault();
    const where = document.activeElement && document.activeElement.id;
    const text = document.activeElement ? document.activeElement.textContent : "";
    if (where === "search") {
      note("search", { text });
      const asked = /^has:(file|image)$/.exec(text.replace(/\s/g, ""));
      if (asked) { filter = asked[1]; load(0); }
    }
    else if (where === "composer") { note("SENT-A-MESSAGE", { text }); document.activeElement.textContent = ""; }
    else note("enter-nowhere", { where });
  }
}, true);

// What a web client does with its login, with planted values.
document.cookie = "session=PLANTED-COOKIE-0001; path=/";
if (location.hash !== "#quiet") {
  fetch("/api/v9/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ login: "someone@example.com", password: "PLANTED-PASSWORD-0001" }) });
  const socket = new WebSocket(`ws://${location.host}/gateway`);
  socket.onopen = () => socket.send(JSON.stringify({ op: 2, d: { token: TOKEN } }));
}
for (let n = 0; n < 5; n++) {
  const item = document.createElement("li");
  item.id = `chat-messages-${CHAT}-99000000000000000${n}`;
  item.textContent = `PRIVATE-CHAT-LINE-${n}`;
  byId("chat").append(item);
}
byId("composer").focus();  // as in the real client, the message box has the focus to begin with
if (location.hash === "#searched") load(0);
</script>
</body></html>
"""

LOGIN_PAGE = b"<!doctype html><title>Stand-in sign-in</title><h1>Sign in</h1><form><input aria-label='Email'><input type='password' aria-label='Password'></form>"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status: int, kind: str, body: bytes, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        if url.path == "/gateway":
            return self.websocket()
        if url.path.startswith("/standin/"):
            return self.steer(url.path.rsplit("/", 1)[1], query)
        if url.path == "/login":
            return self.reply(200, "text/html; charset=utf-8", LOGIN_PAGE)
        if url.path.startswith("/channels/") or url.path == "/":
            return self.reply(200, "text/html; charset=utf-8", PAGE.encode())
        if url.path.startswith("/img/"):
            return self.reply(200, "image/png", PNG)
        if url.path.endswith("/messages/search"):
            return self.search(query)
        self.reply(404, "text/plain", b"not here")

    def steer(self, what: str, query: dict) -> None:
        with LOCK:
            if what == "reset":
                STATE.update(total=int(query.get("total", 60)), next=[])
            elif what == "add":
                STATE["total"] += int(query.get("n", 1))
            elif what == "next":
                STATE["next"].append({"skip": int(query.get("skip", 0)), "status": query.get("status", "429"),
                                      "retry_after": query.get("retry_after")})
            state = json.dumps({"total": STATE["total"], "next": len(STATE["next"])})
        self.reply(200, "application/json", state.encode())

    def search(self, query: dict) -> None:
        if self.headers.get("Authorization") != TOKEN:
            return self.reply(401, "application/json", b'{"message": "401: Unauthorized"}')
        ordered = None
        with LOCK:
            for entry in STATE["next"]:
                if entry["skip"] > 0:
                    entry["skip"] -= 1
                    continue
                ordered = entry
                STATE["next"].remove(entry)
                break
        if ordered is not None:
            status, wait = ordered["status"], ordered["retry_after"]
            if status == "hang":
                time.sleep(120)
                return
            body = {"message": "ordered by a test", "code": 0}
            extra = {}
            if wait is not None:
                body["retry_after"] = float(wait)
                if status == "429":
                    extra = {"Retry-After": str(wait), "X-RateLimit-Scope": "user"}
            return self.reply(int(status), "application/json", json.dumps(body).encode(), extra)
        time.sleep(0.2)  # the measured answer time of the real thing
        offset = int(query.get("offset", "0"))
        found = listed(query.get("has", "file"))
        body = {"analytics_id": "x", "doing_deep_historical_index": False, "total_results": len(found),
                "messages": [[m] for m in found[offset:offset + 25]],
                "channels": [{"id": str(CHAT), "type": 1, "flags": 0,
                              "recipients": [{"id": "200000000000000002", "username": "PRIVATE-USER-NAME",
                                              "global_name": "PRIVATE-DISPLAY-NAME"}]}]}
        self.reply(200, "application/json", json.dumps(body).encode(),
                   {"Set-Cookie": "refreshed=PLANTED-SETCOOKIE-0001; Path=/"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.reply(200, "application/json", b'{"token": "PLANTED-TOKEN-IN-LOGIN-ANSWER"}')

    def websocket(self):
        key = self.headers["Sec-WebSocket-Key"]
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept.decode())
        self.end_headers()
        try:
            while True:
                head = self.rfile.read(2)
                if len(head) < 2:
                    break
                length = head[1] & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self.rfile.read(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self.rfile.read(8))[0]
                if head[1] & 0x80:
                    self.rfile.read(4)
                self.rfile.read(length)
                if head[0] & 0x0F == 8:
                    break
        except OSError:
            pass
        self.close_connection = True


def serve(port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """The stand-in, ready to `serve_forever()`. Port 0 picks a free one (`server.server_port`)."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


def main() -> int:
    server = serve(int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT)
    print(f"Stand-in chat at http://127.0.0.1:{server.server_port}/channels/@me/{CHAT}  (Ctrl+C stops it)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
