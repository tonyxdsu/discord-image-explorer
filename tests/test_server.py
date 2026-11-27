"""The server's endpoints, through FastAPI's test client, on the generated sample export."""
from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.search import Searcher
from app.server import create_app
from tests.conftest import N_IMAGES, ODD_NAME
from tests.fakes import FakeTextEmbedder

HOST = "http://127.0.0.1"


@pytest.fixture
def client(indexed, sample):
    searcher = Searcher(indexed, FakeTextEmbedder(indexed, {"the sticker": sample.image_id(4)}))
    searcher.load_model()
    return TestClient(create_app(indexed, searcher, load_model=False), base_url=HOST)


@pytest.fixture
def loading(indexed):
    """The app in its first seconds: the model has not loaded yet."""
    searcher = Searcher(indexed, FakeTextEmbedder(indexed))
    return TestClient(create_app(indexed, searcher, load_model=False), base_url=HOST)


def test_page_and_its_files(client):
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    assert '<script src="/static/app.js"' in page.text and "<script>" not in page.text   # nothing inline

    assert client.get("/static/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/static/app.css").headers["content-type"].startswith("text/css")
    for missing in ("/static/nothing.js", "/static/..%2Fserver.py", "/static/..%5Cserver.py", "/static/C:app.js"):
        assert client.get(missing).status_code == 404


def test_status(client, loading):
    assert client.get("/api/status").json() == {
        "version": "0.1.0", "images": N_IMAGES, "embedded": N_IMAGES, "model": "ready", "error": None}
    assert loading.get("/api/status").json()["model"] == "loading"


def test_timeline(client, sample):
    answer = client.get("/api/images")
    body = answer.json()

    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    assert body["total"] == N_IMAGES and len(body["images"]) == N_IMAGES and body["query"] == ""
    newest = body["images"][0]
    assert newest == {
        "id": str(sample.image_id(14)), "width": 200, "height": 300, "name": "phone.jpg", "animated": False,
        "thumb": f"/thumb/{sample.image_id(14)}?s=480",
        "author": "Demo User", "time": newest["time"], "text": "sideways photo", "chat": "demo_friend",
        "chat_url": f"/export/{sample.export.channel_id}/{quote(sample.export.html_path.name)}"
                    f"#chatlog__message-container-{sample.export.message_ids[14]}"}
    times = [image["time"] for image in body["images"]]
    assert times == sorted(times, reverse=True)
    assert next(i for i in body["images"] if i["id"] == str(sample.image_id(3)))["animated"] is True


def test_paging(client):
    everything = [i["id"] for i in client.get("/api/images?limit=200").json()["images"]]
    page = client.get("/api/images?offset=4&limit=3").json()
    assert [i["id"] for i in page["images"]] == everything[4:7] and page["total"] == N_IMAGES
    assert client.get(f"/api/images?offset={N_IMAGES}").json()["images"] == []
    for bad in ("limit=0", "limit=201", "offset=-1", "limit=many"):
        assert client.get(f"/api/images?{bad}").status_code == 422


def test_search(client, sample):
    body = client.get("/api/images", params={"q": "  the sticker "}).json()
    assert body["query"] == "the sticker" and body["total"] == N_IMAGES
    assert body["images"][0]["id"] == str(sample.image_id(4))
    assert len({i["id"] for i in body["images"]}) == N_IMAGES


def test_while_the_model_loads_the_timeline_answers_and_search_says_wait(loading):
    assert loading.get("/api/images").json()["total"] == N_IMAGES
    waiting = loading.get("/api/images?q=anything")
    assert waiting.status_code == 202 and waiting.json()["model"] == "loading" and "images" not in waiting.json()


