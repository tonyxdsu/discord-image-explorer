"""The embedding model: PE-Core L/14-336, loaded through open_clip.

Ported from the benchmark (eval/search_eval.py: Embedder.load, make_views in "crop" mode,
_encode_images_clip and _encode_texts), so the app ranks the way the benchmark measured while
the benchmark's own code stays frozen. tests/test_recipe.py compares the two.

torch and open_clip are imported inside `load`, which takes seconds; importing this module is
instant, so the app can show its window first.
"""
from __future__ import annotations

import threading

import numpy as np
from PIL import Image

from .images import flatten

MODEL_NAME = "PE-Core-L-14-336"
PRETRAINED = "meta"


def center_crop(image: Image.Image, size: int, resample: int) -> Image.Image:
    """Resize the shorter side to `size` and keep the centre square.

    On a 16:9 screenshot this drops the left and right edges, about 44% of the frame. That
    still beat squashing and padding in the benchmark, and OCR reads the whole image.
    """
    width, height = image.size
    scale = size / min(width, height)
    big = image.resize((max(size, round(width * scale)), max(size, round(height * scale))), resample)
    x, y = (big.width - size) // 2, (big.height - size) // 2
    return big.crop((x, y, x + size, y + size))


def _weights_are_cached() -> bool:
    """Whether the model's weights are already in the local Hugging Face cache."""
    import open_clip
    from huggingface_hub import try_to_load_from_cache

    source = (open_clip.get_pretrained_cfg(MODEL_NAME, PRETRAINED) or {}).get("hf_hub", "")
    repo, _, name = source.rpartition("/")
    names = [name] if name else ["open_clip_model.safetensors", "open_clip_pytorch_model.bin"]
    return bool(repo) and any(isinstance(try_to_load_from_cache(repo, n), str) for n in names)


class Embedder:
    """Turns images and search text into unit vectors that can be compared by dot product."""

    def __init__(self, text_only: bool = False):
        # The app only embeds search text, so it drops the image half and its GPU memory.
        self.text_only = text_only
        self.model = None
        self._lock = threading.Lock()  # one GPU call at a time; searches arrive on several threads

    def load(self) -> "Embedder":
        if self.model is not None:
            return self
        import open_clip
        import torch

        self._torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        # Half precision on the GPU, as benchmarked. A CPU needs full precision.
        self.dtype = torch.float16 if self.device == "cuda" else torch.float32

        def create():
            return open_clip.create_model_and_transforms(
                MODEL_NAME, pretrained=PRETRAINED, device=self.device,
                precision="fp16" if self.device == "cuda" else "fp32")[0]

        # The weights (2.6 GB) are downloaded once into the Hugging Face cache. After that they
        # load with no network call; left alone, the Hub library asks on every load whether
        # the cached files are current. HF_HUB_OFFLINE=1 forbids the download as well.
        import huggingface_hub.constants as hub
        was_offline = hub.HF_HUB_OFFLINE
        hub.HF_HUB_OFFLINE = was_offline or _weights_are_cached()
        try:
            model = create()
        except RuntimeError:
            if was_offline:
                raise
            hub.HF_HUB_OFFLINE = False  # the cache did not hold what open_clip wanted after all
            model = create()
        finally:
            hub.HF_HUB_OFFLINE = was_offline
        self.tokenizer = open_clip.get_tokenizer(MODEL_NAME)
        config = open_clip.get_model_preprocess_cfg(model)
        size = config["size"]
        self.size = size if isinstance(size, int) else size[0]
        self.mean = np.array(config["mean"], np.float32)
        self.std = np.array(config["std"], np.float32)
        self.resample = Image.BILINEAR if config.get("interpolation") == "bilinear" else Image.BICUBIC
        if self.text_only:
            model.visual = None
            if self.device == "cuda":
                torch.cuda.empty_cache()
        self.model = model.eval()
        # One throwaway query: it reports the vector length, and it pays the GPU's first-call
        # cost here instead of on the user's first search.
        self.dim = int(self.encode_texts(["warm up"]).shape[1])
        return self

    def prepare_image(self, image: Image.Image) -> np.ndarray:
        """One image as the [3, size, size] array the model takes. Safe to call from threads."""
        view = center_crop(flatten(image), self.size, self.resample)
        return ((np.asarray(view, np.float32) / 255.0 - self.mean) / self.std).transpose(2, 0, 1)

    def encode_prepared(self, batch: np.ndarray) -> np.ndarray:
        """[n, 3, size, size] from prepare_image -> [n, dim] unit vectors, float32."""
        torch = self._torch
        with self._lock, torch.no_grad():
            pixels = torch.from_numpy(batch).to(self.device, self.dtype)
            vectors = torch.nn.functional.normalize(self.model.encode_image(pixels).float(), dim=-1)
            return vectors.cpu().numpy()

    def encode_images(self, images: list[Image.Image]) -> np.ndarray:
        return self.encode_prepared(np.stack([self.prepare_image(image) for image in images]))

    def encode_texts(self, texts: list[str]) -> np.ndarray:
        """Search text, exactly as typed (templates such as "a screenshot of ..." hurt every
        model in the benchmark) -> [n, dim] unit vectors, float32."""
        torch = self._torch
        with self._lock, torch.no_grad():
            tokens = self.tokenizer(texts).to(self.device)
            vectors = torch.nn.functional.normalize(self.model.encode_text(tokens).float(), dim=-1)
            return vectors.cpu().numpy()
