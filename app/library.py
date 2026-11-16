"""The data directory: the database, the embeddings file, thumbnails and logs.

Everything the app writes lives in this one folder, which sits outside the repo. Nothing in here
is ever sent anywhere.
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DATA_DIR_ENV = "DISCORD_IMAGE_EXPLORER_DATA"

# Ids are Discord's own (64-bit snowflakes), so importing the same export twice lands on the
# same rows. They are integers here and strings in anything sent to the page, because
# JavaScript numbers cannot hold 64 bits.
SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id          INTEGER PRIMARY KEY,   -- Discord channel id
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,         -- the exporter's channel type, e.g. DirectTextChat
    export_dir  TEXT NOT NULL,         -- folder that holds the export files
    json_file   TEXT NOT NULL,         -- file name inside export_dir
    html_file   TEXT                   -- file name inside export_dir; NULL without an HTML export
);
CREATE TABLE IF NOT EXISTS messages (
    id            INTEGER PRIMARY KEY, -- Discord message id
    chat_id       INTEGER NOT NULL REFERENCES chats(id),
    author_id     INTEGER NOT NULL,
    author_name   TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,       -- always 2026-11-15T07:13:02.123Z, so text order is time order
    content       TEXT NOT NULL,
    reply_to_id   INTEGER
);
CREATE TABLE IF NOT EXISTS images (
    id            INTEGER PRIMARY KEY, -- Discord attachment id
    message_id    INTEGER NOT NULL REFERENCES messages(id),
    chat_id       INTEGER NOT NULL REFERENCES chats(id),
    file_path     TEXT NOT NULL,       -- relative to the chat's export_dir, with forward slashes
    file_name     TEXT NOT NULL,       -- the name it was posted under
    width         INTEGER NOT NULL,
    height        INTEGER NOT NULL,
    thumb_path    TEXT NOT NULL,       -- relative to the data directory
    embedding_row INTEGER,             -- row in embeddings.npy; NULL until embedded
    ocr_text      TEXT                 -- text read from the image; NULL until read, '' if none
);
CREATE INDEX IF NOT EXISTS messages_by_time ON messages(timestamp_utc);
CREATE INDEX IF NOT EXISTS images_by_message ON images(message_id);
"""

# Newest first. Images of one message keep the order they were posted in.
NEWEST_FIRST = "m.timestamp_utc DESC, i.message_id DESC, i.id ASC"


def default_data_dir() -> Path:
    """The folder named by DISCORD_IMAGE_EXPLORER_DATA, else one under %LOCALAPPDATA%."""
    named = os.environ.get(DATA_DIR_ENV)
    if named:
        return Path(named)
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / "DiscordImageExplorer"


class Library:
    """Paths inside one data directory, and connections to its database."""

    def __init__(self, data_dir: str | os.PathLike | None = None):
        self.dir = Path(data_dir) if data_dir else default_data_dir()
        self.db_path = self.dir / "library.db"
        self.embeddings_path = self.dir / "embeddings.npy"
        self.thumbs_dir = self.dir / "thumbs"
        self.search_log_path = self.dir / "search_log.jsonl"
        self.log_path = self.dir / "app.log"

    def open(self) -> "Library":
        """Create the folder and the tables if they are missing. Safe to call every start."""
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        with self.db() as con:
            # Write-ahead logging lets the app keep reading while an index run writes.
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(SCHEMA)
        return self

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        """A connection for one transaction: committed on success, rolled back on an error,
        closed either way. Connections are cheap, so nothing shares one across threads."""
        con = sqlite3.connect(self.db_path, timeout=30)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("PRAGMA synchronous = NORMAL")
            with con:
                yield con
        finally:
            con.close()

    @staticmethod
    def image_file(export_dir: str, file_path: str) -> Path:
        """Where an image's original file is. `file_path` is relative to the export folder,
        or absolute when the export kept its assets somewhere else."""
        return Path(export_dir) / file_path

    def load_embeddings(self):
        """embeddings.npy as stored: a float16 array [rows, dim]. None if missing or unreadable."""
        import numpy as np
        try:
            rows = np.load(self.embeddings_path)
        except (OSError, ValueError):
            return None
        return rows if rows.ndim == 2 else None

    def save_embeddings(self, rows) -> None:
        """Replace embeddings.npy in one step: a reader sees the old file or the new one, whole."""
        import numpy as np
        partial = self.embeddings_path.with_name(self.embeddings_path.name + ".part")
        with open(partial, "wb") as file:
            np.save(file, rows)
            file.flush()
            os.fsync(file.fileno())
        for attempt in range(20):  # Windows refuses while another process is reading the file
            try:
                os.replace(partial, self.embeddings_path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.1)

    def counts(self) -> dict[str, int]:
        with self.db() as con:
            row = con.execute(
                "SELECT (SELECT COUNT(*) FROM chats), (SELECT COUNT(*) FROM messages), COUNT(*),"
                " COUNT(embedding_row), COUNT(ocr_text) FROM images").fetchone()
        return dict(zip(("chats", "messages", "images", "embedded", "ocr_done"), row))
