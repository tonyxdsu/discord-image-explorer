"""The indexer's bookkeeping, with a stand-in model and OCR so it runs in a second.
The real model is compared with the benchmark in test_recipe.py."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app import indexer
from app.images import load_image
from app.importer import import_folder
from app.indexer import index_library, read_text
from app.library import Library
from tests.conftest import N_IMAGES, POSTS
from tests.fakes import FakeEmbedder, FakeOcr
from tools.fake_export import Post, picture, write_export


def state(library: Library):
    with library.db() as con:
        return con.execute("SELECT i.id, i.embedding_row, i.ocr_text, i.file_path, c.export_dir FROM images i"
                           " JOIN chats c ON c.id = i.chat_id ORDER BY i.id").fetchall()


def assert_consistent(library: Library, n_embedded: int):
    """The file has one row per embedded image, and each image's row holds its own vector."""
    stored = library.load_embeddings()
    assert stored.shape == (n_embedded, FakeEmbedder.dim) and stored.dtype == np.float16
    assert np.isfinite(stored).all()
    embedded = [r for r in state(library) if r["embedding_row"] is not None]
    assert sorted(r["embedding_row"] for r in embedded) == list(range(n_embedded))
    fake = FakeEmbedder()
    for r in embedded:
        image = load_image(Library.image_file(r["export_dir"], r["file_path"]))
        expected = fake.encode_prepared(fake.prepare_image(image)[None])[0]
        assert np.allclose(stored[r["embedding_row"]], expected, atol=1e-3)


def test_everything_gets_an_embedding_and_text(imported):
    result = index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert (result.embedded, result.read, result.failed) == (N_IMAGES, N_IMAGES, set())
    assert_consistent(imported, N_IMAGES)
    assert all(r["ocr_text"].startswith("size ") for r in state(imported))
    assert imported.counts()["embedded"] == imported.counts()["ocr_done"] == N_IMAGES


def test_second_run_does_no_work(imported):
    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())
    stamp = imported.embeddings_path.stat().st_mtime_ns
    embedder, ocr, lines = FakeEmbedder(), FakeOcr(), []

    result = index_library(imported, report=lines.append, embedder=embedder, ocr=ocr)

    assert (result.embedded, result.read) == (0, 0)
    assert not embedder.loaded and embedder.batches == 0 and ocr.calls == 0
    assert imported.embeddings_path.stat().st_mtime_ns == stamp
    assert lines == ["The index is up to date."]


def test_interrupted_embedding_resumes(imported, monkeypatch):
    monkeypatch.setattr(indexer, "BATCH", 2)
    with pytest.raises(KeyboardInterrupt):
        index_library(imported, embedder=FakeEmbedder(stop_after_batches=2), ocr=FakeOcr())
    assert imported.counts()["embedded"] == 4      # two batches of two were kept
    assert_consistent(imported, 4)
    kept = imported.load_embeddings().copy()

    result = index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert result.embedded == N_IMAGES - 4
    assert_consistent(imported, N_IMAGES)
    assert np.array_equal(imported.load_embeddings()[:4], kept)   # finished rows were not redone


def test_interrupted_ocr_resumes(imported):
    with pytest.raises(KeyboardInterrupt):
        index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr(stop_after=3))
    assert imported.counts()["ocr_done"] == 3

    ocr = FakeOcr()
    result = index_library(imported, embedder=FakeEmbedder(), ocr=ocr)

    assert result.read == ocr.calls == N_IMAGES - 3 and result.embedded == 0
    assert imported.counts()["ocr_done"] == N_IMAGES


def test_images_imported_later_are_appended(imported, tmp_path):
    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())
    before = imported.load_embeddings().copy()
    more = tmp_path / "more"
    write_export(more, [Post("later", files=[("new.png", picture((9, 99, 199)))])], channel_id=1100000000000000009)
    import_folder(imported, more)

    result = index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert (result.embedded, result.read) == (1, 1)
    assert_consistent(imported, N_IMAGES + 1)
    assert np.array_equal(imported.load_embeddings()[:N_IMAGES], before)


@pytest.mark.parametrize("damage", ["delete", "shorten"])
def test_lost_embeddings_file_is_rebuilt(imported, damage):
    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())
    if damage == "delete":
        imported.embeddings_path.unlink()
    else:
        imported.save_embeddings(imported.load_embeddings()[:3])

    result = index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert result.embedded == N_IMAGES and result.read == 0   # the text was never lost
    assert_consistent(imported, N_IMAGES)


def test_rows_saved_just_before_an_interruption_are_dropped(imported):
    """A crash between writing the file and updating the database leaves rows nobody points at."""
    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())
    stored = imported.load_embeddings()
    imported.save_embeddings(np.concatenate([stored, np.ones((2, FakeEmbedder.dim), np.float16)]))

    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert_consistent(imported, N_IMAGES)


def test_file_from_a_different_model_is_rebuilt(imported):
    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())
    imported.save_embeddings(np.ones((N_IMAGES, 4), np.float16))
    write_export(imported.dir.parent / "extra", [Post("x", files=[("x.png", picture((1, 2, 3)))])],
                 channel_id=1100000000000000008)
    import_folder(imported, imported.dir.parent / "extra")

    index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert_consistent(imported, N_IMAGES + 1)


def test_an_image_whose_file_vanished_is_left_for_later(imported, sample):
    r = next(r for r in state(imported) if r["id"] == sample.image_id(2))
    Library.image_file(r["export_dir"], r["file_path"]).unlink()

    result = index_library(imported, embedder=FakeEmbedder(), ocr=FakeOcr())

    assert result.failed == {sample.image_id(2)}
    assert (result.embedded, result.read) == (N_IMAGES - 1, N_IMAGES - 1)
    assert_consistent(imported, N_IMAGES - 1)
    left = next(r for r in state(imported) if r["id"] == sample.image_id(2))
    assert left["embedding_row"] is None and left["ocr_text"] is None


def test_read_text_keeps_confident_lines_only():
    def engine(image):
        return SimpleNamespace(txts=["keep", "drop", "edge"], scores=[0.9, 0.3, 0.4996])
    assert read_text(engine, None) == "keep \nedge"   # 0.4996 rounds to 0.5, as in the benchmark

    def nothing(image):
        return SimpleNamespace(txts=None, scores=None)
    assert read_text(nothing, None) == ""


def test_empty_library_needs_no_model(library):
    embedder = FakeEmbedder()
    result = index_library(library, embedder=embedder, ocr=FakeOcr())
    assert (result.embedded, result.read) == (0, 0) and not embedder.loaded
    assert len(POSTS) > 0   # the sample export is not empty; this library simply has no import
