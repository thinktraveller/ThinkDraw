"""Extract provisional structure evidence from tables and labelled SI figures.

Keep every original source locator, including repeated rows. Derived identities
are keyed by chemical graph and never confer independent review status.
"""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from PIL import Image
from rdkit import Chem, rdBase
from rdkit.Chem import rdMolDescriptors, rdinchi

from .extract import clipped_box, source_coordinates
from .gallery import write_gallery
from .index import save_png
from .partition import build_partition


def _join_line(line, scale):
    parts = []
    right = None
    for box, text in line:
        if right is not None and box[0] - right >= 1.7 * scale:
            parts.append(" ")
        parts.append(text)
        right = box[2]
    return "".join(parts).strip()


def _header(spans, image_box, scale):
    """Assemble text fragments above a figure, joining explicit line continuations."""
    x, top, _, _ = image_box
    preceding = [(box, text) for box, text in spans if 0 <= top - box[3] <= 40 * scale]
    if not preceding:
        return None
    baseline = max(box[3] for box, _ in preceding)
    line = sorted((box, text) for box, text in preceding
                  if baseline - box[3] <= 5 * scale or
                  (baseline - box[3] <= 10 * scale and re.fullmatch(r"[ʹ′″']+", text)))
    if abs(line[0][0][0] - x) > 28 * scale:
        return None
    heading = _join_line(line, scale)
    for _ in range(2):
        previous = [(box, text) for box, text in spans if 8 * scale < baseline - box[3] <= 30 * scale]
        if not previous:
            break
        baseline = max(box[3] for box, _ in previous)
        line = sorted((box, text) for box, text in previous if baseline - box[3] <= 5 * scale)
        prefix = _join_line(line, scale)
        if abs(line[0][0][0] - x) > 28 * scale or not prefix.endswith("-"):
            break
        heading = prefix + heading
    match = re.fullmatch(
        r"(.{5,250}?)\s*\(\s*([A-Za-z]?\s*(?:\d\s*){1,4}[A-Za-z]?(?:\s*-\s*[A-Za-z]\d*)?[ʹ′″']{0,3})"
        r"\s*\)\s*(?:\[\s*\d+\s*\]|\d{1,3})?\s*[.:]?", heading)
    if not match or re.fullmatch(r"\d+\s+(?:W|V|A|g|h|s|K|m)", match[2]):
        return None
    name = re.sub(r"^\d+(?:\.\d+){2,}\s+", "", match[1])
    name = re.sub(r"\s*-\s*", "-", name).strip()
    if not re.search(r"[a-zA-Z]{3}", name) or re.search(r"\b(?:figure|table|scheme|equiv|section|nmr)\b", name, re.I):
        return None
    return heading, name, re.sub(r"\s+", "", match[2])


def _ion_evidence(spans, bottom, next_top):
    # Retain only a single explicit HRMS ion assignment in this figure's text block.
    block = "".join(text for box, text in spans if bottom <= box[1] < next_top)
    block = re.sub(r"\s+", "", block).replace("−", "-")
    if block.count("HRMS") != 1:
        return {}
    mass_text = block.split("HRMS", 1)[1][:155]
    match = re.search(r"(?:[Cc]alcd\.?|[Cc]alculated)(?:for)?[:.]?\(?"
                      r"(C\d+(?:[A-Z][a-z]?\d*)+)\)?[+-]?\(?\[M([+-])([A-Za-z]+)\]", mass_text)
    if not match:
        match = re.search(r"(C\d+(?:[A-Z][a-z]?\d*)+)\[M([+-])([A-Za-z]+)\][+-]:?[Cc]alcd", mass_text)
    if not match or match[3] not in {"H", "Na", "K"}:
        return {}
    return {"ion_formula": match[1], "ion_adduct": match[2] + match[3]}


