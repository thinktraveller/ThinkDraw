"""Convert a read-only Z-AIHub attachment snapshot into an explicit Zotero manifest."""

import re
from pathlib import Path

from .manifest import IMAGE_SUFFIXES, identifier


def _role(attachment):
    title = attachment.get("title", "").strip().lower()
    name = attachment["fileName"].lower()
    if title.startswith("translated -") or title.endswith("-compare") or name.endswith((".compare.pdf", ".dual.pdf")):
        return "translation"
    if title.startswith("peerreview"):
        return "peer_review"
    if title == "dataset" or name.endswith((".zip", ".xlsx")):
        return "dataset"
    if re.match(r"^(si|supplementary|supporting)(?:\b|_)", title):
        return "si"
    if Path(name).suffix in IMAGE_SUFFIXES:
        return "image"
    if title in {"pdf", "full text pdf"}:
        return "paper"
    return "unknown"


def snapshot_manifest(snapshot):
    """Never infer storage paths or scan the enclosing Zotero library."""
    scope = identifier(snapshot.get("scope"), "Z-AIHub scope")
    roots = {}
    root_ids = {}
    entries = []
    seen = set()
    for item in snapshot["items"]:
        parent = identifier(item["itemKey"], "item key")
        if not isinstance(item.get("attachments"), list):
            raise ValueError(f"attachment listing was not completed for {parent}")
        for attachment in item["attachments"]:
            key = identifier(attachment["attachmentKey"], "attachment key")
            if key in seen:
                raise ValueError(f"duplicate attachment key {key}")
            seen.add(key)
            if not attachment.get("pathExposed") or not attachment.get("localPath"):
                raise ValueError(f"no authorized file path for attachment {key}")
            path = Path(attachment["localPath"])
            if not path.is_absolute() or path.name != attachment["fileName"] or ".." in path.parts:
                raise ValueError(f"invalid attachment path for {key}")
            root = root_ids.setdefault(path.parent, f"zaihub_{len(root_ids) + 1}")
            roots[root] = {"source": "zotero", "path": str(path.parent),
                           "collection_id": scope, "scan": False}
            entries.append({
                "root": root, "path": path.name, "attachment_id": key,
                "zotero_parent_id": parent, "document_id": f"zotero:{parent}",
                "collection_id": scope, "role": _role(attachment),
                "role_basis": "zaihub_metadata",
            })
    return {"schema": 1, "batch_id": snapshot["batch_id"], "roots": roots, "attachments": entries}
