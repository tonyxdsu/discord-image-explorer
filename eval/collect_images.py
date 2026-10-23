"""Collect candidate WoW / FFXIV screenshots for the search-quality eval.

Runs a list of image searches (DuckDuckGo via the `ddgs` package), keeps results that look like
screenshots (landscape, >= 800 px wide), de-duplicates them with a perceptual hash, and saves them to
data/candidates/<id>.jpg with provenance in data/candidates.csv.

Candidates were then vetted by hand (non-screenshots, watermarked thumbnails, near-duplicates removed)
and labeled; the result is data/images/ + data/labels.csv. Re-running this script will not reproduce
the exact same set because search results change over time.

With --distractors it instead runs broad WoW / FFXIV searches and saves unlabeled, unvetted screenshots
to data/distractors/ (smaller JPEGs). They are only used to make the corpus bigger for queries whose
answer is one specific labeled image (known-item / text queries).

Usage:  python -I collect_images.py [--only GROUP ...] [--distractors]
"""

import argparse
import csv
import io
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import requests
from ddgs import DDGS
from PIL import Image

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "data" / "candidates"
MANIFEST = HERE / "data" / "candidates.csv"

# (game, group, search query, how many candidates to keep)
SEARCHES = [
    # --- World of Warcraft -------------------------------------------------------------------
    ("wow", "raidkill", "world of warcraft guild boss kill screenshot reddit", 10),
    ("wow", "raidfight", "world of warcraft mythic raid boss fight screenshot", 10),
    ("wow", "lichking", "world of warcraft lich king screenshot", 6),
    ("wow", "illidan", "world of warcraft illidan stormrage screenshot", 5),
    ("wow", "ragnaros", "world of warcraft ragnaros screenshot", 5),
    ("wow", "onyxia", "world of warcraft onyxia screenshot", 4),
    ("wow", "deathwing", "world of warcraft deathwing screenshot", 4),
    ("wow", "sylvanas", "world of warcraft sylvanas screenshot", 4),
    ("wow", "stormwind", "stormwind city world of warcraft screenshot", 6),
    ("wow", "orgrimmar", "orgrimmar world of warcraft screenshot", 6),
    ("wow", "dalaran", "dalaran world of warcraft screenshot", 5),
    ("wow", "valdrakken", "valdrakken world of warcraft screenshot", 4),
    ("wow", "murloc", "world of warcraft murloc screenshot", 4),
    ("wow", "landscape", "world of warcraft landscape screenshot reddit", 12),
    ("wow", "snow", "world of warcraft northrend snow screenshot", 5),
    ("wow", "underwater", "world of warcraft vashj'ir underwater screenshot", 4),
    ("wow", "desert", "world of warcraft tanaris desert screenshot", 4),
    ("wow", "dragonmount", "world of warcraft dragon mount screenshot", 7),
    ("wow", "mount", "world of warcraft rare mount screenshot reddit", 6),
    ("wow", "transmog", "world of warcraft transmog screenshot reddit", 10),
    ("wow", "achievement", "world of warcraft achievement earned screenshot", 6),
    ("wow", "loot", "world of warcraft legendary item drop screenshot", 6),
    ("wow", "dmgmeter", "details damage meter world of warcraft screenshot", 5),
    ("wow", "mplus", "world of warcraft mythic plus completed screenshot", 5),
    ("wow", "ui", "world of warcraft ui setup screenshot elvui", 5),
    ("wow", "chat", "world of warcraft trade chat screenshot funny", 6),
    ("wow", "death", "world of warcraft spirit healer ghost screenshot", 5),
    ("wow", "hardcore", "wow classic hardcore death screenshot", 4),
    ("wow", "charcreate", "world of warcraft character creation screen screenshot", 4),
    ("wow", "classic", "wow classic screenshot reddit", 6),
    ("wow", "housing", "world of warcraft player housing screenshot", 6),
    ("wow", "fishing", "world of warcraft fishing screenshot", 3),
    ("wow", "pvp", "world of warcraft arena pvp screenshot", 4),
    ("wow", "wcl", "warcraft logs parse screenshot", 4),
    ("wow", "gnome", "world of warcraft gnome screenshot", 3),
    ("wow", "tauren", "world of warcraft tauren screenshot", 3),
    # Second pass: "world of warcraft X" sometimes returns maps of the (real) world, so re-query
    # the groups that came back empty with "wow" phrasing, plus a few UI types.
    ("wow", "dragonriding", "wow dragonriding skyriding drake mount screenshot", 7),
    ("wow", "arthas", "wow lich king arthas fight icecrown citadel screenshot", 6),
    ("wow", "legendary", "wow legendary item loot screenshot reddit", 6),
    ("wow", "auctionhouse", "wow auction house ui screenshot", 3),
    ("wow", "wipe", "wow raid wipe everyone dead screenshot", 4),
    ("wow", "lichking2", "lich king boss fight wrath classic screenshot", 5),
    ("ffxiv", "gridania2", "new gridania ffxiv city screenshot", 4),
    # --- Final Fantasy XIV -------------------------------------------------------------------
    ("ffxiv", "gpose", "ffxiv gpose screenshot reddit", 12),
    ("ffxiv", "glamour", "ffxiv glamour screenshot reddit", 10),
    ("ffxiv", "housing", "ffxiv housing interior screenshot", 10),
    ("ffxiv", "clearparty", "ffxiv savage clear party screenshot", 8),
    ("ffxiv", "raidfight", "ffxiv savage raid boss fight screenshot", 10),
    ("ffxiv", "limsa", "limsa lominsa ffxiv screenshot", 5),
    ("ffxiv", "gridania", "gridania ffxiv screenshot", 5),
    ("ffxiv", "uldah", "ul'dah ffxiv screenshot", 5),
    ("ffxiv", "ishgard", "ishgard ffxiv screenshot", 5),
    ("ffxiv", "crystarium", "crystarium ffxiv screenshot", 4),
    ("ffxiv", "sharlayan", "old sharlayan ffxiv screenshot", 4),
    ("ffxiv", "tuliyollal", "tuliyollal ffxiv screenshot", 4),
    ("ffxiv", "chocobo", "ffxiv chocobo screenshot", 6),
    ("ffxiv", "moogle", "ffxiv moogle screenshot", 5),
    ("ffxiv", "cactuar", "ffxiv cactuar screenshot", 3),
    ("ffxiv", "bahamut", "ffxiv bahamut screenshot", 4),
    ("ffxiv", "primal", "ffxiv ifrit shiva titan primal fight screenshot", 6),
    ("ffxiv", "landscape", "ffxiv landscape screenshot reddit", 12),
    ("ffxiv", "mount", "ffxiv mount screenshot reddit", 6),
    ("ffxiv", "partyfinder", "ffxiv party finder screenshot", 5),
    ("ffxiv", "dutycomplete", "ffxiv duty complete screenshot", 4),
    ("ffxiv", "crafting", "ffxiv crafting screenshot", 4),
    ("ffxiv", "charcreate", "ffxiv character creation screenshot", 5),
    ("ffxiv", "goldsaucer", "ffxiv gold saucer screenshot", 4),
    ("ffxiv", "chat", "ffxiv chat log screenshot funny", 5),
    ("ffxiv", "lalafell", "ffxiv lalafell screenshot", 3),
    ("ffxiv", "miqote", "ffxiv miqo'te screenshot", 3),
    ("ffxiv", "viera", "ffxiv viera screenshot", 3),
    ("ffxiv", "hrothgar", "ffxiv hrothgar screenshot", 3),
    ("ffxiv", "aura", "ffxiv au ra screenshot", 3),
    ("ffxiv", "yshtola", "ffxiv y'shtola screenshot", 3),
    ("ffxiv", "twins", "ffxiv alphinaud alisaie screenshot", 3),
    ("ffxiv", "emet", "ffxiv emet-selch screenshot", 3),
    ("ffxiv", "fishing", "ffxiv fishing screenshot", 3),
    ("ffxiv", "wedding", "ffxiv ceremony of eternal bonding screenshot", 3),
    ("ffxiv", "dpsmeter", "ffxiv act dps meter overlay screenshot", 4),
    ("ffxiv", "fflogs", "fflogs parse screenshot", 3),
    ("ffxiv", "snow", "ffxiv coerthas snow screenshot", 4),
    ("ffxiv", "beach", "ffxiv costa del sol beach screenshot", 3),
    ("ffxiv", "night", "ffxiv night sky stars screenshot", 3),
    # --- Distractors: real photos and other games (a real server has these too) ------------
    ("other", "photo-cat", "cat photo", 3),
    ("other", "photo-dog", "dog photo", 3),
    ("other", "photo-food", "pizza photo", 2),
    ("other", "photo-beach", "sunset beach photo", 2),
    ("other", "photo-snow", "snowy mountain photo", 2),
    ("other", "photo-setup", "gaming pc desk setup photo", 2),
    ("other", "eldenring", "elden ring screenshot", 3),
    ("other", "gw2", "guild wars 2 screenshot", 3),
    ("other", "genshin", "genshin impact screenshot", 2),
    ("other", "diablo4", "diablo 4 screenshot", 2),
    ("other", "minecraft", "minecraft screenshot", 2),
    ("other", "lostark", "lost ark screenshot", 2),
]

