"""Indexer: an embedding, and the text read from it, for every image that lacks either.

Two passes, each of which can be interrupted and resumed. Embeddings come first: they are fast
on a GPU and are what search mainly ranks by. OCR follows on the CPU and is slower.

Where the results live:
- embeddings.npy holds one float16 row per embedded image; images.embedding_row is the row.
  Rows are only ever appended. A checkpoint replaces the file first and updates the database
  second, so the database never points at a row the file lacks.
- images.ocr_text holds the text: NULL until the image has been read, '' when it has none.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from PIL import Image

from .images import NotAnImage, load_image
from .library import Library

BATCH = 16
EMBEDDING_CHECKPOINT_SECONDS = 30  # each checkpoint rewrites embeddings.npy (2 KB per image)
OCR_CHECKPOINT_SECONDS = 5
OCR_MIN_CONFIDENCE = 0.5

PENDING = ("SELECT i.id, c.export_dir, i.file_path FROM images i JOIN chats c ON c.id = i.chat_id"
           " WHERE i.{column} IS NULL ORDER BY i.id")


@dataclass
class IndexResult:
    embedded: int = 0
    read: int = 0
    failed: set[int] = field(default_factory=set)  # ids of images that could not be processed; retried next run


def index_library(library: Library, report: Callable[[str], None] = lambda line: None,
                  embedder=None, ocr=None) -> IndexResult:
    """Embed and read every image that still needs it. Loads a model only if there is work."""
    result = IndexResult()
    embed_pending(library, result, report, embedder)
    read_pending(library, result, report, ocr)
    if not (result.embedded or result.read or result.failed):
        report("The index is up to date.")
    if result.failed:
        report(f"{len(result.failed)} image(s) could not be processed and were left for the next run: "
               f"ids {sorted(result.failed)[:20]}")
    return result


# ------------------------------------------------------------------------------ embeddings

def embed_pending(library: Library, result: IndexResult, report: Callable[[str], None], embedder=None) -> None:
    with library.db() as con:
        pending = con.execute(PENDING.format(column="embedding_row")).fetchall()
        n_recorded, last_row = con.execute("SELECT COUNT(embedding_row), MAX(embedding_row) FROM images").fetchone()
    stored = library.load_embeddings()
    n_stored = 0 if stored is None else len(stored)

    def start_over() -> None:
        with library.db() as con:
            con.execute("UPDATE images SET embedding_row = NULL")
        embed_pending(library, result, report, embedder)

    if n_recorded and (last_row != n_recorded - 1 or n_stored < n_recorded):
        # The file is missing or shorter than the database says, so none of it can be trusted.
        report("embeddings.npy does not match the database; embedding every image again.")
        return start_over()
    if not pending:
        if n_stored > n_recorded:  # rows saved just before an interruption, never recorded
            library.save_embeddings(stored[:n_recorded])
        return

    if embedder is None:
        from .model import Embedder
        report("Loading the model ...")
        embedder = Embedder()
    embedder.load()
    if n_recorded and stored.shape[1] != embedder.dim:
        report("embeddings.npy was made by a different model; embedding every image again.")
        return start_over()

    report(f"Embedding {len(pending)} images ...")
    rows = np.empty((n_recorded + len(pending), embedder.dim), np.float16)
    if n_recorded:
        rows[:n_recorded] = stored[:n_recorded]
    filled = n_recorded                  # rows[:filled] hold embeddings
    unsaved: list[tuple[int, int]] = []  # (row, image id) pairs the database does not know yet

    def checkpoint() -> None:
        if unsaved:
            library.save_embeddings(rows[:filled])
            with library.db() as con:
                con.executemany("UPDATE images SET embedding_row = ? WHERE id = ?", unsaved)
            result.embedded += len(unsaved)
            unsaved.clear()

    def prepare(row) -> np.ndarray | None:
        try:
            return embedder.prepare_image(load_image(Library.image_file(row["export_dir"], row["file_path"])))
        except NotAnImage:
            return None

    started = last_save = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:  # decoding and resizing run in parallel
            for start in range(0, len(pending), BATCH):
                chunk = pending[start:start + BATCH]
                arrays = list(pool.map(prepare, chunk))
                usable = [(row["id"], array) for row, array in zip(chunk, arrays) if array is not None]
                result.failed.update(row["id"] for row, array in zip(chunk, arrays) if array is None)
                if usable:
                    vectors = embedder.encode_prepared(np.stack([array for _, array in usable]))
                    for (image_id, _), vector in zip(usable, vectors):
                        if not np.isfinite(vector).all():
                            result.failed.add(image_id)
                            continue
                        rows[filled] = vector
                        unsaved.append((filled, image_id))
                        filled += 1
                if time.monotonic() - last_save > EMBEDDING_CHECKPOINT_SECONDS:
                    checkpoint()
                    last_save = time.monotonic()
                    report(f"  {min(start + BATCH, len(pending))} of {len(pending)}")
    finally:
        checkpoint()  # also on Ctrl+C, so an interrupted run keeps what it finished
    report(f"  embedded {result.embedded} in {time.monotonic() - started:.1f} s")


# ------------------------------------------------------------------------------------- OCR

def ocr_engine():
    """RapidOCR with the English PP-OCRv5 recogniser, configured as the benchmark's
    _ocr_engine("ppocrv5_en"). The default Chinese+English model glues English words together."""
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
    return RapidOCR(params={
        "Rec.lang_type": LangRec.EN, "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE,
        # Logging only. RapidOCR otherwise prints nine lines at start-up and a warning for
        # every image that has no text.
        "Global.log_level": "error"})


def read_text(engine, image: Image.Image) -> str:
    """The text in one image: the lines OCR is at least 50% sure of, as the benchmark's
    ocr_text keeps them. '' when there is none."""
    found = engine(image)
    lines = zip(found.txts or [], found.scores or [])
    return " \n".join(text for text, score in lines if round(float(score), 3) >= OCR_MIN_CONFIDENCE)


def read_pending(library: Library, result: IndexResult, report: Callable[[str], None], ocr=None) -> None:
    with library.db() as con:
        pending = con.execute(PENDING.format(column="ocr_text")).fetchall()
    if not pending:
        return
    report(f"Reading text in {len(pending)} images ...")
    engine = ocr or ocr_engine()
    unsaved: list[tuple[str, int]] = []
    done = 0

    def checkpoint() -> None:
        nonlocal done
        if unsaved:
            with library.db() as con:
                con.executemany("UPDATE images SET ocr_text = ? WHERE id = ?", unsaved)
            done += len(unsaved)
            unsaved.clear()

    started = last_save = time.monotonic()
    try:
        for row in pending:
            try:
                image = load_image(Library.image_file(row["export_dir"], row["file_path"]))
            except NotAnImage:
                result.failed.add(row["id"])
                continue
            unsaved.append((read_text(engine, image), row["id"]))
            if time.monotonic() - last_save > OCR_CHECKPOINT_SECONDS:
                checkpoint()
                last_save = time.monotonic()
                report(f"  {done} of {len(pending)} ({(last_save - started) / max(done, 1):.2f} s per image)")
    finally:
        checkpoint()
        result.read += done
    report(f"  read {done} in {time.monotonic() - started:.1f} s")
