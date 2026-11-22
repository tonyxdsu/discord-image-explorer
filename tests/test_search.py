"""Search's own logic, with stand-in models. The real recipe is checked in test_recipe.py."""
from __future__ import annotations

import pytest

from app.importer import import_folder
from app.indexer import index_library
from app.library import NEWEST_FIRST, Library
from app.search import ModelNotReady, Searcher
from tests.conftest import N_IMAGES
from tests.fakes import FakeEmbedder, FakeOcr, FakeTextEmbedder
from tools.fake_export import Post, picture, write_export


def newest_first(library: Library) -> list[int]:
    with library.db() as con:
        return [r[0] for r in con.execute(
            f"SELECT i.id FROM images i JOIN messages m ON m.id = i.message_id ORDER BY {NEWEST_FIRST}")]


def ready(library: Library, means=None) -> Searcher:
    searcher = Searcher(library, FakeTextEmbedder(library, means))
    searcher.load_model()
    assert searcher.state == "ready"
    return searcher


def set_text(library: Library, image_id: int, text: str) -> None:
    with library.db() as con:
        con.execute("UPDATE images SET ocr_text = ? WHERE id = ?", (text, image_id))


def test_empty_query_is_newest_first_and_needs_no_model(indexed):
    embedder = FakeTextEmbedder(indexed)
    searcher = Searcher(indexed, embedder)   # load_model is never called

    ids, total = searcher.search("", 0, 100)
    assert ids == newest_first(indexed) and total == N_IMAGES
    assert searcher.search("   ", 0, 100)[0] == ids            # blanks are an empty query
    assert searcher.search("", 3, 4) == (ids[3:7], N_IMAGES)
    assert searcher.search("", 100, 10) == ([], N_IMAGES)
    assert not embedder.loaded and searcher.state == "loading"


def test_query_before_the_model_is_ready_is_refused(indexed):
    with pytest.raises(ModelNotReady):
        Searcher(indexed, FakeTextEmbedder(indexed)).search("anything")


def test_a_query_returns_every_image_once_best_first(indexed, sample):
    wanted = sample.image_id(4)
    searcher = ready(indexed, {"the sticker": wanted})

    ids, total = searcher.search("the sticker", 0, 1000)

    assert total == N_IMAGES and sorted(ids) == sorted(newest_first(indexed))
    assert ids[0] == wanted


def test_pages_join_into_the_full_ranking(indexed, sample):
    searcher = ready(indexed, {"q": sample.image_id(1)})
    full, total = searcher.search("q", 0, 1000)
    pages = [i for offset in range(0, total, 3) for i in searcher.search("q", offset, 3)[0]]
    assert pages == full


def test_text_in_an_image_lifts_it_above_the_best_looking_match(indexed, sample):
    looks_right, has_the_words = sample.image_id(1), sample.image_id(13)
    set_text(indexed, has_the_words, "Heroic: Jin'rokh the Breaker \nGuild Challenge")
    searcher = ready(indexed, {"jin'rokh the breaker": looks_right, "jin'rokh destroyer of worlds": looks_right})

    assert searcher.search("jin'rokh the breaker", 0, 2)[0] == [has_the_words, looks_right]
    # Half of the query's words are not enough: OCR stays silent, and the embedding decides.
    assert searcher.search("jin'rokh destroyer of worlds", 0, 1)[0] == [looks_right]


def test_images_not_embedded_yet_are_listed_last(indexed, sample, tmp_path):
    more = tmp_path / "more"
    extra = write_export(more, [Post("later", files=[("new.png", picture((9, 99, 199)))]),
                                Post("later still", files=[("newer.png", picture((99, 9, 199)))])],
                         channel_id=1100000000000000009, start=sample_start_after())
    import_folder(indexed, more)   # imported, but not indexed
    searcher = ready(indexed, {"q": sample.image_id(1)})

    ids, total = searcher.search("q", 0, 1000)

    assert total == N_IMAGES + 2 and ids[0] == sample.image_id(1)
    assert ids[-2:] == [extra.attachment_ids[1][0], extra.attachment_ids[0][0]]   # newest first among them


