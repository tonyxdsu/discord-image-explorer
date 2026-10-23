"""Helpers for screenshot_search_eval.ipynb.

Everything that isn't the experiment itself lives here: loading the labeled screenshots and queries,
model wrappers (OpenCLIP models + Qwen3-VL-Embedding) with on-disk embedding caches, OCR + BM25,
rank fusion, retrieval metrics and result galleries. The notebook calls these and shows results.
"""
from __future__ import annotations

import gc
import io
import json
import logging
import os
import re
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from PIL import Image

# Keep notebook output readable: no download/loading progress bars or HF Hub auth nags.
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
for _name in ("huggingface_hub", "huggingface_hub.utils._http", "torch.distributed.elastic.multiprocessing.redirects",
              "sentence_transformers"):
    logging.getLogger(_name).setLevel(logging.ERROR)
warnings.filterwarnings("ignore", message=".*QuickGELU mismatch.*")
warnings.filterwarnings("ignore", message=".*unauthenticated requests to the HF Hub.*")

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
IMAGE_DIR = DATA_DIR / "images"
CACHE_DIR = ROOT / "cache"
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"


# ------------------------------------------------------------------------------------------ data

def load_images() -> pd.DataFrame:
    """One row per screenshot: id, game, description, tags, visible_text, provenance, path."""
    df = pd.read_csv(DATA_DIR / "labels.csv", keep_default_na=False)
    df["path"] = [str(IMAGE_DIR / f"{i}.jpg") for i in df["id"]]
    df["tagset"] = [frozenset(t for t in s.split(";") if t) for s in df["tags"]]
    return df


def load_distractors() -> pd.DataFrame:
    """Unlabeled extra screenshots (data/distractors/) used only by the scale test."""
    df = pd.read_csv(DATA_DIR / "distractors.csv", keep_default_na=False)
    df["id"] = "x-" + df["id"]  # can never collide with a labeled id
    df["path"] = [str(DATA_DIR / "distractors" / f"{i[2:]}.jpg") for i in df["id"]]
    return df[[Path(p).exists() for p in df["path"]]].reset_index(drop=True)


def load_rewrites() -> dict[str, str]:
    """LLM-style rewrites of jargon / entity queries (data/query_rewrites.csv)."""
    df = pd.read_csv(DATA_DIR / "query_rewrites.csv", keep_default_na=False)
    return dict(zip(df["query"], df["rewrite"]))


def _term_matches(term: str, game: str, tags: frozenset) -> bool:
    negate = term.startswith("!")
    term = term.lstrip("!").strip()
    hit = game == term[len("game:"):] if term.startswith("game:") else term in tags
    return hit != negate


def rule_matches(rule: str, game: str, tags: frozenset) -> bool:
    """Tiny boolean language over tags: `a & b | c & !d`; `game:wow` tests the game column."""
    return any(all(_term_matches(t, game, tags) for t in clause.split("&")) for clause in rule.split("|"))


def load_queries(images: pd.DataFrame) -> pd.DataFrame:
    """Queries with their ground truth: either an explicit `ids:a,b` list or a tag rule."""
    q = pd.read_csv(DATA_DIR / "queries.csv", keep_default_na=False)
    known = set(images["id"])
    relevant = []
    for rule in q["relevant"]:
        if rule.startswith("ids:"):
            ids = frozenset(s.strip() for s in rule[len("ids:"):].split(","))
            assert ids <= known, f"unknown ids in {rule}: {ids - known}"
        else:
            ids = frozenset(i for i, g, t in zip(images["id"], images["game"], images["tagset"])
                            if rule_matches(rule, g, t))
        assert ids, f"rule matches no image: {rule}"
        relevant.append(ids)
    q["relevant_ids"] = relevant
    q["n_relevant"] = [len(r) for r in relevant]
    return q


# ---------------------------------------------------------------------------------------- models