def _formula_check(figure):
    if (not figure.get("ion_formula") or not figure.get("formula")
            or not re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", figure["formula"])
            or figure.get("charge", 0) != 0 or figure.get("components", 1) != 1):
        return "unavailable"
    def counts(formula):
        result = Counter()
        for atom, amount in re.findall(r"([A-Z][a-z]?)(\d*)", formula):
            result[atom] += int(amount or 1)
        return result
    ion = counts(figure["formula"])
    if ion == counts(figure["ion_formula"]):
        # Some papers print neutral composition next to an adduct mass. Keep
        # that convention ambiguous unless the original can resolve it.
        return "neutral_only"
    adduct = figure["ion_adduct"]
    ion[adduct[1:]] += 1 if adduct[0] == "+" else -1
    return "consistent" if ion == counts(figure["ion_formula"]) else "conflict"


def _sections(spans, scale):
    """Headings that identify a structure by a section number or an explicit label."""
    ordered = sorted(spans, key=lambda part: part[0][1])
    lines = []
    for box, text in ordered:
        if not lines or box[1] - lines[-1][0][0][1] > 5 * scale:
            lines.append([])
        lines[-1].append((box, text))
    text_lines = [_join_line(sorted(line), scale).replace("\x02", "-") for line in lines]
    for i, text in enumerate(text_lines):
        if (re.search(r"\):\s*(?:obtained)?$", text) and i + 1 < len(lines)
                and re.match(r"^(?:obtained )?as\b", text_lines[i + 1])):
            text = text.rstrip() + " " + text_lines[i + 1]
        if re.search(r"\):\s*obtained as", text, re.I):
            if i and lines[i][0][0][1] - lines[i - 1][0][0][1] < 20 * scale:
                previous = text_lines[i - 1]
                if previous.endswith("-"):
                    text = previous + text
                elif previous.endswith("-yl") or re.match(r"^\([A-Za-z]?\d+\):", text):
                    text = previous + " " + text
            match = re.match(r"(.{5,250}?)\s*\(((?:\([RS]\)-)?[A-Za-z]?\d+[a-z]?)\):\s*obtained as", text, re.I)
            if match:
                yield lines[i][0][0][1], max(b[3] for b, _ in lines[i]), match[0], match[1], match[2], "compound"
        else:
            match = re.fullmatch(r"(\d+(?:\.\d+){2,})\s+The (?:preparation|synthesis) of (.+)", text, re.I)
            if not match:
                continue
            name = match[2]
            j = i
            while j + 1 < len(lines) and j < i + 2 and name.endswith("-"):
                if lines[j + 1][0][0][1] - lines[j][0][0][1] > 26 * scale:
                    break
                j += 1
                name += text_lines[j]
                text += text_lines[j]
            # Remove superscript citations only when explicitly raised and
            # separated into a distinct PDF span. Keep their raw heading.
            end_box, citation = max(lines[j], key=lambda part: part[0][2])
            if (citation.isdigit() and name.endswith(citation) and
                    end_box[3] + 2 * scale < max(b[3] for b, _ in lines[j])):
                name = name[:-len(citation)].strip()
            if len(name) >= 5 and not name.endswith("-"):
                yield lines[i][0][0][1], max(b[3] for b, _ in lines[j]), text, name, match[1], "section"


