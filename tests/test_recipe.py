"""The app's retrieval recipe against the benchmark it was copied from, with the real model.

These need the benchmark's public screenshots and cached outputs (eval/data/images and
eval/cache, neither in the repository) and take about half a minute; they skip without them.
The last test runs the whole pipeline on 20 of the screenshots.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from app import search
from app.images import load_image
from app.importer import import_folder
from app.indexer import index_library, ocr_engine, read_text
from app.search import Searcher
from tools.fake_export import write_export
from tools.make_demo_library import demo_posts, load_labels, pick

EVAL = Path(__file__).resolve().parent.parent / "eval"
BENCHMARK_MODEL = "PE-Core L/14-336"

pytestmark = pytest.mark.skipif(
    not (EVAL / "data" / "images").is_dir() or not (EVAL / "cache" / "PE-Core_L_14-336" / "img_crop.npz").is_file(),
    reason="needs the benchmark's screenshots and cache")


@pytest.fixture(scope="module")
def bench():
    """eval/search_eval.py, imported under its own name. Reading its caches loads no model."""
    spec = importlib.util.spec_from_file_location("search_eval", EVAL / "search_eval.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["search_eval"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cached(bench):
    """The benchmark's stored results for the recipe: image and query embeddings, and OCR text."""
    images = bench.load_images()
    queries = list(bench.load_queries(images)["query"])
    embedder = bench.Embedder(BENCHMARK_MODEL)
    return {
        "images": images,
        "queries": queries,
        "image_vectors": embedder.images(images, mode="crop"),   # [N, 1, D]
        "query_vectors": embedder.texts(queries),                # [Q, D]
        "texts": bench.ocr_text(bench.run_ocr(images), images["id"]),
    }


@pytest.fixture(scope="module")
def embedder():
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("the benchmark's numbers are from the GPU in half precision")
    from app.model import Embedder
    return Embedder().load()


def test_fusion_ranks_like_the_benchmark(bench, cached):
    """Same embeddings and OCR text in, same ranking out, for all 190 benchmark queries."""
    queries, texts = cached["queries"], cached["texts"]
    similarity = bench.similarity(cached["query_vectors"], cached["image_vectors"])
    expected = bench.ocr_boost(similarity, bench.TextIndex(texts).coverage(queries))
    assert expected.shape == (190, 408)

    # The copied functions, fed the benchmark's own similarity scores, agree to the last bit.
    coverage = search.TextIndex(texts).coverage(queries)
    assert np.array_equal(search.ocr_boost(similarity, coverage), expected)

    # The app computes similarity as one matrix product where the benchmark uses einsum. The
    # two differ in the last float32 digit, which can swap two images whose scores tie to seven
    # digits (6 of the 190 queries, none above rank 17, when this was written). Nothing else moves.
    scores = cached["query_vectors"] @ cached["image_vectors"][:, 0, :].T
    assert np.abs(scores - similarity).max() < 1e-6
    ours = np.argsort(-search.ocr_boost(scores, coverage), axis=1, kind="stable")
    theirs = np.argsort(-expected, axis=1, kind="stable")
    assert (ours == theirs).mean() > 0.999
    assert (ours[:, :5] == theirs[:, :5]).all(axis=1).mean() >= 0.99


def test_image_embeddings_match_the_benchmark(cached, embedder):
    images = cached["images"].iloc[::17]   # 24 screenshots across the set
    ours = embedder.encode_images([load_image(path) for path in images["path"]])
    theirs = cached["image_vectors"][images.index, 0, :]
    cosine = (ours * theirs).sum(axis=1) / np.linalg.norm(theirs, axis=1)
    assert ours.shape == (len(images), 1024)
    assert cosine.min() > 0.998, f"lowest cosine {cosine.min():.5f}"


def test_query_embeddings_match_the_benchmark(cached, embedder):
    queries = cached["queries"][::8]
    ours = embedder.encode_texts(queries)
    theirs = cached["query_vectors"][::8]
    cosine = (ours * theirs).sum(axis=1) / np.linalg.norm(theirs, axis=1)
    assert cosine.min() > 0.998, f"lowest cosine {cosine.min():.5f}"


def test_ocr_text_matches_the_benchmark(cached):
    engine = ocr_engine()
    images = cached["images"].iloc[::45]   # 10 screenshots
    for index, path in zip(images.index, images["path"]):
        ours = set(search.tokenize(read_text(engine, load_image(path))))
        theirs = set(search.tokenize(cached["texts"][index]))
        overlap = len(ours & theirs) / max(len(ours | theirs), 1)
        assert overlap >= 0.9 or len(ours | theirs) < 5, f"{images['id'][index]}: {overlap:.2f} of the words agree"


def test_whole_pipeline_on_twenty_public_screenshots(tmp_path, embedder):
    """Import, index and search 20 of the benchmark's screenshots with the app's own code.
    At least three labelled descriptions must put their image in the top 5 (in practice nearly
    all do), and a phrase visible in an image must put that image first."""
    from app.library import Library
    rows = pick(load_labels(), 20)
    write_export(tmp_path / "chats", demo_posts(rows))
    library = Library(tmp_path / "data").open()
    import_folder(library, tmp_path / "chats")
    index_library(library, embedder=embedder)
    with library.db() as con:
        id_of = {Path(r["file_name"]).stem.split(" ")[-1]: r["id"] for r in con.execute("SELECT id, file_name FROM images")}
    assert len(id_of) == 20
    searcher = Searcher(library, embedder)
    searcher.load_model()

    def rank(query: str, row: dict) -> int:
        ids, total = searcher.search(query, 0, 100)
        assert total == 20 and len(ids) == 20
        return ids.index(id_of[row["id"]]) + 1

    by_description = {row["id"]: rank(row["description"], row) for row in rows}
    in_top_5 = sum(r <= 5 for r in by_description.values())
    assert in_top_5 >= 3, by_description
    assert in_top_5 >= 16, f"expected nearly all 20 in the top 5: {by_description}"

    with_text = [row for row in rows if row["visible_text"]]
    assert with_text, "none of the 20 has a visible_text label"
    by_phrase = {row["id"]: rank(max(row["visible_text"].split("; "), key=len), row) for row in with_text}
    assert min(by_phrase.values()) == 1, by_phrase
    print(f"\n20 screenshots: description in top 5 for {in_top_5}/20 (ranks {sorted(by_description.values())}); "
          f"longest visible phrase ranks {sorted(by_phrase.values())} over {len(with_text)} images")