@dataclass(frozen=True)
class ModelSpec:
    key: str             # display name, also the cache folder name
    kind: str            # "open_clip" or "st" (sentence-transformers multimodal model)
    name: str            # open_clip architecture, or HF repo for "st"
    pretrained: str = ""
    tier: str = ""       # small / medium / large / mllm
    released: str = ""
    license: str = ""    # of the weights, per their Hugging Face model card


MODELS = [
    # OpenAI weights were trained with QuickGELU; the plain ViT-B-32 config would silently use GELU.
    ModelSpec("CLIP B/32 (OpenAI)", "open_clip", "ViT-B-32-quickgelu", "openai", "small", "2021", "MIT"),
    ModelSpec("MobileCLIP2-S4", "open_clip", "MobileCLIP2-S4", "dfndr2b", "small", "2025", "Apple AMLR (research)"),
    ModelSpec("SigLIP2 B/16-384", "open_clip", "ViT-B-16-SigLIP2-384", "webli", "small", "2025", "Apache-2.0"),
    ModelSpec("CLIP L/14-336 (OpenAI)", "open_clip", "ViT-L-14-336-quickgelu", "openai", "medium", "2021", "MIT"),
    ModelSpec("SigLIP SO400M-384", "open_clip", "ViT-SO400M-14-SigLIP-384", "webli", "medium", "2023", "Apache-2.0"),
    ModelSpec("SigLIP2 SO400M-512", "open_clip", "ViT-SO400M-16-SigLIP2-512", "webli", "medium", "2025", "Apache-2.0"),
    ModelSpec("PE-Core L/14-336", "open_clip", "PE-Core-L-14-336", "meta", "medium", "2025", "Apache-2.0"),
    ModelSpec("DFN H/14-378", "open_clip", "ViT-H-14-378-quickgelu", "dfn5b", "large", "2023", "Apple sample code (research)"),
    ModelSpec("MetaCLIP2 H/14-378", "open_clip", "ViT-H-14-worldwide-378", "metaclip2_worldwide", "large", "2025",
              "CC-BY-NC-4.0 (non-commercial)"),
    ModelSpec("LAION bigG/14", "open_clip", "ViT-bigG-14", "laion2b_s39b_b160k", "large", "2023", "MIT"),
    ModelSpec("SigLIP2 g/16-384", "open_clip", "ViT-gopt-16-SigLIP2-384", "webli", "large", "2025", "Apache-2.0"),
    ModelSpec("PE-Core bigG/14-448", "open_clip", "PE-Core-bigG-14-448", "meta", "large", "2025", "Apache-2.0"),
    ModelSpec("Qwen3-VL-Embedding-2B", "st", "Qwen/Qwen3-VL-Embedding-2B", "", "mllm", "2026", "Apache-2.0"),
]
SPECS = {m.key: m for m in MODELS}

# Instruction the Qwen3-VL-Embedding model card uses for retrieval queries (images get the default one).
QWEN_QUERY_PROMPT = "Retrieve images or text relevant to the user's query."


def default_mode(spec: ModelSpec) -> str:
    """The preprocessing a model ships with: 'crop' (shortest side + center crop) or 'squash'."""
    if spec.kind != "open_clip":
        return "native"
    import open_clip
    cfg = open_clip.get_pretrained_cfg(spec.name, spec.pretrained)
    return "squash" if cfg.get("resize_mode") == "squash" else "crop"