def _section_regions(db, processing, page, spans, width, height, scale):
    """Collect one embedded figure or a compact group of bond paths and atom labels."""
    headers = list(_sections(spans, scale))
    if not headers:
        return
    objects = [(i, kind, json.loads(b)) for i, kind, b in db.execute(
        "SELECT object_index, kind, pixel_box FROM page_objects WHERE processing_id=? AND page_index=? "
        "AND kind IN ('image','form','path') AND nesting_level=0 ORDER BY object_index", (processing, page))]
    for h, (top, start, heading, name, label, origin) in enumerate(headers):
        stop = headers[h + 1][0] if h + 1 < len(headers) else height
        limit = min(start + 170 * scale, stop)
        if origin == "section":
            limit = min([limit, *(b[1] for b, t in spans
                        if start <= b[1] < limit and re.match(r"(?:According|Synthesized|Following)\b", t))])
        else:
            # Characterisation tables place a small molecule to the left of the NMR data.
            limit = min([limit, *(b[1] for b, t in spans if start <= b[1] < limit and "HRMS" in t)])
        right = width * (0.34 if origin == "compound" else 0.62)
        area = [(i, kind, b) for i, kind, b in objects if start <= b[1] < limit and b[2] < right and b[3] <= limit]
        large = [(i, kind, b) for i, kind, b in area if kind != "path" and b[2] - b[0] >= 35 * scale]
        if len(large) == 1 and origin == "section":
            obj, kind, box = large[0]
        else:
            paths = [(i, b) for i, kind, b in area if kind == "path" and b[3] - b[1] > scale]
            if len(paths) < 4 or large:
                continue
            obj = paths[0][0]
            kind = "bond_paths"
            boxes = [b for _, _, b in area]
            y_min, y_max = min(b[1] for b in boxes), max(b[3] for b in boxes)
            boxes.extend(b for b, t in spans if len(t) <= 12 and b[2] < right and
                         max(start, y_min - 14 * scale) <= b[1] < min(limit, y_max + 14 * scale))
            box = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                   max(b[2] for b in boxes), max(b[3] for b in boxes)]
        if box[2] - box[0] < 24 * scale or box[3] - box[1] < 15 * scale:
            continue
        yield (obj, kind, box, (heading, re.sub(r"\s*-\s*", "-", name).strip(), label), origin, stop)


def _si_figures(db, index, destination):
    query = """
        SELECT a.zotero_parent_id, a.attachment_id, p.processing_id, p.page_index,
               p.display_label, p.preview_path, p.pixel_to_source, p.dpi, p.width_px, p.height_px
        FROM current_attachments a JOIN pages p USING (processing_id)
        WHERE a.role='si' AND a.status='processed' AND p.dpi IS NOT NULL
        ORDER BY a.attachment_id, p.page_index
    """
    for row in db.execute(query):
        parent, attachment, processing, page, label, preview, transform, dpi, width, height = row
        positions = db.execute(
            "SELECT object_index, kind, pixel_box FROM page_objects WHERE processing_id=? AND page_index=? "
            "AND kind IN ('image', 'form') AND nesting_level=0 ORDER BY object_index", (processing, page)
        ).fetchall()
        tops = [json.loads(raw_box)[1] for _, _, raw_box in positions]
        scale = dpi / 72
        spans = [(json.loads(bounds), text) for bounds, text in db.execute(
            "SELECT pixel_box, text FROM text_spans WHERE processing_id=? AND page_index=? "
            "AND origin='pdf_text' ORDER BY span_index", (processing, page))]
        regions = []
        for obj, kind, raw_box in positions:
            box = json.loads(raw_box)
            w, h = box[2] - box[0], box[3] - box[1]
            if not (30 * scale <= w <= 0.57 * width and 20 * scale <= h <= 0.25 * height):
                continue
            found = _header(spans, box, scale)
            if found:
                next_top = min((y for y in tops if y > box[3]), default=height)
                regions.append((obj, kind, box, found, "compound", next_top))
        if any(re.search(r"(?:preparation|synthesis|obtained as)", text, re.I) for _, text in spans):
            regions.extend(_section_regions(db, processing, page, spans, width, height, scale))
        seen = set()
        used_objects = set()
        for obj, kind, box, found, origin, next_top in regions:
            heading, name, number = found
            pad = 7 * scale if kind == "bond_paths" and origin == "compound" else 2 * scale
            bounds = clipped_box(box, width, height, pad=round(pad))
            if kind == "image":
                # Keep the padding clear of the preceding heading's descenders.
                adjacent = [b[3] for b, _ in spans if bounds[1] <= b[3] <= box[1] and b[0] < box[2] and b[2] > box[0]]
                if adjacent:
                    bounds = (bounds[0], min(round(box[1]), round(max(adjacent)) + 1), *bounds[2:])
            if obj in used_objects or bounds in seen or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                continue
            seen.add(bounds)
            used_objects.add(obj)
            path = index / preview
            data = path.read_bytes()
            if sha256(data).hexdigest() != path.stem:
                raise ValueError(f"page image fails verification at {attachment}/{page}")
            with Image.open(BytesIO(data)) as image:
                crop = save_png(destination, image.crop(bounds))
            embedded = set()
            if kind == "bond_paths" and origin == "compound":
                embedded = {text for b, text in spans
                            if bounds[0] <= b[0] < bounds[2] and bounds[1] <= b[1] < bounds[3]
                            and re.fullmatch(r"[A-Z]\d+[a-z]?", text)}
            yield {
                "parent": parent, "attachment": attachment, "page_index": page, "page_label": label,
                "object_index": obj, "kind": kind, "heading": heading, "name": name, "label": number,
                "label_origin": origin, "crop": crop, "page_preview": preview, "pixel_box": list(bounds),
                "embedded_labels": ",".join(sorted(embedded)),
                "source_box": list(source_coordinates(bounds, json.loads(transform))), "dpi": dpi,
                **_ion_evidence(spans, box[3], next_top),
            }


