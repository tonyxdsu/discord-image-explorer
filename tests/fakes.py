"""Stand-ins for the model and OCR, so tests of the bookkeeping run in a second without a GPU."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from app.library import Library


class FakeEmbedder:
    """Deterministic 8-number vectors from an image's pixels."""
    dim = 8

    def __init__(self, stop_after_batches: int | None = None):
        self.batches = 0
        self.loaded = False
        self.stop_after_batches = stop_after_batches

    def load(self):
        self.loaded = True
        return self

    def prepare_image(self, image):
        return np.asarray(image.convert("RGB").resize((4, 4)), np.float32).transpose(2, 0, 1) / 255.0

    def encode_prepared(self, batch):
        if self.stop_after_batches is not None and self.batches >= self.stop_after_batches:
            raise KeyboardInterrupt
        self.batches += 1
        vectors = batch.reshape(len(batch), -1)[:, 5:5 + self.dim] + 0.05
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


class FakeOcr:
    def __init__(self, stop_after: int | None = None):
        self.calls = 0
        self.stop_after = stop_after

    def __call__(self, image):
        if self.stop_after is not None and self.calls >= self.stop_after:
            raise KeyboardInterrupt
        self.calls += 1
        return SimpleNamespace(txts=[f"size {image.width}x{image.height}"], scores=[0.9])


class FakeTextEmbedder:
    """A query listed in `means` gets the vector of the image it names, so that image is the
    best match by embedding. Any other query gets one fixed vector."""

    def __init__(self, library: Library, means: dict[str, int] | None = None, fail: bool = False):
        self.library, self.means, self.fail = library, means or {}, fail
        self.loaded = False

    def load(self):
        if self.fail:
            raise OSError("no weights")
        self.loaded = True
        return self

    def encode_texts(self, texts):
        stored = self.library.load_embeddings().astype(np.float32)
        out = []
        for text in texts:
            if text in self.means:
                with self.library.db() as con:
                    row = con.execute("SELECT embedding_row FROM images WHERE id = ?", (self.means[text],)).fetchone()[0]
                out.append(stored[row])
            else:
                out.append(np.full(stored.shape[1], stored.shape[1] ** -0.5, np.float32))
        return np.stack(out)
