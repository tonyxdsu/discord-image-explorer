"""One chat that reaches the library from two folders: an export folder, and the fetch folder."""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from app.importer import import_folder
from app.library import Library
from app.listing import write_listing
from app.server import describe
from tests.conftest import N_IMAGES
from tests.test_listing import CHAT, Chat, Files, page, rows
from tools.fake_export import Post, picture, write_export


def opens(library: Library) -> list[bool]:
    return [library.image_file(r["export_dir"], r["file_path"]).is_file()
            for r in rows(library, "SELECT export_dir, file_path FROM images")]


def test_a_chat_exported_and_then_fetched_is_one_chat_with_every_image_once(tmp_path, library):
    exported = write_export(tmp_path / "exports", [Post("an old one", files=[("old.png", picture((9, 9, 9)))]),
                                                    Post("in both", files=[("both.png", picture((90, 9, 9)))])],
                            channel_id=CHAT)
    files = Files()
    chat = Chat(files)
    both = chat.message([("both.png", picture((90, 9, 9)))])
    both["id"] = str(exported.message_ids[1])                       # the same message, as Discord lists it
    both["attachments"][0]["id"] = str(exported.attachment_ids[1][0])
    newer = chat.message([("new.png", picture((9, 90, 9)))], minute=2000)
    fetched = tmp_path / "data" / "chats"
    write_listing([page([both, newer])], fetched, fetch=files)

    import_folder(library, exported.json_path.parent)
    import_folder(library, fetched)
    assert library.counts()["chats"] == 1 and library.counts()["images"] == 3 and all(opens(library))
    kept = rows(library, "SELECT export_dir FROM images WHERE id = ?", exported.attachment_ids[1][0])[0]
    assert Path(kept["export_dir"]) == exported.json_path.parent   # the copy the library had first

    # Importing either folder again, in either order, breaks nothing: the old trap was that the
    # chat followed whichever folder was read last, and the other folder's images stopped opening.
    for folder in (exported.json_path.parent, fetched, exported.json_path.parent):
        import_folder(library, folder)
        assert library.counts()["images"] == 3 and all(opens(library))


def test_a_copy_that_has_gone_is_replaced_by_the_other_folders(tmp_path, library):
    exported = write_export(tmp_path / "exports", [Post("in both", files=[("both.png", picture((90, 9, 9)))])], channel_id=CHAT)
    files = Files()
    both = Chat(files).message([("both.png", picture((90, 9, 9)))])
    both["id"], both["attachments"][0]["id"] = str(exported.message_ids[0]), str(exported.attachment_ids[0][0])
    fetched = tmp_path / "data" / "chats"
    write_listing([page([both])], fetched, fetch=files)
    import_folder(library, exported.json_path.parent)
    first = rows(library, "SELECT export_dir, file_path FROM images")[0]
    library.image_file(first["export_dir"], first["file_path"]).unlink()
    import_folder(library, fetched)
    assert all(opens(library)) and Path(rows(library, "SELECT export_dir FROM images")[0]["export_dir"]) == fetched


def test_open_in_chat_uses_the_html_export_wherever_it_is_and_only_for_messages_it_holds(tmp_path, library):
    exported = write_export(tmp_path / "exports", [Post("old", files=[("old.png", picture((9, 9, 9)))])], channel_id=CHAT)
    files = Files()
    chat = Chat(files)
    old = chat.message([("old.png", picture((9, 9, 9)))])
    old["id"], old["attachments"][0]["id"] = str(exported.message_ids[0]), str(exported.attachment_ids[0][0])
    newer = chat.message([("new.png", picture((9, 90, 9)))], minute=2000)
    fetched = tmp_path / "data" / "chats"
    write_listing([page([old, newer])], fetched, fetch=files)
    exported.json_path.unlink()            # the export folder holds only the HTML page, like the user's long chat

    import_folder(library, fetched)        # the chat arrives from the fetch folder
    import_folder(library, exported.json_path.parent)   # and the page is found in the export folder, in either order
    import_folder(library, fetched)
    found = {item["name"]: item["chat_url"] for item in describe(library, [r["id"] for r in rows(library, "SELECT id FROM images")])}
    assert found["old.png"] and found["old.png"].endswith(f"#chatlog__message-container-{exported.message_ids[0]}")
    assert found["new.png"] is None        # posted after the export was made: the page has no place for it


# The tables exactly as v0.1 made them, comments and all.
V01_SCHEMA = """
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


def test_a_library_from_before_is_upgraded_in_place(tmp_path, sample):
    """Build a library the way v0.1 laid it out, then open it with this version."""
    made_now = Library(tmp_path / "now").open()
    import_folder(made_now, sample.folder)
    data = tmp_path / "data"
    shutil.copytree(made_now.dir / "thumbs", data / "thumbs")
    con = sqlite3.connect(data / "library.db")
    con.executescript(V01_SCHEMA)
    con.execute("ATTACH DATABASE ? AS now", (str(made_now.db_path),))
    with con:  # one folder per chat, no folder per image, no table of pages
        con.execute("INSERT INTO chats SELECT id, name, kind, export_dir, json_file, html_file FROM now.chats")
        con.execute("INSERT INTO messages SELECT * FROM now.messages")
        con.execute("INSERT INTO images SELECT id, message_id, chat_id, file_path, file_name, width, height, "
                    "thumb_path, embedding_row, ocr_text FROM now.images")
    con.close()

    library = Library(data).open()
    assert library.counts()["images"] == N_IMAGES and all(opens(library))
    page_of = rows(library, "SELECT dir, file, newest_message_id FROM html_exports")
    assert len(page_of) == 1 and Path(page_of[0]["dir"]) == sample.folder and page_of[0]["newest_message_id"] is None
    assert all(item["chat_url"] for item in describe(library, [r["id"] for r in rows(library, "SELECT id FROM images")]))
    import_folder(library, sample.folder)   # the next import reads how far the page goes
    assert rows(library, "SELECT newest_message_id FROM html_exports")[0]["newest_message_id"] == max(sample.export.message_ids)
    Library(data).open()                    # and opening again changes nothing
    assert library.counts()["images"] == N_IMAGES and all(opens(library))
