"""SQLite registration, artifact verification, and fingerprint-based resumption."""

from collections import Counter
import csv
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from PIL import Image
import pypdfium2 as pdfium

from .extract import attachment_format, image_pages, pdf_pages, processor_settings, source_coordinates
from .manifest import inventory, load_manifest
from .ocr import add_scan_text, ocr_settings
from .supplements import supplement_pages


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
    settings TEXT NOT NULL, started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sources (
    run_id INTEGER NOT NULL REFERENCES runs, source_id TEXT NOT NULL,
    source_kind TEXT NOT NULL, root_path TEXT NOT NULL, collection_id TEXT,
    PRIMARY KEY (run_id, source_id)
);
CREATE TABLE IF NOT EXISTS documents (
    run_id INTEGER NOT NULL REFERENCES runs, document_id TEXT NOT NULL, doi TEXT,
    PRIMARY KEY (run_id, document_id)
);
CREATE TABLE IF NOT EXISTS processing (
    processing_id TEXT PRIMARY KEY, content_sha256 TEXT NOT NULL, format TEXT NOT NULL,
    settings TEXT NOT NULL, status TEXT NOT NULL, error TEXT
);
CREATE TABLE IF NOT EXISTS attachments (
    run_id INTEGER NOT NULL, source_id TEXT NOT NULL, attachment_id TEXT NOT NULL,
    document_id TEXT NOT NULL, relative_path TEXT NOT NULL, zotero_parent_id TEXT,
    role TEXT NOT NULL, role_basis TEXT NOT NULL, expected_sha256 TEXT, content_sha256 TEXT,
    processing_id TEXT REFERENCES processing, status TEXT NOT NULL, error TEXT,
    duplicate_source_id TEXT, duplicate_attachment_id TEXT,
    PRIMARY KEY (run_id, source_id, attachment_id),
    FOREIGN KEY (run_id, source_id) REFERENCES sources,
    FOREIGN KEY (run_id, document_id) REFERENCES documents
);
CREATE TABLE IF NOT EXISTS scan_issues (
    run_id INTEGER NOT NULL, source_id TEXT NOT NULL, path TEXT NOT NULL, error TEXT NOT NULL,
    FOREIGN KEY (run_id, source_id) REFERENCES sources
);
CREATE TABLE IF NOT EXISTS processing_issues (
    processing_id TEXT NOT NULL REFERENCES processing, page_index INTEGER, error TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
    processing_id TEXT NOT NULL REFERENCES processing, page_index INTEGER NOT NULL,
    display_label TEXT NOT NULL, label_source TEXT NOT NULL, rotation INTEGER NOT NULL,
    width_px INTEGER NOT NULL, height_px INTEGER NOT NULL, dpi INTEGER, exif_orientation INTEGER,
    source_box TEXT NOT NULL, pixel_to_source TEXT NOT NULL, preview_path TEXT NOT NULL,
    ocr_status TEXT NOT NULL, review_notes TEXT NOT NULL,
    PRIMARY KEY (processing_id, page_index)
);
CREATE TABLE IF NOT EXISTS page_objects (
    processing_id TEXT NOT NULL, page_index INTEGER NOT NULL, object_index INTEGER NOT NULL,
    kind TEXT NOT NULL, nesting_level INTEGER NOT NULL, source_box TEXT NOT NULL,
    pixel_box TEXT NOT NULL,
    PRIMARY KEY (processing_id, page_index, object_index),
    FOREIGN KEY (processing_id, page_index) REFERENCES pages ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS text_spans (
    processing_id TEXT NOT NULL, page_index INTEGER NOT NULL, span_index INTEGER NOT NULL,
    text TEXT NOT NULL, source_box TEXT NOT NULL, pixel_box TEXT NOT NULL, origin TEXT NOT NULL,
    PRIMARY KEY (processing_id, page_index, span_index),
    FOREIGN KEY (processing_id, page_index) REFERENCES pages ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS candidates (
    candidate_id TEXT PRIMARY KEY, processing_id TEXT NOT NULL, page_index INTEGER NOT NULL,
    parent_id TEXT REFERENCES candidates ON DELETE CASCADE, kind TEXT NOT NULL,
    molecule_label TEXT, label_text TEXT, caption TEXT, pixel_box TEXT NOT NULL,
    source_box TEXT NOT NULL, crop_path TEXT NOT NULL, review_status TEXT NOT NULL,
    review_notes TEXT NOT NULL,
    FOREIGN KEY (processing_id, page_index) REFERENCES pages ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS attachments_processing ON attachments(processing_id);
CREATE INDEX IF NOT EXISTS candidates_processing ON candidates(processing_id);
CREATE TABLE IF NOT EXISTS supplement_members (
    processing_id TEXT NOT NULL REFERENCES processing, member TEXT NOT NULL,
    kind TEXT NOT NULL, row_count INTEGER NOT NULL,
    PRIMARY KEY (processing_id, member)
);
CREATE TABLE IF NOT EXISTS supplement_paragraphs (
    processing_id TEXT NOT NULL REFERENCES processing, paragraph_index INTEGER NOT NULL, text TEXT NOT NULL,
    PRIMARY KEY (processing_id, paragraph_index)
);
CREATE TABLE IF NOT EXISTS structure_cells (
    processing_id TEXT NOT NULL REFERENCES processing, member TEXT NOT NULL,
    row_number INTEGER NOT NULL, column_id TEXT NOT NULL, column_label TEXT NOT NULL,
    sample_label TEXT, value TEXT NOT NULL,
    PRIMARY KEY (processing_id, member, row_number, column_id)
);
CREATE VIEW IF NOT EXISTS current_attachments AS
    SELECT * FROM attachments WHERE run_id IN (SELECT MAX(run_id) FROM runs GROUP BY batch_id);
CREATE VIEW IF NOT EXISTS blocked_attachments AS
    SELECT * FROM current_attachments WHERE status = 'blocked';
CREATE VIEW IF NOT EXISTS review_queue AS
    SELECT c.* FROM candidates c
    WHERE c.processing_id IN (SELECT processing_id FROM current_attachments);
PRAGMA user_version = 2;
"""


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def verified_artifact(out, relative_path):
    key = Path(relative_path)
    artifact = out / key
    try:
        return (
            key.parent == Path("artifacts") and artifact.resolve().is_relative_to(out)
            and artifact.suffix == ".png" and sha256(artifact.read_bytes()).hexdigest() == key.stem
        )
    except OSError:
        return False


def save_png(out, image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()
    with Image.open(BytesIO(data)) as check:
        check.verify()
    key = f"artifacts/{sha256(data).hexdigest()}.png"
    if not verified_artifact(out, key):
        path = out / key
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as temporary:
            temporary_path = Path(temporary.name)
            try:
                temporary.write(data)
                temporary.close()
                os.replace(temporary_path, path)
            finally:
                temporary_path.unlink(missing_ok=True)
    return key


def store_page(db, out, processing_id, page, preview):
    db.execute(
        "INSERT INTO pages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (processing_id, page.index, page.display_label, page.label_source, page.rotation,
         *page.image.size, page.dpi, page.exif_orientation, json_text(page.source_box),
         json_text(page.pixel_to_source), preview, page.ocr_status, json_text(page.issues)),
    )
    db.executemany(
        "INSERT INTO page_objects VALUES (?,?,?,?,?,?,?)",
        ((processing_id, page.index, i, obj.kind, obj.level, json_text(obj.source_box), json_text(obj.pixel_box))
         for i, obj in enumerate(page.objects)),
    )
    db.executemany(
        "INSERT INTO text_spans VALUES (?,?,?,?,?,?,?)",
        ((processing_id, page.index, i, span.text, json_text(span.source_box), json_text(span.pixel_box), span.origin)
         for i, span in enumerate(page.text_spans)),
    )
    candidate_ids = [f"{processing_id}:{page.index}:{i}" for i in range(len(page.candidates))]
    for candidate_id, candidate in zip(candidate_ids, page.candidates, strict=True):
        box = candidate.pixel_box
        db.execute(
            "INSERT INTO candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (candidate_id, processing_id, page.index,
             None if candidate.parent is None else candidate_ids[candidate.parent], candidate.kind,
             candidate.label, candidate.label_text, candidate.caption, json_text(box),
             json_text(source_coordinates(box, page.pixel_to_source)), save_png(out, page.image.crop(box)),
             "pending", json_text(candidate.reasons)),
        )


def processing_result(db, out, data, content_hash, source_format, settings):
    supplement = source_format in {"xlsx", "zip", "docx"}
    if supplement:
        settings = {**settings, "supplement_version": 2}
    key = sha256(json_text([content_hash, source_format, settings]).encode("utf-8")).hexdigest()
    previous = db.execute("SELECT status FROM processing WHERE processing_id = ?", (key,)).fetchone()
    if previous and previous[0] != "blocked":
        existing_pages = db.execute(
            "SELECT preview_path, ocr_status FROM pages WHERE processing_id = ?", (key,),
        ).fetchall()
        crops = db.execute("SELECT crop_path FROM candidates WHERE processing_id = ?", (key,)).fetchall()
        tabular = supplement and db.execute(
            "SELECT 1 FROM supplement_members WHERE processing_id = ? LIMIT 1", (key,)
        ).fetchone()
        if ((existing_pages or tabular) and all(status != "failed" and verified_artifact(out, preview)
                                   for preview, status in existing_pages)
                and all(verified_artifact(out, crop) for (crop,) in crops)):
            return key, previous[0], None, True

    db.execute(
        "INSERT OR IGNORE INTO processing VALUES (?,?,?,?,?,?)",
        (key, content_hash, source_format, json_text(settings), "blocked", None),
    )
    db.execute("DELETE FROM processing_issues WHERE processing_id = ?", (key,))
    db.execute("DELETE FROM pages WHERE processing_id = ?", (key,))
    issues = []
    has_candidates = False
    if supplement:
        for table in ("supplement_members", "supplement_paragraphs", "structure_cells"):
            db.execute(f"DELETE FROM {table} WHERE processing_id = ?", (key,))
        pages = supplement_pages(db, key, data, source_format, settings["dpi"])
    else:
        pages = pdf_pages(data, settings["dpi"], issues) if source_format == "pdf" else image_pages(data)
    while True:
        try:
            page = next(pages)
        except StopIteration:
            break
        except (OSError, ValueError, IndexError, KeyError, ParseError, BadZipFile, csv.Error,
                RuntimeError, Image.DecompressionBombError, pdfium.PdfiumError) as error:
            issues.append((None, str(error)))
            break
        preview = save_png(out, page.image)
        if settings["ocr"] and page.ocr_status == "pending":
            add_scan_text(page, out / preview, settings["ocr"]["language"])
        store_page(db, out, key, page, preview)
        has_candidates |= bool(page.candidates)
    if supplement and not has_candidates:
        has_candidates = db.execute("SELECT 1 FROM structure_cells WHERE processing_id=? LIMIT 1", (key,)).fetchone()
    db.executemany("INSERT INTO processing_issues VALUES (?,?,?)", ((key, page, error) for page, error in issues))
    status = "blocked" if issues else "processed" if has_candidates else "no_structure"
    error = issues[0][1] if issues else None
    db.execute("UPDATE processing SET status = ?, error = ? WHERE processing_id = ?", (status, error, key))
    return key, status, error, False


def register(db, out, manifest, dpi, ocr_language):
    entries, scan_issues = inventory(manifest)
    settings = processor_settings(dpi)
    settings["ocr"] = ocr_settings(ocr_language)
    run_id = db.execute(
        "INSERT INTO runs(batch_id, manifest_sha256, settings) VALUES (?,?,?)",
        (manifest.batch_id, manifest.sha256, json_text(settings)),
    ).lastrowid
    db.executemany(
        "INSERT INTO sources VALUES (?,?,?,?,?)",
        ((run_id, source.key, source.kind, str(source.path), source.collection_id)
         for source in manifest.sources.values()),
    )
    db.executemany(
        "INSERT INTO scan_issues VALUES (?,?,?,?)",
        ((run_id, *issue) for issue in scan_issues),
    )
    counts = Counter({"processed": 0, "duplicate": 0, "no_structure": 0, "blocked": 0, "parsed": 0, "reused": 0})
    seen = {}
    document_dois = {}
    for entry in entries:
        old_doi = document_dois.get(entry.document_id)
        if old_doi and entry.doi and old_doi != entry.doi:
            raise ValueError(f"conflicting DOIs for document {entry.document_id}")
        document_dois[entry.document_id] = entry.doi or old_doi
    db.executemany(
        "INSERT INTO documents VALUES (?,?,?)",
        ((run_id, doc_id, doi) for doc_id, doi in document_dois.items()),
    )
    for entry in entries:
        content_hash = processing_id = None
        duplicate = (None, None)
        try:
            data = entry.read()
            content_hash = sha256(data).hexdigest()
            if entry.expected_sha256 is not None and content_hash != entry.expected_sha256:
                raise ValueError("attachment fingerprint differs from the selected manifest")
        except (OSError, ValueError, RuntimeError) as exc:
            status, error = "blocked", str(exc)
        else:
            source_format = attachment_format(data, entry.path)
            content = (content_hash, source_format)
            if content in seen:
                processing_id, first_status, error, first_source, first_id = seen[content]
                duplicate = (first_source, first_id)
                status = "blocked" if first_status == "blocked" else "duplicate"
            else:
                processing_id, status, error, reused = processing_result(
                    db, out, data, content_hash, source_format, settings,
                )
                counts["reused" if reused else "parsed"] += 1
                seen[content] = (processing_id, status, error, entry.source.key, entry.attachment_id)
        counts[status] += 1
        db.execute(
            "INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, entry.source.key, entry.attachment_id, entry.document_id, entry.relative_path,
             entry.zotero_parent_id, entry.role, entry.role_basis, entry.expected_sha256, content_hash,
             processing_id, status, error, *duplicate),
        )
    return {"run_id": run_id, "batch_id": manifest.batch_id, "scan_issues": len(scan_issues), **counts}


def ingest(manifest_path, output_dir, dpi=144, *, ocr_language=None):
    """Register a selected snapshot and return counts for its latest run."""
    if type(dpi) is not int or not 36 <= dpi <= 600:
        raise ValueError("DPI must be between 36 and 600")
    manifest = load_manifest(Path(manifest_path).resolve(strict=True))
    out = Path(output_dir).resolve()
    if any(out.is_relative_to(source.path) for source in manifest.sources.values()):
        raise ValueError("the output directory must be outside the selected roots")
    out.mkdir(parents=True, exist_ok=True)
    artifacts = out / "artifacts"
    database = out / "intake.sqlite3"
    for path in (artifacts, database):
        if path.resolve() != path:
            raise ValueError(f"output path is redirected: {path}")
    artifacts.mkdir(exist_ok=True)
    with closing(sqlite3.connect(database, timeout=30)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA user_version").fetchone()[0] not in {0, 2}:
            raise ValueError("unsupported intake database schema")
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            return register(db, out, manifest, dpi, ocr_language)
