"""Search: a query becomes every image in the library, best match first.

The recipe is the benchmark's (eval/search_eval.py): the query and the images are compared by
their PE-Core embeddings, and the text OCR found in an image may lift it, but only when it
contains at least 60% of the query's words. Letting OCR vote freely cost the benchmark a
fifth of its ranking quality.

`tokenize`, `TextIndex`, `rrf` and `ocr_boost` are copied from the benchmark so that it can
stay frozen. Keep them identical to it: tests/test_recipe.py compares the two on all 190
benchmark queries.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from .library import NEWEST_FIRST, Library

log = logging.getLogger(__name__)


# ------------------------------------------------------------- copied from the benchmark

STOPWORDS = set("a an and are as at be by for from has have i in is it its me my of on or s so that the this to "
                "was were with you your".split())


def tokenize(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS]


class TextIndex:
    """BM25 statistics over one text document per image (its OCR output)."""

    def __init__(self, docs: list[str], analyzer=tokenize):
        from rank_bm25 import BM25Okapi
        self.analyzer = analyzer
        self.bm25 = BM25Okapi([analyzer(d) or ["<empty>"] for d in docs])

    def coverage(self, queries: list[str]) -> np.ndarray:
        """[Q, N] share of each query's terms (IDF-weighted) that occur in each image's text.

        1.0 = the screenshot contains every word of the query. Unknown query words count as rare.
        """
        idf, docs = self.bm25.idf, [set(d) for d in self.bm25.doc_freqs]
        max_idf = max(idf.values())
        out = np.zeros((len(queries), len(docs)))
        for qi, q in enumerate(queries):
            terms = {t: max(idf.get(t, max_idf), 1e-3) for t in set(self.analyzer(q))}
            total = sum(terms.values())
            if total:
                out[qi] = [sum(w for t, w in terms.items() if t in d) / total for d in docs]
        return out


def rrf(score_mats: list[np.ndarray], weights: list[float] | None = None, k: int = 60,
        top: list[int | None] | None = None) -> np.ndarray:
    """Reciprocal-rank fusion of [Q, N] score matrices.

    `top[i]` limits input i to voting for its own top-n images (and only those with a positive
    score). That's how a keyword signal like OCR should be fused: it can lift the few images that
    really contain the query's words, without reshuffling everything else.
    """
    fused = np.zeros(score_mats[0].shape)
    for i, s in enumerate(score_mats):
        ranks = np.argsort(np.argsort(-s, axis=1, kind="stable"), axis=1) + 1
        contrib = (1.0 if weights is None else weights[i]) / (k + ranks)
        n = top[i] if top else None
        if n:
            contrib = np.where((ranks <= n) & (s > 0), contrib, 0.0)
        fused += contrib
    return fused


def ocr_boost(image_scores: np.ndarray, coverage: np.ndarray, threshold: float = 0.6, top: int = 10) -> np.ndarray:
    """Hybrid ranking: image-embedding scores, plus an OCR vote for images whose text contains at
    least `threshold` of the query's words (IDF-weighted). Below the threshold OCR stays silent."""
    gated = np.where(coverage >= threshold, coverage, 0.0)
    return rrf([image_scores, gated], top=[None, top])


# ------------------------------------------------------------------------------ the app's

class ModelNotReady(Exception):
    """A query arrived before the model finished loading (or after it failed to load)."""


@dataclass(frozen=True)
class _Index:
    """What ranking needs, read from the library once and kept until the library changes."""
    signature: tuple[int, int, int]  # images, embedded, read for text
    ids: np.ndarray                  # ids of the embedded images, newest first
    vectors: np.ndarray              # [n, dim] float32 unit vectors, same order
    text: TextIndex | None           # their OCR text; None when there are no images
    rest: np.ndarray                 # ids not embedded yet, newest first; ranked after everything else
    chats: np.ndarray                # the chat each embedded image belongs to, in the order of `ids`
    rest_chats: np.ndarray           # the same for `rest`


