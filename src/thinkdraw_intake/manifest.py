"""Read-only sources selected by a local intake manifest."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re


PDF_SUFFIX = ".pdf"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif"}


@dataclass(frozen=True)
class Source:
    key: str
    path: Path
    kind: str
    scan: bool
    collection_id: str | None


@dataclass(frozen=True)
class Attachment:
    source: Source
    relative_path: str
    attachment_id: str
    document_id: str
    doi: str | None
    role: str
    role_basis: str
    zotero_parent_id: str | None
    expected_sha256: str | None

    @property
    def path(self):
        return self.source.path / self.relative_path

    def read(self):
        real_path = self.path.resolve(strict=True)
        if not real_path.is_relative_to(self.source.path):
            raise ValueError("attachment resolves outside the selected root")
        if not real_path.is_file():
            raise ValueError("attachment is not a regular file")
        return real_path.read_bytes()


@dataclass(frozen=True)
class Manifest:
    batch_id: str
    sha256: str
    sources: dict[str, Source]
    attachments: tuple[Attachment, ...]


def identifier(value, field):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def relative_path(value):
    value = identifier(value, "attachment path").replace("\\", "/")
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or ":" in value:
        raise ValueError(f"attachment must be relative to its selected root: {value}")
    if any(PureWindowsPath(part).is_reserved() for part in path.parts):
        raise ValueError(f"reserved attachment path: {value}")
    return path.as_posix()


def document_doi(value):
    if value is None:
        return None
    doi = identifier(value, "doi").casefold()
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi)
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        raise ValueError(f"invalid DOI: {value}")
    return doi


def make_attachment(source, path, fields):
    attachment_id = identifier(fields.get("attachment_id", path), "attachment_id")
    doi = document_doi(fields.get("doi"))
    parent = None
    if source.kind == "zotero":
        if fields.get("collection_id") != source.collection_id:
            raise ValueError(f"attachment {attachment_id} is outside the selected Zotero collection")
        parent = identifier(fields.get("zotero_parent_id"), "zotero_parent_id")
    if "document_id" in fields:
        document_id = identifier(fields["document_id"], "document_id")
    elif doi:
        document_id = f"doi:{doi}"
    elif parent:
        document_id = f"zotero:{source.key}:{parent}"
    else:
        document_id = f"local:{source.key}:{path}"

    suffix = PurePosixPath(path).suffix.lower()
    role = fields.get("role", "image" if suffix in IMAGE_SUFFIXES else "unknown")
    if role not in {"paper", "si", "image", "translation", "peer_review", "dataset", "unknown"}:
        raise ValueError(f"invalid role for {attachment_id}: {role}")
    role_basis = "manifest" if "role" in fields else "file_type" if role == "image" else "unknown"
    if source.kind == "zotero" and fields.get("role_basis") == "zaihub_metadata":
        role_basis = "zaihub_metadata"
    expected = fields.get("expected_sha256")
    if expected is not None:
        expected = identifier(expected, "expected_sha256").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError(f"invalid SHA-256 for {attachment_id}")
    return Attachment(source, path, attachment_id, document_id, doi, role, role_basis, parent, expected)


def path_key(path):
    return os.path.normcase(path)


def load_manifest(path):
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("intake manifest requires schema 1")
    if "scope" in data and "items" in data:
        from .zaihub import snapshot_manifest
        data = snapshot_manifest(data)
    batch_id = identifier(data.get("batch_id"), "batch_id")
    if not isinstance(data.get("roots"), dict) or not data["roots"]:
        raise ValueError("manifest roots must select one or more sources")
    sources = {}
    for key, fields in data["roots"].items():
        identifier(key, "root identifier")
        if not isinstance(fields, dict):
            raise ValueError(f"invalid configuration for root {key}")
        kind = fields.get("source")
        scan = fields.get("scan", False)
        if kind not in {"local", "zotero"} or type(scan) is not bool:
            raise ValueError(f"invalid source or scan flag for root {key}")
        collection = None
        if kind == "zotero":
            if scan:
                raise ValueError("Zotero roots require explicit selected attachments")
            collection = identifier(fields.get("collection_id"), "collection_id")
        root_path = (path.parent / identifier(fields.get("path"), "root path")).resolve()
        sources[key] = Source(key, root_path, kind, scan, collection)

    entries = data.get("attachments", [])
    if not isinstance(entries, list):
        raise ValueError("manifest attachments must be a list")
    attachments = []
    paths = set()
    identities = set()
    for fields in entries:
        if not isinstance(fields, dict) or fields.get("root") not in sources:
            raise ValueError("attachment must name one selected root")
        source = sources[fields["root"]]
        relative = relative_path(fields.get("path"))
        attachment = make_attachment(source, relative, fields)
        key = (source.key, path_key(relative))
        identity = (source.key, attachment.attachment_id)
        if (source.kind == "local" and key in paths) or identity in identities:
            raise ValueError(f"attachment path or ID appears twice in root {source.key}: {relative}")
        attachments.append(attachment)
        paths.add(key)
        identities.add(identity)
    return Manifest(batch_id, sha256(raw).hexdigest(), sources, tuple(attachments))


def inventory(manifest):
    attachments = list(manifest.attachments)
    explicit_paths = {(entry.source.key, path_key(entry.relative_path)) for entry in attachments}
    identities = {(entry.source.key, entry.attachment_id) for entry in attachments}
    issues = []
    for source in manifest.sources.values():
        if not source.scan:
            continue

        def walk_error(error):
            issues.append((source.key, str(error.filename or source.path), str(error)))

        if not source.path.is_dir():
            issues.append((source.key, str(source.path), "selected local root is unavailable"))
            continue
        for folder, directories, files in source.path.walk(on_error=walk_error, follow_symlinks=False):
            directories.sort()
            for name in directories[:]:
                candidate = folder / name
                if candidate.is_junction():
                    directories.remove(name)
                    issues.append((source.key, str(candidate), "junction was not scanned"))
            for name in sorted(files):
                file = folder / name
                if file.suffix.lower() not in IMAGE_SUFFIXES | {PDF_SUFFIX}:
                    continue
                relative = file.relative_to(source.path).as_posix()
                key = (source.key, path_key(relative))
                if key not in explicit_paths:
                    entry = make_attachment(source, relative, {})
                    if (source.key, entry.attachment_id) in identities:
                        raise ValueError(f"scanned path collides with a manifest attachment ID: {relative}")
                    attachments.append(entry)
    return attachments, issues
