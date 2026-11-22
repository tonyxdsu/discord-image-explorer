"""Check an imported and indexed library against the export it came from.

    python -m tools.check_library <export folder> --data-dir <data folder> [--indexed]

It prints counts, ids and yes/no answers only: never a file name, a user name or message text,
so it is safe to run on a private chat. The image attachments are counted here straight from
the JSON, without the importer's code, so the two can disagree.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from app.importer import read_export
from app.library import Library

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("export_folder")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--indexed", action="store_true", help="also check the embeddings and the OCR text")
    args = parser.parse_args()

    library = Library(args.data_dir).open()  # opening brings a library from an earlier version up to date
    failures = 0

    def check(label: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"  [{'ok' if ok else 'FAIL'}] {label}{': ' + detail if detail else ''}")

    skipped = 0
    for json_path in sorted(Path(args.export_folder).glob("*.json")):
        export = read_export(json_path)
        if export is None:  # not an export, or one cut off mid-write; the importer ignores it too
            skipped += 1
            continue
        chat_id = int(export["channel"]["id"])
        print(f"Chat {chat_id}")
        top_level = [a for m in export["messages"] for a in m["attachments"]]
        forwarded = [a for m in export["messages"] for a in (m.get("forwardedMessage") or {}).get("attachments", [])]
        listed = [a for a in top_level + forwarded if a["fileName"].lower().endswith(IMAGE_SUFFIXES)]
        kinds = Counter(a["fileName"].rpartition(".")[2].lower() for a in listed)
        print(f"  the JSON lists {len(listed)} image attachments {dict(kinds)}, "
              f"{sum(a in forwarded for a in listed)} of them inside forwarded messages")

        with library.db() as con:
            in_library = {row[0] for row in con.execute("SELECT id FROM messages WHERE chat_id = ?", (chat_id,))}
            images = con.execute("SELECT * FROM images WHERE chat_id = ?", (chat_id,)).fetchall()
            html = con.execute("SELECT file FROM html_exports WHERE chat_id = ?", (chat_id,)).fetchone()
        # A chat can also hold messages and images from another folder, so the library may have more.
        in_json = {int(m["id"]) for m in export["messages"]}
        check("every message in the JSON is in the library, and messageCount agrees",
              in_json <= in_library and export["messageCount"] == len(export["messages"]),
              f"{len(in_json & in_library)} of {len(in_json)}; the library holds {len(in_library)} for this chat")
        missing = sorted({int(a["id"]) for a in listed} - {r["id"] for r in images})
        check("every image attachment in the JSON is in the library", not missing,
              f"{len(listed) - len(missing)} of {len(listed)}; the library holds {len(images)} for this chat")
        if missing:
            print(f"       attachment ids not imported: {missing}")
        no_file = [r["id"] for r in images if not library.image_file(r["export_dir"], r["file_path"]).is_file()]
        no_thumb = [r["id"] for r in images if not (library.dir / r["thumb_path"]).is_file()]
        check("every file_path exists", not no_file, f"missing for ids {no_file}" if no_file else f"{len(images)} files")
        check("every thumb_path exists", not no_thumb, f"missing for ids {no_thumb}" if no_thumb else f"{len(images)} files")
        check("every image has a width and a height", all(r["width"] > 0 and r["height"] > 0 for r in images))
        print(f"  HTML export found: {'yes' if html else 'no'}")

    counts = library.counts()
    print(f"Library totals: {counts}")
    strays = len(list(library.thumbs_dir.glob("*"))) - counts["images"]
    check("the thumbs folder holds exactly one file per image", strays == 0, f"{strays:+d} files" if strays else "")

    if args.indexed:
        import numpy as np
        print("Index")
        with library.db() as con:
            rows = [r[0] for r in con.execute("SELECT embedding_row FROM images")]
            no_text = con.execute("SELECT COUNT(*) FROM images WHERE ocr_text IS NULL").fetchone()[0]
            with_text = con.execute("SELECT COUNT(*) FROM images WHERE ocr_text != ''").fetchone()[0]
        embeddings = np.load(library.embeddings_path)
        check("embeddings.npy has one 1024-value row per image", embeddings.shape == (counts["images"], 1024),
              f"shape {embeddings.shape}, {embeddings.dtype}")
        check("every value is finite", bool(np.isfinite(embeddings).all()))
        norms = np.linalg.norm(embeddings.astype(np.float32), axis=1)
        check("every row has length 1", bool(np.allclose(norms, 1.0, atol=2e-3)), f"{norms.min():.4f} to {norms.max():.4f}")
        check("each image points at its own row", sorted(r for r in rows if r is not None) == list(range(counts["images"])))
        check("every image has an ocr_text value", no_text == 0,
              f"{with_text} with text, {counts['images'] - with_text - no_text} empty")

    if skipped:
        print(f"{skipped} .json file(s) are not readable exports and were skipped")
    print("ALL CHECKS PASSED" if not failures else f"{failures} CHECK(S) FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
