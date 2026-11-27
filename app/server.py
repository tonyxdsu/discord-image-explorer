"""The local web server: the page, its data, thumbnails, original images and chat exports.

It listens on 127.0.0.1 only, and answers only requests addressed to 127.0.0.1 or localhost,
so neither another machine nor a web page that points its own domain at 127.0.0.1 can read
the library. Nothing here writes to the library except /api/mark, which appends to the
search log.
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import APP_NAME, __version__
from .images import THUMB_HEIGHT
from .library import Library
from .search import ModelNotReady, Searcher

log = logging.getLogger(__name__)

WEB = Path(__file__).resolve().parent / "web"

# Stated here because Windows takes file types from the registry, where other programs have
# been known to re-register .js as plain text, which browsers then refuse to run.
MEDIA_TYPES = {
    ".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".json": "application/json",
    ".txt": "text/plain", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav",
}

NO_CACHE = {"Cache-Control": "no-cache"}
# A Discord attachment never changes, so its thumbnail and file can be cached for good.
CACHE_FOREVER = {"Cache-Control": "private, max-age=31536000, immutable"}

# The page loads only its own files and runs no inline script. Message text is shown as text.
PAGE_POLICY = ("default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
               "form-action 'none'; frame-ancestors 'none'")
# A chat export is a document from outside the app, written from other people's messages. The
# sandbox gives it an origin of its own, so no script in it can read the library through this
# server: it can show itself and nothing more.
EXPORT_POLICY = "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox"

DETAILS = """
SELECT i.id, i.width, i.height, i.file_name, i.message_id, i.chat_id,
       m.author_name, m.timestamp_utc, m.content, c.name AS chat_name, c.server,
       h.file AS html_file, h.newest_message_id
FROM images i JOIN messages m ON m.id = i.message_id JOIN chats c ON c.id = i.chat_id
     LEFT JOIN html_exports h ON h.chat_id = i.chat_id
WHERE i.id IN ({marks})
"""


class Mark(BaseModel):
    """The developer's "this is the one I wanted": a search, and where the wanted image ranked."""
    query: str = Field(min_length=1, max_length=1000)
    image_id: int
    rank: int = Field(ge=1)  # 1 is the first result


def create_app(library: Library, searcher: Searcher | None = None, load_model: bool = True) -> FastAPI:
    searcher = searcher or Searcher(library)
    log_lock = threading.Lock()
    page_files = {path.name for path in WEB.iterdir() if path.is_file()}  # the only names /static/ serves

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # The model takes seconds to load. Meanwhile the timeline, which needs none, is served.
        if load_model:
            threading.Thread(target=searcher.load_model, name="model", daemon=True).start()
        yield

    app = FastAPI(title=APP_NAME, version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(_Headers)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)

    @app.get("/")
    def page():
        return FileResponse(WEB / "index.html", media_type="text/html", headers=NO_CACHE)

    @app.get("/static/{name}")
    def static(name: str):
        if name not in page_files:
            raise HTTPException(404)
        return FileResponse(WEB / name, media_type=media_type(WEB / name), headers=NO_CACHE)

    @app.get("/api/status")
    def status():
        counts = library.counts()
        return {"version": __version__, "images": counts["images"], "embedded": counts["embedded"],
                "model": searcher.state, "error": searcher.error}

    @app.get("/api/chats")
    def chats():
        """The chats that hold images, the most recently active first, for the sidebar. `name` is
        how the page names a chat everywhere else; `channel` and `server` are its two parts."""
        with library.db() as con:
            found = con.execute(
                "SELECT c.id, c.name, c.server, COUNT(i.id) AS images, MAX(m.timestamp_utc) AS newest FROM chats c"
                " JOIN images i ON i.chat_id = c.id JOIN messages m ON m.id = i.message_id"
                " GROUP BY c.id ORDER BY newest DESC, c.id").fetchall()
        return {"chats": [{"id": str(row["id"]), "name": chat_name(row), "channel": row["name"],
                           "server": row["server"], "images": row["images"]} for row in found]}

    @app.get("/api/images")
    def images(q: str = "", offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=200), chat: str = ""):
        """One page of the library: newest first, or best match first when `q` is given.
        `chat` narrows both to one chat; ids travel as strings."""
        started = time.perf_counter()
        if chat and not chat.isdigit():
            raise HTTPException(422, "chat must be a chat's id")
        try:
            ids, total = searcher.search(q, offset, limit, int(chat) if chat else None)
        except ModelNotReady as not_ready:
            # While the model loads, 202: accepted, and the page asks again once it is ready.
            # 503 only when the model failed to load.
            return JSONResponse({"detail": str(not_ready), "model": searcher.state},
                                status_code=503 if searcher.state == "failed" else 202)
        found = describe(library, ids)
        return JSONResponse({"query": q.strip(), "offset": offset, "total": total, "images": found,
                             "ms": round(1000 * (time.perf_counter() - started), 1)})

    @app.get("/thumb/{image_id}")
    def thumb(image_id: int):
        with library.db() as con:
            row = con.execute("SELECT thumb_path FROM images WHERE id = ?", (image_id,)).fetchone()
        path = library.dir / row["thumb_path"] if row else None
        if path is None or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/webp", headers=CACHE_FOREVER)

    @app.get("/image/{image_id}")
    def image(image_id: int):
        with library.db() as con:
            row = con.execute("SELECT file_path, export_dir FROM images WHERE id = ?", (image_id,)).fetchone()
        path = Library.image_file(row["export_dir"], row["file_path"]) if row else None
        if path is None or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type=media_type(path), headers=CACHE_FOREVER)

    @app.get("/export/{chat_id}/{path:path}")
    def export(chat_id: int, path: str):
        """A file of a chat's export, for "Open in chat". Read-only, and confined to the folder
        the export is in: a path that leads anywhere else is answered as not found."""
        with library.db() as con:
            row = con.execute("SELECT dir FROM html_exports WHERE chat_id = ?", (chat_id,)).fetchone()
        if row is None:
            raise HTTPException(404)
        try:
            root = Path(row["dir"]).resolve()
            target = (root / path).resolve()
        except (OSError, ValueError):
            raise HTTPException(404)
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(404)
        if target.suffix.lower() == ".html":
            return export_page(target)
        return FileResponse(target, media_type=media_type(target), headers=NO_CACHE)

    @app.post("/api/mark")
    def mark(entry: Mark):
        with library.db() as con:
            if con.execute("SELECT 1 FROM images WHERE id = ?", (entry.image_id,)).fetchone() is None:
                raise HTTPException(404)
        line = json.dumps({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "query": entry.query, "image_id": str(entry.image_id), "rank": entry.rank},
                          ensure_ascii=False)
        with log_lock, open(library.search_log_path, "a", encoding="utf-8") as file:
            file.write(line + "\n")
        return {"ok": True}

    return app


