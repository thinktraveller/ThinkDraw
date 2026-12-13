"""Command-line entry point for the intake index."""

import argparse
import json
import sqlite3

from .index import ingest


def main():
    parser = argparse.ArgumentParser(
        description="Index selected local PDFs and images and write review crops.",
        epilog="Schema 1 manifests declare batch_id, roots, and attachments. "
               "Each root specifies path and source (local or zotero). Local roots can request scan. "
               "Zotero roots require collection_id and explicit attachments naming root, path, "
               "collection_id, and zotero_parent_id. Z-AIHub snapshots use scope and items with "
               "explicit attachment keys and exposed local paths.",
    )
    parser.add_argument("manifest", help="path to the selected-source JSON manifest")
    parser.add_argument("output", help="index and crop directory outside the selected roots")
    parser.add_argument("--dpi", type=int, default=144, help="PDF render resolution (default: 144)")
    parser.add_argument("--ocr-language", help="installed Windows OCR language for scan pages, for example en-US")
    args = parser.parse_args()
    try:
        result = ingest(args.manifest, args.output, args.dpi, ocr_language=args.ocr_language)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"intake: {error}\n")
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