def test_a_model_that_failed_to_load_is_reported(indexed):
    searcher = Searcher(indexed, FakeTextEmbedder(indexed, fail=True))
    searcher.load_model()
    client = TestClient(create_app(indexed, searcher, load_model=False), base_url=HOST)

    assert client.get("/api/images").json()["total"] == N_IMAGES
    refused = client.get("/api/images?q=anything")
    assert refused.status_code == 503 and refused.json()["model"] == "failed"
    status = client.get("/api/status").json()
    assert status["model"] == "failed" and "no weights" in status["error"]


def test_thumbnail(client, sample):
    thumb = client.get(client.get("/api/images?limit=200").json()["images"][-1]["thumb"])   # post 1, the oldest
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/webp"
    assert thumb.content[:4] == b"RIFF" and thumb.content[8:12] == b"WEBP"
    assert "immutable" in thumb.headers["cache-control"] and "max-age=31536000" in thumb.headers["cache-control"]
    assert thumb.headers["cross-origin-resource-policy"] == "same-origin"
    assert client.get("/thumb/12345").status_code == 404
    assert client.get("/thumb/abc").status_code == 422


def test_original_image(client, sample):
    kinds = {1: "image/png", 2: "image/jpeg", 3: "image/gif", 4: "image/webp"}
    for post, kind in kinds.items():
        image = client.get(f"/image/{sample.image_id(post)}")
        assert image.status_code == 200 and image.headers["content-type"] == kind
    odd = client.get(f"/image/{sample.image_id(6)}")   # its name has spaces, brackets and an accent
    assert odd.status_code == 200 and odd.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/image/12345").status_code == 404