def export_page(path: Path) -> StreamingResponse:
    """An export's HTML page with web/chat.js appended, which brings the linked message into
    view (the exporter's page alone stops well short of it). The file itself is not changed."""
    helper = b"\n<script>\n" + (WEB / "chat.js").read_bytes() + b"</script>\n"

    def body():
        with open(path, "rb") as file:
            while chunk := file.read(1 << 16):
                yield chunk
        yield helper

    return StreamingResponse(body(), media_type="text/html", headers=NO_CACHE)


def chat_name(row) -> str:
    """A chat as the page names it. A server channel carries its server's name: `server / channel`."""
    return f"{row['server']} / {row['name']}" if row["server"] else row["name"]


def describe(library: Library, ids: list[int]) -> list[dict]:
    """What the page shows for each image, in the order given. Ids travel as strings because
    JavaScript numbers cannot hold a 64-bit id."""
    if not ids:
        return []
    with library.db() as con:
        rows = {row["id"]: row for row in con.execute(DETAILS.format(marks=",".join("?" * len(ids))), ids)}
    described = []
    for image_id in ids:
        row = rows.get(image_id)
        if row is None:  # deleted between ranking and now
            continue
        chat_url = None
        # The page is offered for the messages it holds: an image fetched since the export has no place in it.
        if row["html_file"] and (row["newest_message_id"] is None or row["message_id"] <= row["newest_message_id"]):
            # File names contain spaces, brackets and non-ASCII letters, so they are URL-encoded.
            chat_url = (f"/export/{row['chat_id']}/{quote(row['html_file'])}"
                        f"#chatlog__message-container-{row['message_id']}")
        described.append({
            "id": str(row["id"]), "width": row["width"], "height": row["height"], "name": row["file_name"],
            # Thumbnails are cached for good, so their address changes when their size does.
            "thumb": f"/thumb/{row['id']}?s={THUMB_HEIGHT}",
            "animated": row["file_name"].lower().endswith(".gif"),
            "author": row["author_name"], "time": row["timestamp_utc"], "text": row["content"],
            "chat": chat_name({"server": row["server"], "name": row["chat_name"]}), "chat_url": chat_url})
    return described


def media_type(path: Path) -> str:
    return MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")


class _Headers:
    """Adds the security headers every response carries."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        is_export = scope["path"].startswith("/export/")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                if is_export:
                    headers["Content-Security-Policy"] = EXPORT_POLICY
                    if scope["path"].lower().endswith((".woff", ".woff2", ".ttf", ".otf")):
                        # A sandboxed page may load fonts only with this permission. Fonts are
                        # the exporter's own files, not chat content.
                        headers["Access-Control-Allow-Origin"] = "*"
                else:
                    headers["Content-Security-Policy"] = PAGE_POLICY
                    # No other site may embed the library's images or data.
                    headers["Cross-Origin-Resource-Policy"] = "same-origin"
                    if scope["path"].startswith("/api/"):
                        headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class LocalServer:
    """uvicorn on 127.0.0.1: on the preferred port if it is free, else on any free port."""

    def __init__(self, app: FastAPI, preferred_port: int):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.socket.bind(("127.0.0.1", preferred_port))
        except OSError:
            self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        # log_config=None: uvicorn logs through the app's own logging setup, and writes no
        # access log, whose lines would contain search queries.
        self.server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_config=None, access_log=False,
            timeout_graceful_shutdown=2))
        self.thread: threading.Thread | None = None

    def run(self) -> None:
        """Serve until Ctrl+C."""
        self.server.run(sockets=[self.socket])

    def start(self) -> None:
        """Serve on a background thread, returning once requests are being answered."""
        self.thread = threading.Thread(target=self.run, name="server", daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the local server did not start")
            time.sleep(0.01)

    def stop(self) -> None:
        self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=5)
