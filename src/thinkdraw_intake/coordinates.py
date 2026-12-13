"""Keep SI Cartesian coordinates as separate evidence, never as drawing coordinates."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from rdkit import Chem

from .extract import union_box


_ELEMENTS = {Chem.GetPeriodicTable().GetElementSymbol(n) for n in range(1, 119)}
_METALS = {Chem.GetPeriodicTable().GetElementSymbol(n) for n in (
    3, 4, 11, 12, 13, 19, 20, *range(21, 32), 37, 38, *range(39, 51), 55, 56, *range(57, 85),
    87, 88, *range(89, 117))}
_ROW = re.compile(r"([A-Z][a-z]?)" + 3 * r"\s+([+-]?\d{1,3}\.\d{5,12})")
_STATE = re.compile(r"([+-]?\d{1,2})\s+(\d{1,2})")
_NAMED_STATE = re.compile(r"Charge\s*=\s*([+-]?\d{1,2})\s+Multiplicity\s*=\s*(\d{1,2})", re.I)
_VOLUME = re.compile(r"(.+?)[_-](\d+)[_-](\d+)\.pdf", re.I)


def _read_line(parts, scale):
    text = ""
    for i, (_, box, token) in enumerate(parts):
        token = token.strip().replace("−", "-")
        if not token:
            continue
        if text:
            gap = box[0] - parts[i - 1][1][2]
            threshold = 3.4 if re.match(r"^[A-Z][a-z]?\s+[+\-.\d]", text) else 2
            if gap >= threshold * scale or text in _ELEMENTS and re.match(r"[+\-\d]", token):
                text += " "
        text += token
    text = re.sub(r"([+-])\s+(?=\d)", r"\1", text.strip())
    match = _ROW.fullmatch(text)
    valid = match and match[1] in _ELEMENTS
    return {"text": text, "span_indices": [i for i, _, _ in parts],
            "pixel_box": list(union_box([box for _, box, _ in parts])),
            "atom": match[1] if valid else None, "xyz": list(match.groups()[1:]) if valid else None}


def coordinate_rows(spans, scale=2):
    """Use PDF reading order so two-column tables are not interleaved."""
    line = []
    for index, box, text in spans:
        if line and (abs(line[0][1][1] - box[1]) > 6 * scale or box[0] < line[-1][1][0]
                     or box[0] - line[-1][1][2] > 92 * scale
                     or _ROW.fullmatch(line[-1][2].strip()) and _ROW.fullmatch(text.strip())):
            yield _read_line(line, scale)
            line = []
        line.append((index, box, text))
    if line:
        yield _read_line(line, scale)


def split_blocks(rows):
    """Keep contiguous explicit rows. Do not infer valence, bonding or charge."""
    atoms, label, state = [], "", None
    for row in rows:
        if row["atom"]:
            atoms.append(row)
            continue
        if len(atoms) >= 4:
            yield {"label": label, "atoms": atoms, "charge": state[0] if state else None,
                   "multiplicity": state[1] if state else None}
        if atoms:
            atoms, label, state = [], "", None
        text = row["text"]
        match = _STATE.fullmatch(text) or _NAMED_STATE.fullmatch(text)
        if match and int(match[2]) > 0:
            state = (int(match[1]), int(match[2]))
        else:
            label = text if len(text) < 100 and re.search("[A-Za-z]", text) and not re.search(r"\d\.\d{4}", text) else ""
            state = None
    if len(atoms) >= 4:
        yield {"label": label, "atoms": atoms, "charge": state[0] if state else None,
               "multiplicity": state[1] if state else None}


def _volumes(db):
    """Join only adjacent numbered SI volumes of one parent with matching page counts."""
    query = """SELECT a.zotero_parent_id, a.attachment_id, a.relative_path, a.processing_id,
                      a.content_sha256, count(*)
               FROM current_attachments a JOIN pages p USING(processing_id)
               WHERE a.role='si' AND a.status IN ('processed','no_structure') AND p.dpi IS NOT NULL
               GROUP BY a.run_id,a.source_id,a.attachment_id ORDER BY a.attachment_id"""
    numbered = []
    for parent, attachment, path, pid, fingerprint, count in db.execute(query):
        match = _VOLUME.fullmatch(path)
        item = (parent, attachment, pid, fingerprint)
        if parent and match and int(match[3]) - int(match[2]) + 1 == count:
            numbered.append((parent, match[1], int(match[2]), int(match[3]), item))
        else:
            yield [item]
    chain, previous = [], None
    for parent, prefix, first, last, item in sorted(numbered):
        if chain and previous != (parent, prefix, first):
            yield chain
            chain = []
        chain.append(item)
        previous = (parent, prefix, last + 1)
    if chain:
        yield chain


def _page_rows(db, volumes):
    query = """SELECT t.page_index,t.span_index,t.pixel_box,t.text,p.dpi,p.height_px,p.width_px
               FROM text_spans t JOIN pages p USING(processing_id,page_index)
               WHERE t.processing_id=? AND t.origin='pdf_text' ORDER BY t.page_index,t.span_index"""
    for parent, attachment, pid, digest in volumes:
        pages = {}
        for page, index, raw, text, dpi, height, width in db.execute(query, (pid,)):
            box = json.loads(raw)
            pages.setdefault(page, ([], dpi, width, height))[0].append((index, box, text))
        last = -1
        for page, (parts, dpi, width, height) in pages.items():
            if page != last + 1:
                yield {"text": "", "atom": None}
            last = page
            for line in coordinate_rows(parts, scale=dpi / 72):
                # Check whole lines. Centred digits may be the end of a
                # coordinate split across PDF text fragments on the last row.
                x, y = line["pixel_box"][:2]
                if y >= height * 0.88 and width * 0.42 < x < width * 0.58 and re.fullmatch(r"S?\s*\d+", line["text"]):
                    continue
                yield {**line, "parent": parent, "attachment": attachment,
                       "page_index": page, "source_sha256": digest}


def _formula(atoms):
    counts = Counter(row["atom"] for row in atoms)
    order = (["C", "H"] if "C" in counts else []) + sorted(set(counts) - ({"C", "H"} if "C" in counts else set()))
    return "".join(symbol + (str(counts[symbol]) if counts[symbol] > 1 else "") for symbol in order if counts[symbol])


def _crosscheck(stage, figures):
    """Exact same-family label matches are leads, never identity assertions."""
    labels = defaultdict(list)
    with Path(figures).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["label_origin"] == "compound" and row["label"] and row["parent"]:
                labels[row["parent"], row["label"]].append(row)
    statistics = Counter()
    with (stage / "blocks.csv").open(encoding="utf-8-sig", newline="") as source, \
            (stage / "label-checks.csv").open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(["block_id", "record_id", "label", "composition", "heading_formula", "difference", "review"])
        for block in csv.DictReader(source):
            for row in labels[block["parent"], block["label"]]:
                formula = row["formula"]
                delta = {}
                verdict = "formula_unavailable"
                if re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", formula):
                    counts = Counter()
                    for sign, value in ((1, block["composition"]), (-1, formula)):
                        for atom, amount in re.findall(r"([A-Z][a-z]?)(\d*)", value):
                            counts[atom] += sign * int(amount or 1)
                    delta = {key: n for key, n in counts.items() if n}
                    verdict = "composition_differs" if delta else "connectivity_unverified"
                statistics[verdict] += 1
                writer.writerow([block["block_id"], row["record_id"], block["label"], block["composition"],
                                 formula, json.dumps(delta) if formula else "", verdict])
    return statistics


def extract_coordinates(index, output, figures=None):
    index, output = Path(index).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError("choose a new destination for the coordinate evidence")
    output.parent.mkdir(parents=True, exist_ok=True)
    uri = (index / "intake.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db, TemporaryDirectory(dir=output.parent) as tmp:
        db.execute("BEGIN")
        stage = Path(tmp) / "coordinates"
        stage.mkdir()
        summary = {"blocks": 0, "atom_rows": 0, "metal_blocks": 0, "cross_file_blocks": 0}
        sources = set()
        with (stage / "blocks.csv").open("w", newline="", encoding="utf-8-sig") as fh, \
                (stage / "atoms.csv").open("w", newline="", encoding="utf-8-sig") as fa:
            catalog = csv.writer(fh)
            catalog.writerow(["block_id", "parent", "label", "atom_count", "composition", "charge", "multiplicity",
                              "metal_symbols", "first_attachment", "first_page", "last_attachment", "last_page", "review"])
            rows = csv.writer(fa)
            rows.writerow(["block_id", "ordinal", "atom", "x", "y", "z", "attachment", "page_index",
                           "span_indices", "pixel_box", "source_sha256"])
            for volumes in _volumes(db):
                for block in split_blocks(_page_rows(db, volumes)):
                    atoms = block["atoms"]
                    first, last = atoms[0], atoms[-1]
                    key = sha256(json.dumps(atoms, sort_keys=True).encode()).hexdigest()
                    metals = sorted(_METALS.intersection(row["atom"] for row in atoms))
                    review = "coordination_unverified" if metals else "connectivity_unverified"
                    catalog.writerow([key, first["parent"], block["label"], len(atoms), _formula(atoms),
                                      block["charge"], block["multiplicity"], ",".join(metals), first["attachment"],
                                      first["page_index"], last["attachment"], last["page_index"], review])
                    for i, row in enumerate(atoms, 1):
                        sources.add(row["attachment"])
                        rows.writerow([key, i, row["atom"], *row["xyz"], row["attachment"], row["page_index"],
                                       json.dumps(row["span_indices"]), json.dumps(row["pixel_box"]), row["source_sha256"]])
                    summary["blocks"] += 1
                    summary["atom_rows"] += len(atoms)
                    summary["metal_blocks"] += bool(metals)
                    summary["cross_file_blocks"] += first["attachment"] != last["attachment"]
        summary.update(attachments=len(sources), dimension=3, units="as_printed_unverified", eligible=False)
        if figures:
            summary["label_checks"] = _crosscheck(stage, figures)
            summary["figures_sha256"] = sha256(Path(figures).read_bytes()).hexdigest()
        (stage / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        stage.rename(output)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--figures", type=Path, help="SI candidates CSV from the same intake snapshot")
    args = parser.parse_args()
    print(json.dumps(extract_coordinates(args.index, args.output, args.figures)))