def test_chat_export_is_served_sandboxed(client, sample):
    chat = sample.export.channel_id
    page = client.get(f"/export/{chat}/{quote(sample.export.html_path.name)}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert f"chatlog__message-container-{sample.export.message_ids[1]}" in page.text
    assert page.headers["content-security-policy"].startswith("sandbox")
    assert "cross-origin-resource-policy" not in page.headers
    # The page is the export as written, followed by the helper that scrolls to the message.
    original = sample.export.html_path.read_text(encoding="utf-8")
    assert page.text.startswith(original) and page.text[len(original):].strip().startswith("<script>")
    assert "scrollIntoView" in page.text[len(original):] and "scrollIntoView" not in original
    assert sample.export.html_path.read_text(encoding="utf-8") == original

    # The page's own relative links lead into the assets folder, with odd names URL-encoded.
    assets = sample.export.json_path.name + "_Files"
    saved = next(p.name for p in (sample.folder / assets).iterdir() if p.name.startswith(ODD_NAME[:-4]))
    assert quote(f"{assets}/{saved}") in page.text
    asset = client.get(f"/export/{chat}/{quote(assets + '/' + saved)}")
    assert asset.status_code == 200 and asset.headers["content-type"] == "image/png"
    font = client.get(f"/export/{chat}/{quote(assets)}/" + quote(next(
        p.name for p in (sample.folder / assets).iterdir() if p.suffix == ".woff")))
    assert font.headers["access-control-allow-origin"] == "*"


def test_export_route_cannot_leave_the_export_folder(client, sample, indexed):
    chat = sample.export.channel_id
    (sample.folder.parent / "secret.txt").write_text("outside the export folder", encoding="utf-8")
    outside = [
        "%2e%2e/secret.txt", "..%2Fsecret.txt", "..%5Csecret.txt", "%2e%2e%5csecret.txt",
        "x/%2e%2e/%2e%2e/secret.txt", "%2e%2e/data/library.db",
        quote(str(indexed.db_path)), quote(str(indexed.db_path).replace("\\", "/")),
        "C:/Windows/win.ini", "C:%5CWindows%5Cwin.ini", "%2F%2Flocalhost/c$/Windows/win.ini",
        "", "nothing-here.html", ".", "%2e%2e",
    ]
    for path in outside:
        answer = client.get(f"/export/{chat}/{path}")
        assert answer.status_code == 404, path
        assert b"outside the export folder" not in answer.content
    assert client.get(f"/export/999/{quote(sample.export.html_path.name)}").status_code == 404


def test_mark_appends_to_the_search_log(client, sample, indexed):
    image_id = sample.image_id(4)
    first = client.post("/api/mark", json={"query": "the sticker", "image_id": str(image_id), "rank": 1})
    client.post("/api/mark", json={"query": "caf\u00e9 raid", "image_id": str(sample.image_id(6)), "rank": 12})

    assert first.status_code == 200 and first.json() == {"ok": True}
    lines = [json.loads(line) for line in indexed.search_log_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert set(lines[0]) == {"time", "query", "image_id", "rank"}
    assert (lines[0]["query"], lines[0]["image_id"], lines[0]["rank"]) == ("the sticker", str(image_id), 1)
    assert lines[0]["time"].endswith("+00:00") and lines[1]["query"] == "caf\u00e9 raid" and lines[1]["rank"] == 12


def test_mark_rejects_what_it_cannot_log(client, sample, indexed):
    good = {"query": "q", "image_id": str(sample.image_id(4)), "rank": 1}
    assert client.post("/api/mark", json={**good, "image_id": "12345"}).status_code == 404
    assert client.post("/api/mark", json={**good, "rank": 0}).status_code == 422
    assert client.post("/api/mark", json={**good, "query": ""}).status_code == 422
    # A form posted by some other web page arrives as text, not JSON, and must not be accepted.
    as_text = client.post("/api/mark", content=json.dumps(good), headers={"Content-Type": "text/plain"})
    assert as_text.status_code == 422
    assert not indexed.search_log_path.exists()


def test_requests_for_any_other_host_name_are_refused(client):
    assert client.get("/api/images", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/api/images", headers={"Host": "evil.example:42871"}).status_code == 400
    assert client.get("/api/images", headers={"Host": "localhost:42871"}).status_code == 200
    assert client.get("/api/images", headers={"Host": "127.0.0.1:42871"}).status_code == 200


# --- the chat filter ---

def test_chats_are_listed_most_recently_active_first_and_narrow_the_images(client, indexed, sample, tmp_path):
    from datetime import datetime

    from app.importer import import_folder
    from app.indexer import index_library
    from tests.fakes import FakeEmbedder, FakeOcr
    from tools.fake_export import Post, picture, write_export

    other = 1100000000000000002
    write_export(tmp_path / "other", [Post("one", files=[("a.png", picture((5, 5, 200)))])],
                 channel_id=other, channel_name="someone_else", start=datetime(2026, 1, 1, 12, 0))
    import_folder(indexed, tmp_path / "other")
    index_library(indexed, embedder=FakeEmbedder(), ocr=FakeOcr())

    chats = client.get("/api/chats").json()["chats"]
    assert [(chat["id"], chat["images"]) for chat in chats] == [(str(other), 1), (str(sample.export.channel_id), N_IMAGES)]
    assert (chats[0]["name"], chats[0]["channel"], chats[0]["server"]) == ("someone_else", "someone_else", None)
    assert client.get("/api/images").json()["total"] == N_IMAGES + 1
    narrowed = client.get(f"/api/images?chat={other}").json()
    assert narrowed["total"] == 1 and narrowed["images"][0]["chat"] == "someone_else"
    assert client.get(f"/api/images?q=the+sticker&chat={sample.export.channel_id}").json()["total"] == N_IMAGES
    assert client.get("/api/images?chat=someone").status_code == 422

    with indexed.db() as con:   # a server channel is named with its server
        con.execute("UPDATE chats SET server = 'A Server' WHERE id = ?", (other,))
    listed = client.get("/api/chats").json()["chats"][0]
    assert (listed["name"], listed["channel"], listed["server"]) == ("A Server / someone_else", "someone_else", "A Server")
    assert client.get(f"/api/images?chat={other}").json()["images"][0]["chat"] == "A Server / someone_else"
