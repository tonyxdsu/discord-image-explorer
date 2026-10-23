# Screenshot search eval

Feasibility check from when this project was planned as a Discord bot: can off-the-shelf image–text models
find gaming screenshots such as World of Warcraft / FFXIV screenshots from plain-English searches?

Start with **[`screenshot_search_eval.ipynb`](screenshot_search_eval.ipynb)**. It's already executed, so
you can read the results without running anything. The project is now a local image explorer; the notebook still says "bot",
and its retrieval findings carry over unchanged.

## Files

| Path | What |
|---|---|
| `screenshot_search_eval.ipynb` | The experiment: model comparison, preprocessing, OCR, captions, scale test, cost |
| `search_eval.py` | Helpers the notebook imports: model wrappers with embedding caches, OCR, metrics, galleries |
| `collect_images.py` | How the screenshots were gathered (DuckDuckGo image search + perceptual-hash de-dup) |
| `data/labels.csv` | 408 kept images: game, hand-written description, tags, visible text, source URLs |
| `data/queries.csv` | 190 test queries in 7 categories, each with its ground truth (tag rule or image ids) |
| `data/query_rewrites.csv` | LLM-style rewrites of the slang and name queries, used by the query-expansion test |
| `data/images/` | The 408 labeled screenshots (not for redistribution, see below) |
| `data/distractors/` | Unlabeled extra screenshots, only used for the scale test |
| `cache/` | Embeddings, OCR output, captions, latency numbers. Delete to recompute. |

## Running it

```bash
# In eval/, with a Python 3.11 environment that has a CUDA build of PyTorch.
python -m jupyter lab
```

In VS Code, pick the **Python (search-images-bot)** kernel. With `cache/` present the notebook runs
in under a minute without touching the GPU. From scratch it needs the GPU and downloads about 60 GB
of model weights into `~/.cache/huggingface`. Most of that is the large models; the notebook
recommends a ~4 GB one.

## About the data

The screenshots come from public web pages (Reddit previews, wikis, news sites, guides) found through
image search. Claude (the AI assistant that built this eval) vetted and labeled them by looking at
each image, so there was one annotator and no second opinion. They're copyrighted by their owners and their game publishers, and
they're only here for private evaluation: don't commit them to a public repo (`.gitignore` already
excludes them). `labels.csv` keeps every image's source URL.
