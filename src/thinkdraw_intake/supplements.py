"""Read chemical data tables and embedded figures without executing Office or archive contents."""

import csv
from io import BytesIO, TextIOWrapper
from pathlib import PurePosixPath
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .extract import image_pages
from .manifest import IMAGE_SUFFIXES


def _members(archive):
    files = [item for item in archive.infolist() if not item.is_dir()]
    if len(files) > 5000 or sum(item.file_size for item in files) > 512 * 1024**2:
        raise ValueError("supplement exceeds the supported archive size")
    names = {item.filename for item in files}
    if len(names) != len(files):
        raise ValueError("ambiguous duplicate member name")
    return files


def _xml(archive, name):
    raw = archive.read(name)
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("unexpected Office XML declaration")
    return ET.fromstring(raw)


def _rows(archive, member):
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = ["".join(t.text or "" for t in item.iterfind(".//{*}t"))
                   for item in _xml(archive, "xl/sharedStrings.xml")]
    sheet = _xml(archive, member)
    for row in sheet.iterfind("./{*}sheetData/{*}row"):
        cells = {}
        for cell in row.findall("{*}c"):
            address = cell.get("r", "")
            column = address.rstrip("0123456789")
            value = cell.findtext("{*}v", "")
            if cell.get("t") == "s" and value:
                value = strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = "".join(t.text or "" for t in cell.iterfind(".//{*}t"))
            if column and value:
                cells[column] = value.strip()
        yield int(row.get("r")), cells


def _workbook(archive, prefix, register, record):
    for member in _members(archive):
        if not re.fullmatch(r"xl/worksheets/sheet\d+\.xml", member.filename):
            continue
        name = prefix + member.filename
        columns = {}
        identifiers = []
        count = 0
        for number, cells in _rows(archive, member.filename):
            count += 1
            fields = {key: label for key, label in cells.items()
                      if re.search(r"\b(smiles|inchi)\b", label, re.I)}
            if fields:
                columns = fields
                identifiers = [key for key, label in cells.items() if re.match(r"^id\b", label, re.I)]
                continue
            sample = next((cells[key] for key in identifiers if key in cells), None)
            for column, label in columns.items():
                if value := cells.get(column):
                    record(name, number, column, label, sample, value)
        register(name, "sheet", count)


def _csv(archive, member, register, record):
    with archive.open(member) as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        rows = csv.reader(text)
        headers = [s.strip() for s in next(rows)]
        columns = [(i, h) for i, h in enumerate(headers) if
                   re.search(r"\b(smiles|inchi)\b", h, re.I) or h.lower() in {"sub_1", "sub_2", "pro_exp"}]
        key = next((headers.index(k) for k in ("num_new", "num", "id") if k in headers), None)
        count = 0
        for number, row in enumerate(rows, start=2):
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError(f"unexpected column count in row {number}")
            count += 1
            for column, label in columns:
                value = row[column].strip()
                if value:
                    record(member.filename, number, str(column + 1), label,
                           row[key] if key is not None else None, value)
        register(member.filename, "csv", count)


def supplement_pages(db, processing_id, data, source_format, dpi):
    def register(member, kind, count):
        db.execute("INSERT INTO supplement_members VALUES (?,?,?,?)",
                   (processing_id, member, kind, count))

    def record(member, row, column, label, sample, value):
        db.execute("INSERT INTO structure_cells VALUES (?,?,?,?,?,?,?)",
                   (processing_id, member, row, column, label, sample, value))

    page_index = 0
    with ZipFile(BytesIO(data)) as archive:
        members = _members(archive)
        if source_format == "xlsx":
            _workbook(archive, "", register, record)
        if source_format == "docx":
            document = _xml(archive, "word/document.xml")
            paragraphs = []
            for index, paragraph in enumerate(document.iterfind(".//{*}p")):
                text = "".join(t.text or "" for t in paragraph.iterfind(".//{*}t")).strip()
                if text:
                    paragraphs.append((processing_id, index, text))
            db.executemany("INSERT INTO supplement_paragraphs VALUES (?,?,?)", paragraphs)
            register("word/document.xml", "document", len(paragraphs))
        for member in members:
            name = member.filename
            if source_format != "zip" and not name.startswith(("word/media/", "xl/media/")):
                continue
            suffix = PurePosixPath(name).suffix.lower()
            if suffix == ".csv":
                _csv(archive, member, register, record)
            elif suffix == ".xlsx":
                with ZipFile(BytesIO(archive.read(member))) as workbook:
                    _workbook(workbook, name + "/", register, record)
            elif suffix in IMAGE_SUFFIXES or suffix == ".emf":
                start = page_index
                for page in image_pages(archive.read(member), vector_dpi=dpi if suffix == ".emf" else None):
                    page.index = page_index
                    page.label_source = "archive_member"
                    page.display_label = name
                    page_index += 1
                    yield page
                register(name, "metafile" if suffix == ".emf" else "image", page_index - start)
            else:
                register(name, "unsupported", 0)