def make_views(img: Image.Image, mode: str, size: int, fill: tuple, resample) -> list[Image.Image]:
    """Turn a (usually 16:9) screenshot into the square input(s) a CLIP-style encoder expects.

    crop   - resize shortest side, keep the center square (drops ~44% of a 16:9 frame: the sides)
    squash - resize the whole frame to a square (keeps everything, distorts aspect ratio)
    pad    - letterbox the whole frame into a square (keeps aspect, wastes resolution)
    multi  - pad + left/center/right crops; an image scores its best view at query time
    """
    w, h = img.size
    if mode == "squash":
        return [img.resize((size, size), resample)]
    if mode == "pad":
        s = size / max(w, h)
        small = img.resize((max(1, round(w * s)), max(1, round(h * s))), resample)
        canvas = Image.new("RGB", (size, size), fill)
        canvas.paste(small, ((size - small.width) // 2, (size - small.height) // 2))
        return [canvas]
    s = size / min(w, h)
    big = img.resize((max(size, round(w * s)), max(size, round(h * s))), resample)
    bw, bh = big.size

    def square(x, y):
        return big.crop((x, y, x + size, y + size))

    center = square((bw - size) // 2, (bh - size) // 2)
    if mode == "crop":
        return [center]
    if mode == "multi":
        return make_views(img, "pad", size, fill, resample) + [square(0, 0), center, square(bw - size, bh - size)]
    raise ValueError(f"unknown mode {mode!r}")


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]+", "_", text).strip("_")


class Embedder:
    """One model. Loads weights only on a cache miss; caches image and query embeddings on disk."""

    def __init__(self, spec: ModelSpec | str):
        self.spec = SPECS[spec] if isinstance(spec, str) else spec
        self.dir = CACHE_DIR / _slug(self.spec.key)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.model = None

    # ---- loading -------------------------------------------------------------------------
    def load(self):
        if self.model is not None:
            return
        t0 = time.time()
        if self.spec.kind == "open_clip":
            import open_clip
            self.model, _, _ = open_clip.create_model_and_transforms(
                self.spec.name, pretrained=self.spec.pretrained, device=DEVICE, precision="fp16")
            self.tokenizer = open_clip.get_tokenizer(self.spec.name)
            cfg = open_clip.get_model_preprocess_cfg(self.model)
            size = cfg["size"]
            self.size = size if isinstance(size, int) else size[0]
            self.mean = np.array(cfg["mean"], np.float32)
            self.std = np.array(cfg["std"], np.float32)
            self.fill = tuple(int(round(m * 255)) for m in cfg["mean"])
            self.resample = Image.BILINEAR if cfg.get("interpolation") == "bilinear" else Image.BICUBIC
            n_visual = sum(p.numel() for p in self.model.visual.parameters())
            n_total = sum(p.numel() for p in self.model.parameters())
            self._update_meta({"params_image_M": round(n_visual / 1e6), "params_text_M": round((n_total - n_visual) / 1e6),
                               "input_size": self.size, "default_mode": default_mode(self.spec)})
        else:
            from sentence_transformers import SentenceTransformer
            from transformers.utils import logging as hf_logging
            hf_logging.disable_progress_bar()
            self.model = SentenceTransformer(self.spec.name, device=DEVICE, model_kwargs={"dtype": torch.bfloat16})
            n_total = sum(p.numel() for p in self.model.parameters())
            self._update_meta({"params_image_M": round(n_total / 1e6), "params_text_M": round(n_total / 1e6),
                               "input_size": "native (<=1.3MP)", "default_mode": "native"})
        self.model.eval()
        print(f"loaded {self.spec.key} in {time.time() - t0:.0f}s")

    def unload(self):
        self.model = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def _update_meta(self, values: dict):
        path = self.dir / "meta.json"
        meta = json.loads(path.read_text()) if path.exists() else {}
        meta.update(values)
        path.write_text(json.dumps(meta, indent=1))

    def meta(self) -> dict:
        path = self.dir / "meta.json"
        return json.loads(path.read_text()) if path.exists() else {}

    # ---- images --------------------------------------------------------------------------
    def images(self, images: pd.DataFrame, mode: str = "default", batch_size: int = 16,
               image_set: str = "main") -> np.ndarray:
        """[N, V, D] L2-normalized image embeddings (V = views per image: 1, or 4 for mode='multi')."""
        mode = default_mode(self.spec) if mode == "default" else mode
        path = self.dir / (f"img_{mode}.npz" if image_set == "main" else f"img_{mode}_{image_set}.npz")
        ids = list(images["id"])
        if path.exists():
            z = np.load(path, allow_pickle=False)
            if z["ids"].tolist() == ids:
                return z["emb"].astype(np.float32)
        self.load()
        if DEVICE == "cuda":
            torch.cuda.synchronize()
        t0 = time.time()
        if self.spec.kind == "open_clip":
            emb = self._encode_images_clip(list(images["path"]), mode, batch_size if mode != "multi" else batch_size // 4)
        else:
            assert mode == "native", "the MLLM embedder only has its native preprocessing"
            emb = self._encode_images_st(list(images["path"]))
        sec = (time.time() - t0) / len(ids)
        assert np.isfinite(emb).all(), f"non-finite embeddings from {self.spec.key} ({mode})"
        np.savez(path, ids=np.array(ids), emb=emb.astype(np.float16))
        if image_set == "main":
            self._update_meta({f"sec_per_image_{mode}": round(sec, 4), "dim": int(emb.shape[-1])})
        return emb

    @torch.no_grad()
    def _encode_images_clip(self, paths: list[str], mode: str, batch_size: int) -> np.ndarray:
        def prepare(path):
            views = make_views(Image.open(path).convert("RGB"), mode, self.size, self.fill, self.resample)
            arr = (np.stack([np.asarray(v, np.float32) / 255.0 for v in views]) - self.mean) / self.std
            return arr.transpose(0, 3, 1, 2)  # [V, 3, H, W]

        out = []
        with ThreadPoolExecutor(8) as pool:
            for i in range(0, len(paths), batch_size):
                batch = list(pool.map(prepare, paths[i:i + batch_size]))
                n_views = batch[0].shape[0]
                x = torch.from_numpy(np.concatenate(batch)).to(DEVICE, torch.float16)
                e = torch.nn.functional.normalize(self.model.encode_image(x).float(), dim=-1)
                out.append(e.view(len(batch), n_views, -1).cpu().numpy())
        return np.concatenate(out)

    def _encode_images_st(self, paths: list[str], batch_size: int = 4) -> np.ndarray:
        out = []
        for i in range(0, len(paths), batch_size):
            imgs = [Image.open(p).convert("RGB") for p in paths[i:i + batch_size]]
            out.append(self.model.encode(imgs, batch_size=batch_size, convert_to_numpy=True, normalize_embeddings=True))
        return np.concatenate(out)[:, None, :].astype(np.float32)

    # ---- text ----------------------------------------------------------------------------
    def texts(self, texts: list[str]) -> np.ndarray:
        """[Q, D] L2-normalized query embeddings, cached per exact string."""
        path = self.dir / "txt.npz"
        cache = {}
        if path.exists():
            z = np.load(path, allow_pickle=False)
            cache = dict(zip(z["texts"].tolist(), z["emb"]))
        missing = [t for t in dict.fromkeys(texts) if t not in cache]
        if missing:
            self.load()
            cache.update(zip(missing, self._encode_texts(missing)))
            np.savez(path, texts=np.array(list(cache)), emb=np.stack(list(cache.values())))
        return np.stack([cache[t] for t in texts]).astype(np.float32)

    @torch.no_grad()
    def _encode_texts(self, texts: list[str]) -> np.ndarray:
        if self.spec.kind == "open_clip":
            e = self.model.encode_text(self.tokenizer(texts).to(DEVICE)).float()
            return torch.nn.functional.normalize(e, dim=-1).cpu().numpy()
        return self.model.encode(texts, prompt=QWEN_QUERY_PROMPT, convert_to_numpy=True, normalize_embeddings=True)


def similarity(query_emb: np.ndarray, image_emb: np.ndarray) -> np.ndarray:
    """Cosine similarity [Q, N]. With several views per image, an image scores its best view."""
    return np.einsum("qd,nvd->qnv", query_emb, image_emb).max(axis=-1)


def cpu_query_latency(spec: ModelSpec | str, queries: list[str], threads: int = 4) -> float:
    """Median ms to embed one query on CPU (the bot's query path on a small server)."""
    spec = SPECS[spec] if isinstance(spec, str) else spec
    old_threads = torch.get_num_threads()
    torch.set_num_threads(threads)
    try:
        if spec.kind == "open_clip":
            import open_clip
            model = open_clip.create_model(spec.name, pretrained=spec.pretrained, device="cpu").eval()
            model.visual = None  # only the text tower is needed at query time
            tok = open_clip.get_tokenizer(spec.name)

            def encode(q):
                return model.encode_text(tok([q]))
        else:
            from sentence_transformers import SentenceTransformer
            model = SentenceTransformer(spec.name, device="cpu")

            def encode(q):
                return model.encode([q], prompt=QWEN_QUERY_PROMPT)
        times = []
        with torch.no_grad():
            encode(queries[0])  # warm-up
            for q in queries:
                t0 = time.perf_counter()
                encode(q)
                times.append(time.perf_counter() - t0)
        return 1000 * float(np.median(times))
    finally:
        torch.set_num_threads(old_threads)
        del model
        gc.collect()


# ----------------------------------------------------------------------------------- OCR + text

def _ocr_engine(engine: str):
    """Returns f(path) -> [[text, confidence], ...] for a RapidOCR (PP-OCR, ONNX, CPU) model."""
    if engine == "ppocrv4_ch":  # rapidocr_onnxruntime's default model: Chinese + English
        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()
        return lambda p: [[r[1], round(float(r[2]), 3)] for r in (ocr(p)[0] or [])]
    if engine == "ppocrv5_en":
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        ocr = RapidOCR(params={"Rec.lang_type": LangRec.EN, "Rec.ocr_version": OCRVersion.PPOCRV5,
                               "Rec.model_type": ModelType.MOBILE})

        def run(p):
            out = ocr(p)
            return [[t, round(float(s), 3)] for t, s in zip(out.txts or [], out.scores or [])]
        return run
    raise ValueError(engine)


def run_ocr(images: pd.DataFrame, engine: str = "ppocrv5_en") -> dict[str, list]:
    """OCR every image (cached). Returns id -> [[text, confidence], ...] in detector order.

    ppocrv5_en - English PP-OCRv5 recognizer (default)
    ppocrv4_ch - the Chinese+English model RapidOCR ships by default; it tends to glue English
                 words together ("PitofSaron"), which breaks word search
    """
    path = CACHE_DIR / f"ocr_{engine}.json"
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = [(i, p) for i, p in zip(images["id"], images["path"]) if i not in cache]
    if todo:
        ocr = _ocr_engine(engine)
        t0 = time.time()
        for n, (img_id, img_path) in enumerate(todo, 1):
            cache[img_id] = ocr(img_path)
            if n % 25 == 0 or n == len(todo):
                path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                print(f"OCR {n}/{len(todo)} ({(time.time() - t0) / n:.2f}s/image)")
    return cache


def ocr_text(ocr: dict[str, list], ids, min_conf: float = 0.5) -> list[str]:
    """One searchable string per image from OCR boxes above a confidence threshold."""
    return [" \n".join(t for t, c in ocr.get(i, []) if c >= min_conf) for i in ids]


CAPTION_PROMPT = (
    "You are indexing screenshots posted in a gaming Discord server so people can search for them later. "
    "Describe this image in 2-4 sentences: which game it is from (if it is a video game), the location or "
    "setting, characters, creatures or bosses (name them if you recognize them), what is happening, and notable "
    "user-interface elements (for example a damage meter, achievement popup, party list, chat window or menu). "
    "Then write a line starting with 'Text:' that transcribes the most important readable text, or 'Text: none'."
)


def run_captions(images: pd.DataFrame, model_id: str = "Qwen/Qwen3-VL-4B-Instruct", batch_size: int = 4,
                 max_pixels: int = 1280 * 32 * 32) -> dict[str, str]:
    """'Generated descriptions': caption every image with a small vision-language model (cached)."""
    path = CACHE_DIR / f"captions_{_slug(model_id.split('/')[-1])}.json"
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = [(i, p) for i, p in zip(images["id"], images["path"]) if i not in cache]
    if not todo:
        return cache
    from transformers import AutoProcessor, Qwen3VLForConditionalGeneration
    processor = AutoProcessor.from_pretrained(model_id)
    processor.tokenizer.padding_side = "left"  # batched generation
    model = Qwen3VLForConditionalGeneration.from_pretrained(model_id, dtype=torch.bfloat16, device_map=DEVICE).eval()

    def load(p):
        img = Image.open(p).convert("RGB")
        if img.width * img.height > max_pixels:
            s = (max_pixels / (img.width * img.height)) ** 0.5
            img = img.resize((int(img.width * s), int(img.height * s)), Image.BICUBIC)
        return img

    t0 = time.time()
    for n in range(0, len(todo), batch_size):
        batch = todo[n:n + batch_size]
        convs = [[{"role": "user", "content": [{"type": "image", "image": load(p)},
                                               {"type": "text", "text": CAPTION_PROMPT}]}] for _, p in batch]
        inputs = processor.apply_chat_template(convs, tokenize=True, add_generation_prompt=True, return_dict=True,
                                               return_tensors="pt", padding=True).to(DEVICE)
        with torch.no_grad():
            out = model.generate(**inputs, max_new_tokens=256, do_sample=False)
        texts = processor.batch_decode(out[:, inputs["input_ids"].shape[1]:], skip_special_tokens=True)
        cache.update({img_id: t.strip() for (img_id, _), t in zip(batch, texts)})
        done = n + len(batch)
        if done % 20 < batch_size or done == len(todo):
            path.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
            print(f"captions {done}/{len(todo)} ({(time.time() - t0) / done:.2f}s/image)")
    del model
    gc.collect()
    torch.cuda.empty_cache()
    return cache


class DenseTextIndex:
    """Embed one text per image (e.g. captions) with a text embedding model; cosine search. Cached."""

    def __init__(self, docs: list[str], name: str, model_id: str = "Qwen/Qwen3-Embedding-0.6B",
                 instruction: str = "Given a short search query, retrieve descriptions of matching screenshots"):
        self.model_id, self.model = model_id, None
        self.prompt = f"Instruct: {instruction}\nQuery: "
        self.dir = CACHE_DIR / _slug(model_id.split("/")[-1])
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"docs_{name}.npz"
        if path.exists() and np.load(path)["docs"].tolist() == docs:
            self.doc_emb = np.load(path)["emb"]
        else:
            self.doc_emb = self._model().encode(docs, batch_size=16, normalize_embeddings=True, convert_to_numpy=True)
            np.savez(path, docs=np.array(docs), emb=self.doc_emb)

    def _model(self):
        if self.model is None:
            from sentence_transformers import SentenceTransformer
            from transformers.utils import logging as hf_logging
            hf_logging.disable_progress_bar()
            self.model = SentenceTransformer(self.model_id, device=DEVICE)
        return self.model

    def scores(self, queries: list[str]) -> np.ndarray:
        path = self.dir / "queries.npz"
        cache = dict(zip(np.load(path)["texts"].tolist(), np.load(path)["emb"])) if path.exists() else {}
        missing = [q for q in dict.fromkeys(queries) if q not in cache]
        if missing:
            cache.update(zip(missing, self._model().encode(missing, prompt=self.prompt, normalize_embeddings=True,
                                                           convert_to_numpy=True)))
            np.savez(path, texts=np.array(list(cache)), emb=np.stack(list(cache.values())))
        return np.stack([cache[q] for q in queries]) @ self.doc_emb.T


STOPWORDS = set("a an and are as at be by for from has have i in is it its me my of on or s so that the this to "
                "was were with you your".split())


def tokenize(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS]


def trigrams(text: str) -> list[str]:
    """Character trigrams per word: tolerant of OCR mistakes like 'Gruu1' for 'Gruul'."""
    return [f"#{w}#"[i:i + 3] for w in tokenize(text) for i in range(len(w))]


class TextIndex:
    """BM25 over one text document per image (OCR output, captions, ...)."""

    def __init__(self, docs: list[str], analyzer=tokenize):
        from rank_bm25 import BM25Okapi
        self.analyzer = analyzer
        self.bm25 = BM25Okapi([analyzer(d) or ["<empty>"] for d in docs])

    def scores(self, queries: list[str]) -> np.ndarray:
        return np.stack([self.bm25.get_scores(self.analyzer(q)) for q in queries])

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


# --------------------------------------------------------------------------------------- metrics

def evaluate(scores: np.ndarray, images: pd.DataFrame, queries: pd.DataFrame) -> pd.DataFrame:
    """Per-query metrics for a [Q, N] score matrix (higher = more relevant).

    hit@1 / hit@5 - is a correct image the top result / anywhere on the first page of 5?
    p@5           - share of the first page that's correct, capped by how many correct images exist
    mrr           - 1 / rank of the first correct image
    ap            - average precision over the full ranking (mAP when averaged over queries)
    """
    ids = images["id"].to_numpy()
    order = np.argsort(-scores, axis=1, kind="stable")
    rows = []
    for qi, rel in enumerate(queries["relevant_ids"]):
        hits = np.isin(ids[order[qi]], list(rel))
        ranks = np.flatnonzero(hits) + 1
        rows.append({
            "hit@1": float(hits[0]),
            "hit@5": float(hits[:5].any()),
            "p@5": hits[:5].sum() / min(5, len(rel)),
            "mrr": 1.0 / ranks[0],
            "ap": float(np.mean(np.arange(1, len(ranks) + 1) / ranks)),
        })
    return pd.DataFrame(rows, index=queries.index)


def summarize(per_query: dict[str, pd.DataFrame], queries: pd.DataFrame, metric: str = "ap") -> pd.DataFrame:
    """Rows = configurations, columns = query categories, plus the macro average over categories."""
    table = {}
    for name, df in per_query.items():
        by_cat = df[metric].groupby(queries["category"]).mean()
        by_cat["ALL"] = by_cat.mean()
        table[name] = by_cat
    cols = [c for c in ["visual", "ui", "entity", "game", "jargon", "known_item", "text"] if c in by_cat.index] + ["ALL"]
    return pd.DataFrame(table).T[cols]


# ----------------------------------------------------------------------------------------- charts

# Reference palette from the dataviz guidelines: ink/chrome tokens, accent + de-emphasis, 3 series hues.
SURFACE, INK, INK_2, MUTED, AXIS = "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#c3c2b7"
ACCENT, DEEMPH = "#2a78d6", "#c3c2b7"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]


def apply_chart_style():
    plt.rcParams.update({
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
        "font.family": "sans-serif", "font.sans-serif": ["Segoe UI", "DejaVu Sans"], "font.size": 9,
        "text.color": INK, "axes.labelcolor": INK_2, "xtick.color": MUTED, "ytick.color": INK_2,
        "axes.edgecolor": AXIS, "axes.linewidth": 0.8, "axes.spines.top": False, "axes.spines.right": False,
        "axes.titlesize": 10.5, "axes.titleweight": "semibold", "axes.titlelocation": "left",
        "axes.titlecolor": INK, "figure.dpi": 110,
    })


def bar_chart(values: pd.Series, title: str, xlabel: str, highlight=(), ax=None, xmax=None):
    """Horizontal bars, best on top. Highlighted rows get the accent color, the rest stay gray."""
    values = values.sort_values()
    if ax is None:
        _, ax = plt.subplots(figsize=(6.4, 0.27 * len(values) + 0.8))
    colors = [ACCENT if k in highlight else DEEMPH for k in values.index]
    ax.barh(values.index, values.to_numpy(), height=0.62, color=colors)
    top = xmax or values.max() * 1.12
    for y, v in enumerate(values.to_numpy()):
        ax.text(v + top * 0.01, y, f"{v:.2f}", va="center", fontsize=8, color=INK_2)
    ax.set_xlim(0, top)
    ax.set_xlabel(xlabel)
    ax.set_title(title)
    ax.tick_params(axis="y", length=0)
    ax.spines["left"].set_visible(False)
    return ax


def line_chart(df: pd.DataFrame, title: str, xlabel: str, ylabel: str, ax=None, ylim=(0, 1.02)):
    """One line per column (max 3), x = index. Legend + direct labels at the line ends."""
    if ax is None:
        _, ax = plt.subplots(figsize=(6.4, 3.4))
    for color, col in zip(SERIES, df.columns):
        ax.plot(df.index, df[col], color=color, lw=2, marker="o", ms=6, mec=SURFACE, mew=2,
                solid_capstyle="round", label=col)
        ax.annotate(f"{df[col].iloc[-1]:.2f}", (df.index[-1], df[col].iloc[-1]), xytext=(6, 0),
                    textcoords="offset points", va="center", fontsize=8, color=INK_2)
    ax.set_ylim(*ylim)
    ax.grid(axis="y", color="#e1e0d9", lw=0.8)
    ax.set_axisbelow(True)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    ax.legend(frameon=False, fontsize=8, loc="lower left")
    return ax


# -------------------------------------------------------------------------------------- galleries

_thumbs: dict[str, Image.Image] = {}


def _thumb(path: str) -> Image.Image:
    if path not in _thumbs:
        im = Image.open(path).convert("RGB")
        im.thumbnail((400, 225))
        _thumbs[path] = im
    return _thumbs[path]


def _show_as_jpeg(fig, quality: int = 82):
    """Photo grids are much smaller as JPEG than PNG; keeps the notebook file reasonable."""
    from IPython.display import Image as IPImage, display
    buf = io.BytesIO()
    fig.savefig(buf, format="jpeg", dpi=fig.dpi, pil_kwargs={"quality": quality})
    plt.close(fig)
    display(IPImage(data=buf.getvalue(), format="jpeg"))


def show_grid(rows: pd.DataFrame, ncols: int = 4, caption=lambda r: r["id"]):
    """Thumbnail grid for some rows of the images table."""
    nrows = -(-len(rows) // ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(2.7 * ncols, 1.95 * nrows), squeeze=False)
    for ax in axes.flat:
        ax.set_axis_off()
    for ax, (_, r) in zip(axes.flat, rows.iterrows()):
        ax.imshow(_thumb(r["path"]))
        ax.set_title(caption(r), fontsize=6.5, loc="center", fontweight="normal")
    fig.tight_layout()
    _show_as_jpeg(fig)


def show_top(query: str, rows: dict[str, np.ndarray], images: pd.DataFrame, relevant=frozenset(), k: int = 5,
             show_scores: bool = True):
    """One row of top-k thumbnails per configuration. Green border = correct, red = wrong."""
    fig, axes = plt.subplots(len(rows), k, figsize=(2.6 * k, 1.65 * len(rows) + 0.4), squeeze=False)
    for r, (label, scores) in enumerate(rows.items()):
        for c, j in enumerate(np.argsort(-scores)[:k]):
            ax = axes[r, c]
            ax.imshow(_thumb(images["path"].iat[j]))
            ax.set_xticks([])
            ax.set_yticks([])
            img_id = images["id"].iat[j]
            for side in ax.spines.values():
                side.set_visible(True)
                if relevant:
                    side.set_edgecolor("#2e9e44" if img_id in relevant else "#d1453b")
                    side.set_linewidth(3.5)
            ax.set_title(f"{img_id} ({scores[j]:.2f})" if show_scores else f"#{c + 1}  {img_id}", fontsize=6.5,
                         loc="center", fontweight="normal")
        axes[r, 0].set_ylabel(label, fontsize=8, rotation=0, ha="right", va="center", labelpad=8)
    n_rel = f"   [{len(relevant)} correct image{'s' if len(relevant) != 1 else ''} in the set]" if relevant else ""
    fig.suptitle(f'"{query}"{n_rel}', fontsize=10, x=0.02, ha="left")
    fig.tight_layout()
    _show_as_jpeg(fig)