def test_the_index_is_read_again_when_the_library_changes(indexed, sample, tmp_path):
    searcher = ready(indexed, {"q": sample.image_id(1)})
    assert searcher.search("q")[1] == N_IMAGES
    more = tmp_path / "more"
    extra = write_export(more, [Post("later", files=[("new.png", picture((9, 99, 199)))])],
                         channel_id=1100000000000000009, start=sample_start_after())
    import_folder(indexed, more)
    index_library(indexed, embedder=FakeEmbedder(), ocr=FakeOcr())
    searcher.embedder.means["new one"] = extra.attachment_ids[0][0]

    ids, total = searcher.search("new one")   # the same Searcher, with no restart

    assert total == N_IMAGES + 1 and ids[0] == extra.attachment_ids[0][0]


def test_a_model_that_fails_to_load_leaves_the_timeline_working(indexed):
    searcher = Searcher(indexed, FakeTextEmbedder(indexed, fail=True))
    searcher.load_model()

    assert searcher.state == "failed" and "no weights" in searcher.error
    with pytest.raises(ModelNotReady):
        searcher.search("anything")
    assert searcher.search("")[1] == N_IMAGES


def test_empty_library(library):
    searcher = ready(library)
    assert searcher.search("") == ([], 0)
    assert searcher.search("anything") == ([], 0)


def sample_start_after():
    from datetime import datetime
    return datetime(2025, 10, 1, 12, 0)   # a month after the sample export's messages


# --- narrowed to one chat ---

OTHER_CHAT = 1100000000000000002


@pytest.fixture
def two_chats(indexed, tmp_path):
    """The sample chat, and a second, newer chat of two images in a folder of its own."""
    from datetime import datetime
    write_export(tmp_path / "other", [Post("one", files=[("a.png", picture((5, 5, 200)))]),
                                      Post("two", files=[("b.png", picture((5, 200, 5)))])],
                 channel_id=OTHER_CHAT, channel_name="someone_else", start=datetime(2026, 1, 1, 12, 0))
    import_folder(indexed, tmp_path / "other")
    index_library(indexed, embedder=FakeEmbedder(), ocr=FakeOcr())
    return indexed


def chat_of(library: Library) -> dict[int, int]:
    with library.db() as con:
        return dict(con.execute("SELECT id, chat_id FROM images").fetchall())


def test_a_chat_narrows_the_timeline_and_the_search_to_its_own_images(two_chats, sample):
    searcher, belongs = ready(two_chats), chat_of(two_chats)
    everything, total = searcher.search("", 0, 100)
    assert total == N_IMAGES + 2
    counts = {sample.export.channel_id: N_IMAGES, OTHER_CHAT: 2}
    for chat, count in counts.items():
        timeline, n = searcher.search("", 0, 100, chat)
        assert n == count and timeline == [i for i in everything if belongs[i] == chat]   # newest first, within the chat
        ranked, m = searcher.search("anything at all", 0, 100, chat)
        assert m == count and sorted(ranked) == sorted(timeline)
        assert searcher.search("anything at all", 1, 1, chat) == (ranked[1:2], count)      # paging stays inside the chat
    assert sum(counts.values()) == total
    assert searcher.search("", 0, 100, 42) == ([], 0)       # a chat the library does not hold


def test_text_in_an_image_of_another_chat_does_not_reach_into_a_narrowed_search(two_chats, sample):
    belongs = chat_of(two_chats)
    theirs = next(i for i, chat in belongs.items() if chat == OTHER_CHAT)
    set_text(two_chats, theirs, "boss kill at last")
    searcher = ready(two_chats)
    assert searcher.search("boss kill", 0, 100)[0][0] == theirs                      # across every chat it is first
    assert searcher.search("boss kill", 0, 100, OTHER_CHAT)[0][0] == theirs          # and within its own chat
    narrowed, n = searcher.search("boss kill", 0, 100, sample.export.channel_id)
    assert theirs not in narrowed and n == N_IMAGES