# Broad searches for the unlabeled distractor pool (--distractors).
DISTRACTOR_SEARCHES = [("wow", f"d{i:02d}", q, 40) for i, q in enumerate([
    "wow screenshot reddit", "world of warcraft screenshot 2024", "wow raid boss screenshot",
    "wow dungeon screenshot", "wow ui screenshot reddit", "wow guild group screenshot",
    "wow mount collection screenshot", "wow pet battle screenshot", "wow class hall screenshot",
    "wow garrison screenshot", "wow legion screenshot", "wow shadowlands screenshot",
    "wow dragonflight screenshot", "wow the war within screenshot", "wow midnight screenshot",
    "cataclysm classic screenshot", "wow mists of pandaria screenshot", "wrath classic screenshot",
    "wow burning crusade screenshot", "wow battleground screenshot", "wow zone screenshot",
    "wow funny screenshot", "wow bug glitch screenshot", "wow character screenshot", "wow city screenshot",
])] + [("ffxiv", f"d{i:02d}", q, 40) for i, q in enumerate([
    "ffxiv screenshot reddit", "ffxiv screenshot 2024", "ffxiv dungeon screenshot", "ffxiv trial screenshot",
    "ffxiv raid screenshot", "ffxiv ui screenshot", "ffxiv gpose reddit", "ffxiv glamour reddit",
    "ffxiv housing exterior screenshot", "ffxiv minion screenshot", "ffxiv dawntrail screenshot",
    "ffxiv endwalker screenshot", "ffxiv shadowbringers screenshot", "ffxiv stormblood screenshot",
    "ffxiv heavensward screenshot", "ffxiv a realm reborn screenshot", "ffxiv pvp crystalline conflict",
    "ffxiv island sanctuary screenshot", "ffxiv bozja eureka screenshot", "ffxiv deep dungeon screenshot",
    "ffxiv cutscene screenshot", "ffxiv funny screenshot", "ffxiv bug glitch screenshot",
    "ffxiv character screenshot", "ffxiv city screenshot",
])]