def _resolve_names(names, jar, java):
    if not names:
        return {}
    command = [java, "-Dfile.encoding=UTF-8", "-jar", str(jar), "-o", "extendedsmi"]
    run = subprocess.run(command, input="\n".join(names) + "\n", capture_output=True,
                         encoding="utf-8", errors="replace", check=True, timeout=300)
    values = run.stdout.splitlines()
    if len(values) != len(names):
        raise ValueError("OPSIN output count differs from submitted headings")
    return dict(zip(names, values, strict=True))


def _structure(value):
    if not value:
        return {"status": "unresolved"}
    params = Chem.SmilesParserParams()
    params.parseName = False
    mol = Chem.MolFromInchi(value) if value.startswith("InChI=") else Chem.MolFromSmiles(value, params)
    if mol is None or not mol.GetNumAtoms() or any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        return {"status": "unresolved"}
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    smiles = Chem.MolToSmiles(mol)
    inchi, code, _, _, _ = rdinchi.MolToInchi(mol)
    recovered = Chem.MolFromInchi(inchi) if inchi and code in (0, 1) else None
    status = "candidate"
    if recovered is None or Chem.MolToSmiles(recovered) != smiles:
        status = "roundtrip_review"
    elif any(site.specified != Chem.StereoSpecified.Specified for site in Chem.FindPotentialStereo(mol)):
        status = "stereo_review"
    fragments = Counter()
    for part in Chem.GetMolFrags(mol, asMols=True):
        fragments[(Chem.MolToSmiles(part), Chem.GetFormalCharge(part))] += 1
    return {
        "status": status, "graph": smiles, "formula": rdMolDescriptors.CalcMolFormula(mol),
        "inchi": inchi, "components": len(Chem.GetMolFrags(mol)), "charge": Chem.GetFormalCharge(mol),
        "component_detail": json.dumps([{"graph": smi, "charge": charge, "count": n}
                                        for (smi, charge), n in sorted(fragments.items())]),
    }


