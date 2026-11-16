from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from app.images import thumbnail_size
from app.importer import import_folder, local_path, to_utc
from app.library import NEWEST_FIRST
from tests.conftest import IMAGE_POSTS, N_IMAGES, ODD_NAME, POSTS
from tools.fake_export import Post, picture, write_export


def rows(library, sql, *args):
    with library.db() as con:
        return con.execute(sql, args).fetchall()


def test_counts_match_the_export(library, sample):
    result = import_folder(library, sample.folder)

    export = json.loads(sample.export.json_path.read_text(encoding="utf-8"))
    assert result.chats == 1
    assert result.messages == export["messageCount"] == len(POSTS)
    assert library.counts()["messages"] == export["messageCount"]
    assert library.counts()["images"] == result.images == result.new_images == N_IMAGES
    assert result.not_downloaded == 1   # post 10
    assert result.unreadable == 1       # post 11


def test_only_listed_image_attachments_are_imported(library, sample):
    import_folder(library, sample.folder)

    expected = {sample.image_id(post, n) for post, count in IMAGE_POSTS.items() for n in range(count)}
    assert {r["id"] for r in rows(library, "SELECT id FROM images")} == expected
    # The assets folder holds more image files than that: avatars and the link preview.
    assets = Path(str(sample.export.json_path) + "_Files")
    on_disk = [p for p in assets.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp")]
    assert len(on_disk) > N_IMAGES


def test_files_and_thumbnails_exist_with_the_right_sizes(library, sample):
    import_folder(library, sample.folder)

    for r in rows(library, "SELECT i.*, c.export_dir FROM images i JOIN chats c ON c.id = i.chat_id"):
        original = library.image_file(r["export_dir"], r["file_path"])
        thumb = library.dir / r["thumb_path"]
        assert original.is_file() and thumb.is_file()
        assert "\\" not in r["file_path"] and not Path(r["file_path"]).is_absolute()
        with Image.open(thumb) as image:
            assert image.format == "WEBP"
            assert image.size == thumbnail_size(r["width"], r["height"])

    def size(post, position=0):
        r = rows(library, "SELECT width, height FROM images WHERE id = ?", sample.image_id(post, position))[0]
        return r["width"], r["height"]

    assert size(1) == (320, 180)
    assert size(3) == (200, 100)     # the GIF
    assert size(6, 1) == (300, 400)
    assert size(14) == (200, 300)    # stored sideways, recorded upright


def test_thumbnail_sizes():
    assert thumbnail_size(1920, 1080) == (853, 480)
    assert thumbnail_size(320, 180) == (320, 180)        # never enlarged
    assert thumbnail_size(1080, 2400) == (240, 533)      # tall: at least half the height wide
    assert thumbnail_size(1000, 20000) == (205, 4096)    # unless that passes the cap
    assert max(thumbnail_size(40000, 1000)) == 4096


def test_gif_thumbnail_is_its_first_frame(library, sample):
    import_folder(library, sample.folder)
    with Image.open(library.thumbs_dir / f"{sample.image_id(3)}.webp") as thumb:
        assert getattr(thumb, "n_frames", 1) == 1
        r, g, b = thumb.convert("RGB").getpixel((5, 5))
    assert b > r and b > g   # the first frame is blue; the later ones are not


def test_transparent_image_keeps_transparency_in_its_thumbnail(library, sample):
    import_folder(library, sample.folder)
    with Image.open(library.thumbs_dir / f"{sample.image_id(12)}.webp") as thumb:
        assert thumb.mode == "RGBA" and thumb.getpixel((2, 2))[3] == 0


def test_message_fields(library, sample):
    import_folder(library, sample.folder)
    ids = sample.export.message_ids
    by_id = {r["id"]: r for r in rows(library, "SELECT * FROM messages")}

    assert by_id[ids[0]]["author_name"] == "Demo User"      # nickname
    assert by_id[ids[2]]["author_name"] == "demo_friend"    # empty nickname falls back to name
    assert by_id[ids[1]]["content"] == "a png"
    assert by_id[ids[5]]["reply_to_id"] == ids[1]
    assert by_id[ids[8]]["reply_to_id"] is None             # a forward refers elsewhere; it is not a reply
    assert by_id[ids[8]]["content"] == "text of the forwarded message"
    assert all(r["chat_id"] == sample.export.channel_id for r in by_id.values())

    # Written as 2025-09-01T18:37:00-07:00, so seven hours later in UTC.
    assert by_id[ids[0]]["timestamp_utc"] == "2025-09-02T01:37:00.000Z"
    stamps = [by_id[i]["timestamp_utc"] for i in ids]
    assert stamps == sorted(stamps) and all(len(s) == 24 and s.endswith("Z") for s in stamps)


def test_forwarded_image_belongs_to_the_forwarding_message(library, sample):
    import_folder(library, sample.folder)
    r = rows(library, "SELECT message_id, file_name FROM images WHERE id = ?", sample.image_id(8))[0]
    assert r["message_id"] == sample.export.message_ids[8] and r["file_name"] == "forwarded.png"


def test_odd_file_names_survive(library, sample):
    import_folder(library, sample.folder)
    r = rows(library, "SELECT i.file_name, i.file_path, c.export_dir FROM images i JOIN chats c ON c.id = i.chat_id"
                      " WHERE i.id = ?", sample.image_id(6))[0]
    assert r["file_name"] == ODD_NAME
    assert library.image_file(r["export_dir"], r["file_path"]).is_file()


def test_chat_row_and_html_export(library, sample):
    import_folder(library, sample.folder)
    chat = rows(library, "SELECT * FROM chats")[0]
    assert chat["id"] == sample.export.channel_id and chat["kind"] == "DirectTextChat"
    assert Path(chat["export_dir"]) == sample.folder
    assert chat["json_file"] == sample.export.json_path.name
    assert chat["html_file"] == sample.export.html_path.name


def test_chat_without_html_export(library, tmp_path):
    folder = tmp_path / "plain"
    write_export(folder, POSTS[:3], with_html=False)
    import_folder(library, folder)
    assert rows(library, "SELECT html_file FROM chats")[0]["html_file"] is None


def test_newest_first_order(library, sample):
    import_folder(library, sample.folder)
    listed = [r["id"] for r in rows(
        library, f"SELECT i.id FROM images i JOIN messages m ON m.id = i.message_id ORDER BY {NEWEST_FIRST}")]
    posts_newest_first = sorted(IMAGE_POSTS, reverse=True)
    assert listed == [sample.image_id(p, n) for p in posts_newest_first for n in range(IMAGE_POSTS[p])]


def test_second_import_adds_nothing_and_keeps_the_index(library, sample):
    import_folder(library, sample.folder)
    with library.db() as con:
        con.execute("UPDATE images SET embedding_row = 3, ocr_text = 'kept' WHERE id = ?", (sample.image_id(1),))
    before = [tuple(r) for r in rows(library, "SELECT * FROM images ORDER BY id")]
    counts = library.counts()
    stamps = {p.name: p.stat().st_mtime_ns for p in library.thumbs_dir.iterdir()}

    again = import_folder(library, sample.folder)

    assert again.new_messages == 0 and again.new_images == 0 and again.images == N_IMAGES
    assert library.counts() == counts
    assert [tuple(r) for r in rows(library, "SELECT * FROM images ORDER BY id")] == before
    assert {p.name: p.stat().st_mtime_ns for p in library.thumbs_dir.iterdir()} == stamps   # nothing rewritten


def test_missing_thumbnail_is_made_again(library, sample):
    import_folder(library, sample.folder)
    thumb = library.thumbs_dir / f"{sample.image_id(2)}.webp"
    thumb.unlink()
    import_folder(library, sample.folder)
    assert thumb.is_file()


def test_thumbnails_are_rebuilt_only_on_request(library, sample, monkeypatch):
    import_folder(library, sample.folder)
    thumb = library.thumbs_dir / f"{sample.image_id(2)}.webp"   # 640x360 original
    monkeypatch.setattr("app.images.THUMB_HEIGHT", 90)

    import_folder(library, sample.folder)
    with Image.open(thumb) as image:
        assert image.size == (640, 360)   # kept

    again = import_folder(library, sample.folder, rebuild_thumbnails=True)
    with Image.open(thumb) as image:
        assert image.size == (160, 90)
    assert again.new_images == 0 and library.counts()["images"] == N_IMAGES


def test_other_json_files_are_ignored(library, sample):
    (sample.folder / "settings.json").write_text('{"theme": "dark"}', encoding="utf-8")
    (sample.folder / "broken.json").write_text("{not json", encoding="utf-8")
    result = import_folder(library, sample.folder)
    assert result.chats == 1 and result.not_exports == 2


def test_report_lines_name_no_one(library, sample):
    lines = []
    import_folder(library, sample.folder, report=lines.append)
    text = "\n".join(lines)
    assert str(sample.export.channel_id) in text
    for private in ("demo_friend", "Demo User", "a png", "shot.png"):
        assert private not in text


@pytest.mark.parametrize("original_first", [True, False])
def test_a_forward_never_takes_an_image_from_its_original(library, tmp_path, original_first):
    """The same attachment id in two chats: once as the original, once inside a forward."""
    shot = ("shot.png", picture((200, 40, 40)))
    original = write_export(tmp_path / "a", [Post("original", files=[shot])], channel_id=1100000000000000001)
    forward = write_export(tmp_path / "b", [Post("", forwarded=True, files=[shot])], channel_id=1100000000000000002,
                           channel_name="someone_else", start=datetime(2025, 9, 5, 12, 0))
    image_id = original.attachment_ids[0][0]
    data = json.loads(forward.json_path.read_text(encoding="utf-8"))
    data["messages"][0]["forwardedMessage"]["attachments"][0]["id"] = str(image_id)
    forward.json_path.write_text(json.dumps(data), encoding="utf-8")

    order = [original, forward] if original_first else [forward, original]
    for _ in range(2):   # the second pass is a re-import
        for export in order:
            import_folder(library, export.json_path.parent)

    found = rows(library, "SELECT message_id, chat_id FROM images WHERE id = ?", image_id)
    assert len(found) == 1 and library.counts()["images"] == 1
    assert (found[0]["message_id"], found[0]["chat_id"]) == (original.message_ids[0], original.channel_id)


@pytest.mark.parametrize("written, expected", [
    ("2025-06-14T21:03:44.5-07:00", "2025-06-15T04:03:44.500Z"),
    ("2025-06-14T21:03:44.12-07:00", "2025-06-15T04:03:44.120Z"),
    ("2025-06-14T21:03:44.123-07:00", "2025-06-15T04:03:44.123Z"),
    ("2025-06-14T21:03:44.1234567-07:00", "2025-06-15T04:03:44.123Z"),
    ("2025-12-31T23:59:59-08:00", "2026-01-01T07:59:59.000Z"),
    ("2025-06-14T21:03:44.5+00:00", "2025-06-14T21:03:44.500Z"),
    ("2025-06-14T21:03:44.5Z", "2025-06-14T21:03:44.500Z"),
])
def test_to_utc(written, expected):
    assert to_utc(written) == expected


def test_local_path(tmp_path):
    assert local_path(tmp_path, r"chat.json_Files\a b [1]-0123456789ABCDEF.png") == \
        tmp_path / "chat.json_Files" / "a b [1]-0123456789ABCDEF.png"
    assert local_path(tmp_path, "https://cdn.discordapp.com/attachments/1/2/a.png?ex=1") is None
    elsewhere = tmp_path.parent / "assets" / "a.png"
    assert local_path(tmp_path, str(elsewhere)) == elsewhere