# Thumbnails / reposts that are rarely clean screenshots.
SKIP_DOMAINS = ("ytimg.com", "youtube.com", "pinimg.com", "pinterest.", "alamy.", "shutterstock.",
                "gettyimages.", "dreamstime.", "istockphoto.", "deviantart.", "artstation.")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/141.0 Safari/537.36"}
MAX_SIDE = 2560          # downscale anything bigger (ultrawide 4K etc.)
FIELDS = ["id", "game", "group", "query", "title", "page_url", "image_url", "width", "height", "dhash"]


def dhash(img: Image.Image) -> int:
    """64-bit difference hash, good enough to catch resized / recompressed duplicates."""
    g = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = g.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def plausible(result: dict) -> bool:
    try:
        w, h = int(result.get("width", 0)), int(result.get("height", 0))
    except ValueError:
        return False
    host = urlparse(result.get("image", "")).netloc.lower()
    if any(d in host for d in SKIP_DOMAINS):
        return False
    return w >= 800 and h >= 400 and 1.2 <= w / h <= 2.6


def download(url: str, max_side: int = MAX_SIDE):
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200 or len(r.content) > 25_000_000:
            return None
        img = Image.open(io.BytesIO(r.content))
        img.load()
        img = img.convert("RGB")
    except Exception:
        return None
    if img.width < 640 or img.height < 360:
        return None
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return img