class Searcher:
    """Ranks the library for a query. The empty query needs no model: it is newest first."""

    def __init__(self, library: Library, embedder=None):
        self.library = library
        self.embedder = embedder
        self.error: str | None = None
        self._ready = threading.Event()
        self._index: _Index | None = None
        self._index_lock = threading.Lock()
        self._rankings: OrderedDict[tuple, np.ndarray] = OrderedDict()  # the last few queries, for paging

    @property
    def state(self) -> str:
        return "ready" if self._ready.is_set() else "failed" if self.error else "loading"

    def load_model(self) -> None:
        """Load the model and read the index. Takes seconds; the app calls it on a background
        thread so the window can show the timeline meanwhile."""
        started = time.perf_counter()
        try:
            if self.embedder is None:
                from .model import Embedder
                self.embedder = Embedder(text_only=True)
            self.embedder.load()
            if len(self._current_index().ids):
                # One throwaway search, so the first real one does not pay first-call costs.
                self._ranking("warm up")
                self._rankings.clear()
        except Exception as error:
            self.error = f"{type(error).__name__}: {error}"
            log.exception("the search model did not load")
            return
        self._ready.set()
        log.info("search ready in %.1f s", time.perf_counter() - started)

    def search(self, query: str, offset: int = 0, limit: int = 60, chat: int | None = None) -> tuple[list[int], int]:
        """(image ids for this page, total number of results). Every image is a result; a query
        only changes the order, so the total is always the size of the library, or of the one
        chat when `chat` narrows the search to it."""
        query = query.strip()
        if not query:
            return self._newest(offset, limit, chat)
        if not self._ready.is_set():
            raise ModelNotReady(self.error or "the model is still loading")
        ranking = self._ranking(query, chat)
        return ranking[offset:offset + limit].tolist(), len(ranking)

    def _newest(self, offset: int, limit: int, chat: int | None) -> tuple[list[int], int]:
        where, values = ("WHERE i.chat_id = ?", (chat,)) if chat is not None else ("", ())
        with self.library.db() as con:
            total = con.execute(f"SELECT COUNT(*) FROM images i {where}", values).fetchone()[0]
            page = con.execute(f"SELECT i.id FROM images i JOIN messages m ON m.id = i.message_id {where}"
                               f" ORDER BY {NEWEST_FIRST} LIMIT ? OFFSET ?", (*values, limit, offset)).fetchall()
        return [row[0] for row in page], total

    def _ranking(self, query: str, chat: int | None = None) -> np.ndarray:
        index = self._current_index()
        key = (index.signature, query, chat)
        with self._index_lock:
            ranking = self._rankings.get(key)
            if ranking is not None:
                self._rankings.move_to_end(key)
                return ranking
        ids, vectors, rest = index.ids, index.vectors, index.rest
        coverage = index.text.coverage([query]) if len(ids) else None
        if chat is not None:
            # The chat's images are ranked among themselves: the OCR vote goes by an image's
            # standing among the candidates, so the other chats must be out before it is cast.
            inside = index.chats == chat
            ids, vectors, rest = ids[inside], vectors[inside], rest[index.rest_chats == chat]
            coverage = coverage[:, inside] if coverage is not None else None
        if len(ids):
            scores = self.embedder.encode_texts([query]) @ vectors.T               # [1, n]
            fused = ocr_boost(scores, coverage)[0]
            # A stable sort: images that tie stay newest first.
            ranking = np.concatenate([ids[np.argsort(-fused, kind="stable")], rest])
        else:
            ranking = rest
        with self._index_lock:
            self._rankings[key] = ranking
            while len(self._rankings) > 8:
                self._rankings.popitem(last=False)
        return ranking

    def _current_index(self) -> _Index:
        """The index, re-read if an import or an index run has changed the library since."""
        with self._index_lock:
            index = self._index
            if index is not None and index.signature == self._signature():
                return index
            started = time.perf_counter()
            self._index = index = self._read_index()
            self._rankings.clear()
            log.info("index read: %d images embedded, %d waiting, %.0f ms", len(index.ids), len(index.rest),
                     1000 * (time.perf_counter() - started))
            return index

    def _signature(self) -> tuple[int, int, int]:
        with self.library.db() as con:
            return tuple(con.execute("SELECT COUNT(*), COUNT(embedding_row), COUNT(ocr_text) FROM images").fetchone())

    def _read_index(self) -> _Index:
        # The database first, the file second: the indexer writes the file before it records
        # a row, so every row the database names is in the file by the time it is read here.
        with self.library.db() as con:
            signature = tuple(con.execute(
                "SELECT COUNT(*), COUNT(embedding_row), COUNT(ocr_text) FROM images").fetchone())
            rows = con.execute(f"SELECT i.id, i.embedding_row, i.ocr_text, i.chat_id FROM images i"
                               f" JOIN messages m ON m.id = i.message_id ORDER BY {NEWEST_FIRST}").fetchall()
        embedded = [row for row in rows if row["embedding_row"] is not None]
        stored = None
        for _ in range(10):  # the file is briefly unreadable while an index run replaces it
            stored = self.library.load_embeddings()
            if stored is not None or not embedded:
                break
            time.sleep(0.1)
        if embedded and (stored is None or max(row["embedding_row"] for row in embedded) >= len(stored)):
            raise RuntimeError("embeddings.npy is missing or shorter than the database says; run index again")

        waiting = [row for row in rows if row["embedding_row"] is None]
        rest = np.array([row["id"] for row in waiting], np.int64)
        rest_chats = np.array([row["chat_id"] for row in waiting], np.int64)
        if not embedded:
            return _Index(signature, np.empty(0, np.int64), np.empty((0, 0), np.float32), None, rest,
                          np.empty(0, np.int64), rest_chats)
        return _Index(
            signature,
            ids=np.array([row["id"] for row in embedded], np.int64),
            vectors=stored[[row["embedding_row"] for row in embedded]].astype(np.float32),
            text=TextIndex([row["ocr_text"] or "" for row in embedded]),
            rest=rest,
            chats=np.array([row["chat_id"] for row in embedded], np.int64),
            rest_chats=rest_chats)