def _write_rows(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _group_graphs(records):
    groups = defaultdict(list)
    for row in records:
        if row.get("graph"):
            groups[row["graph"]].append(row)
    for graph, members in sorted(groups.items()):
        yield {"graph": graph, "formula": members[0]["formula"], "inchi": members[0]["inchi"],
               "sources": len(members), "status": ",".join(sorted({r["status"] for r in members}))}


def _group_sources(db, figures, origins, cache, stage):
    """Link every attachment and its observed graph candidates without assigning splits."""
    files = {key: (parent, fingerprint) for key, parent, fingerprint in db.execute(
        "SELECT attachment_id, zotero_parent_id, content_sha256 FROM current_attachments ORDER BY attachment_id"
    )}
    evidence = {}

    def register(record_id, attachment, graph=None):
        parent, fingerprint = files[attachment]
        if record_id not in evidence:
            evidence[record_id] = {
                "record_id": record_id, "literature_families": [parent] if parent else [],
                "original_sha256s": [fingerprint] if fingerprint else [],
                "candidate_structure_key": graph, "eligible": False,
            }
        return record_id

    for attachment in files:
        register(f"attachment-{attachment}", attachment)
    for row in figures:
        key = f"figure-{row['attachment']}-{row['page_index']}-{row['object_index']}"
        row["record_id"] = register(key, row["attachment"], row.get("graph"))
    for row in origins:
        graph = cache[row["value"]].get("graph")
        identifier = graph or "unparsed:" + row["value"]
        key = f"table-{row['attachment']}-" + sha256(identifier.encode()).hexdigest()
        row["record_id"] = register(key, row["attachment"], graph)
    partition = build_partition(evidence.values(), provisional=True)
    (stage / "provisional-groups.json").write_text(json.dumps(partition) + "\n", encoding="utf-8")
    return {key: partition[key] for key in ("record_count", "group_count", "eligible_count", "report_sha256")}


def _visual_checks(figures, readings, stage):
    """Compare optional local image transcriptions. Never promote a row to verified."""
    by_id = {row["record_id"]: row for row in figures}
    checks = {}
    with Path(readings).open(encoding="utf-8-sig", newline="") as stream:
        for reading in csv.DictReader(stream):
            key = reading["record_id"]
            figure = by_id.get(key)
            if not figure or key in checks or Path(figure["crop"]).stem != reading["crop_sha256"]:
                raise ValueError("duplicate, missing or changed figure in visual readings")
            visual = _structure(reading["visual_smiles"])
            if not visual.get("graph"):
                verdict = "image_review"
            elif not figure.get("graph"):
                verdict = "heading_unresolved"
            elif visual["graph"] != figure["graph"]:
                verdict = "graph_conflict"
            else:
                verdict = "same_graph"
            figure["visual_check"] = verdict
            figure["visual_graph"] = visual.get("graph")
            if verdict != "same_graph":
                figure["review"] = verdict
            elif figure["formula_check"] != "conflict":
                figure["review"] = "pending_independent_review"
            checks[key] = {
                "record_id": key, "crop": figure["crop"], "heading": figure["heading"],
                "heading_graph": figure.get("graph"), "visual_smiles": reading["visual_smiles"],
                "visual_graph": visual.get("graph"), "visual_formula": visual.get("formula"),
                "visual_inchi": visual.get("inchi"), "visual_status": visual["status"],
                "visual_formula_check": _formula_check({**figure, **visual}) if visual.get("graph") else "unavailable",
                "visual_check": verdict, "note": reading["note"],
            }
    if checks:
        _write_rows(stage / "visual-checks.csv", list(next(iter(checks.values()))), checks.values())
    return Counter(r["visual_check"] for r in checks.values())


def extract(index, output, jar, java="java", readings=None):
    index, output = Path(index).resolve(), Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError("choose a new directory for this evidence snapshot")
    uri = (index / "intake.sqlite3").as_uri() + "?mode=ro"
    with TemporaryDirectory(dir=output.parent) as work, closing(sqlite3.connect(uri, uri=True)) as db:
        stage = Path(work) / "evidence"
        (stage / "artifacts").mkdir(parents=True)
        db.execute("BEGIN")
        figures = list(_si_figures(db, index, stage))
        parsed = _resolve_names(sorted({r["name"] for r in figures}), jar, java)
        fields = ["status", "graph", "formula", "inchi", "components", "charge", "component_detail"]
        cells = db.execute("""
            SELECT a.zotero_parent_id, a.attachment_id, s.member, s.row_number, s.column_id,
                   s.column_label, s.sample_label, s.value
            FROM structure_cells s JOIN current_attachments a USING(processing_id)
            WHERE a.status='processed' ORDER BY a.attachment_id,s.member,s.row_number,s.column_id
        """)
        cache = {}
        origins = []
        for item, attachment, member, row, column, label, sample, value in cells:
            if value not in cache:
                cache[value] = _structure(value)
            origins.append({"parent": item, "attachment": attachment, "member": member,
                            "row": row, "column": column, "field": label, "sample": sample, "value": value})
        for figure in figures:
            figure.update(_structure(parsed[figure["name"]]))
            figure["evidence"] = "name_to_opsin_to_rdkit"
            figure["formula_check"] = _formula_check(figure)
            figure["review"] = "formula_conflict" if figure["formula_check"] == "conflict" else "pending_image_check"
        grouping = _group_sources(db, figures, origins, cache, stage)
        checked = _visual_checks(figures, readings, stage) if readings else {}
        labels_per_graph = defaultdict(set)
        for row in figures:
            if row.get("graph"):
                labels_per_graph[row["parent"], row["graph"]].add(row["label"])
        for row in figures:
            flags = []
            if row["embedded_labels"] and row["embedded_labels"] != row["label"]:
                flags.append("embedded_label_review")
            if row.get("components", 0) > 1:
                flags.append("component_charge_review")
            if row.get("graph") and len(labels_per_graph[row["parent"], row["graph"]]) > 1:
                flags.append("multiple_labels_for_structure")
            if row["formula_check"] == "neutral_only":
                flags.append("adduct_convention_review")
            row["flags"] = ",".join(flags)
        _write_rows(stage / "table-sources.csv",
                    ["record_id", "parent", "attachment", "member", "row", "column", "field", "sample", "value"], origins)
        _write_rows(stage / "table-structures.csv", ["value", *fields],
                    ({"value": raw, **result} for raw, result in cache.items()))
        _write_rows(stage / "unique-structures.csv", ["graph", "formula", "inchi", "sources", "status"],
                    _group_graphs(cache[r["value"]] for r in origins))
        figure_fields = [
            "record_id", "parent", "attachment", "page_index", "page_label", "object_index", "kind", "heading", "name",
            "label", "label_origin", "embedded_labels", "crop", "page_preview", "pixel_box", "source_box", "dpi",
            *fields, "evidence",
            "ion_formula", "ion_adduct", "formula_check", "visual_check", "visual_graph", "review", "flags"
        ]
        _write_rows(stage / "si-candidates.csv", figure_fields, figures)
        priority = [row for row in figures if row["status"] != "candidate" or row["flags"] or
                    row["formula_check"] == "conflict" or
                    row.get("visual_check") in ("image_review", "graph_conflict")]
        _write_rows(stage / "si-priority-review.csv", figure_fields, priority)
        if output.parent == index.parent:
            write_gallery(stage, index, figures, priority)
        report = {
            "input_runs": [list(row) for row in db.execute(
                "SELECT run_id,manifest_sha256 FROM runs WHERE run_id IN (SELECT run_id FROM current_attachments)"
            )],
            "rdkit": rdBase.rdkitVersion, "opsin_sha256": sha256(Path(jar).read_bytes()).hexdigest(),
            "table_cells": len(origins), "table_strings": len(cache),
            "table_graphs": len({r["graph"] for r in cache.values() if r.get("graph")}),
            "table_status_by_string": Counter(r["status"] for r in cache.values()),
            "si_figures": len(figures), "si_unique_crops": len({r["crop"] for r in figures}),
            "si_status_by_figure": Counter(r["status"] for r in figures),
            "si_graphs": len({r["graph"] for r in figures if r.get("graph")}),
            "si_formula_check": Counter(r["formula_check"] for r in figures),
            "si_visual_checks": checked,
            "si_priority_review": len(priority),
            "readings_sha256": sha256(Path(readings).read_bytes()).hexdigest() if readings else None,
            "provisional_groups": grouping,
            "independently_verified_pairs": 0,
        }
        (stage / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        stage.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--opsin-jar", type=Path, default=Path(sys.prefix) / "share/opsin/opsin-cli-2.10.0-jar-with-dependencies.jar")
    parser.add_argument("--java", default="java")
    parser.add_argument("--readings", type=Path, help="private CSV of local visual readings keyed by record ID and crop SHA-256")
    args = parser.parse_args()
    print(json.dumps(extract(args.index, args.output, args.opsin_jar, args.java, args.readings)))