def read_manifest(path: Path) -> list:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def search(query: str, max_results: int = 60) -> list:
    for attempt in range(4):
        try:
            return DDGS().images(query, region="us-en", safesearch="moderate", max_results=max_results)
        except Exception as e:  # rate limit / transient
            wait = 10 * (attempt + 1)
            print(f"  search failed ({e.__class__.__name__}: {e}); retrying in {wait}s")
            time.sleep(wait)
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="only run these groups (game-group, e.g. wow-lichking)")
    ap.add_argument("--distractors", action="store_true", help="collect the unlabeled distractor pool")
    args = ap.parse_args()

    if args.distractors:
        searches, out_dir, manifest, max_side, quality = (
            DISTRACTOR_SEARCHES, HERE / "data" / "distractors", HERE / "data" / "distractors.csv", 1280, 85)
    else:
        searches, out_dir, manifest, max_side, quality = SEARCHES, OUT_DIR, MANIFEST, MAX_SIDE, 92
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = read_manifest(manifest)
    # De-duplicate against everything collected so far (labeled candidates included), so a distractor
    # can never be a copy of an image some query is looking for.
    known = rows + (read_manifest(MANIFEST) if args.distractors else [])
    seen_urls = {r["image_url"] for r in known}
    seen_hashes = [int(r["dhash"]) for r in known]
    done_groups = {(r["game"], r["group"]) for r in rows}

    for game, group, query, n_keep in searches:
        if args.only and f"{game}-{group}" not in args.only:
            continue
        if (game, group) in done_groups and not args.only:
            continue
        results = [r for r in search(query) if plausible(r) and r["image"] not in seen_urls]
        print(f"[{game}-{group}] '{query}': {len(results)} plausible results")

        with ThreadPoolExecutor(max_workers=8) as pool:
            images = list(pool.map(lambda r: download(r["image"], max_side), results[: n_keep * 3]))

        kept = 0
        existing = sum(1 for r in rows if r["game"] == game and r["group"] == group)
        for res, img in zip(results, images):
            if img is None or kept >= n_keep:
                continue
            h = dhash(img)
            if any(bin(h ^ s).count("1") <= 6 for s in seen_hashes):
                continue
            img_id = f"{game}-{group}-{existing + kept + 1:02d}"
            img.save(out_dir / f"{img_id}.jpg", quality=quality)
            seen_hashes.append(h)
            seen_urls.add(res["image"])
            rows.append({"id": img_id, "game": game, "group": group, "query": query,
                         "title": res.get("title", ""), "page_url": res.get("url", ""),
                         "image_url": res["image"], "width": img.width, "height": img.height,
                         "dhash": h})
            kept += 1
        print(f"  kept {kept}")

        with open(manifest, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)
        time.sleep(3)  # be polite to the search endpoint

    print(f"done: {len(rows)} images in {out_dir}")


if __name__ == "__main__":
    main()
