"""Prepare a private, bounded local development corpus from independent image readings.

Input is a frozen intake snapshot and a reviewed CSV. The caller supplies the split
and a training quota per group of related papers. No holdout image is exported.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image, ImageOps
from rdkit import Chem, DataStructs
from rdkit.Chem import rdFingerprintGenerator

from .evidence import _formula_check, _structure
from .partition import DEVELOPMENT_SPLITS, build_partition, export_development


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def _drawing_area(image, caption):
    """Keep the original PNG. Only the optional normalized analysis excludes a caption."""
    w, h = image.size
    area = [0, 0, w, h]
    if caption:
        rows = np.where((np.asarray(image.convert("L")) < 175).any(axis=1))[0]
        sections = np.split(rows, np.where(np.diff(rows) > 4)[0] + 1)
        if (len(sections) != 2 or sections[1][0] < 0.75 * h or
                len(sections[1]) > 0.2 * h or sections[1][0] - sections[0][-1] < 0.065 * h):
            raise ValueError("could not safely separate the compound caption")
        area[3] = int((sections[1][0] + sections[0][-1]) // 2)
    return area


def _shape_signature(image, area):
    ink = ImageOps.invert(image.crop(area).convert("L"))
    box = ink.point(lambda x: 255 if x > 80 else 0).getbbox()
    if not box:
        raise ValueError("empty image")
    scaled = np.asarray(ImageOps.pad(ink.crop(box), (64, 64), Image.Resampling.LANCZOS), dtype=float)
    return scaled.flatten() / max(np.linalg.norm(scaled), 1e-9)


def _stratum(mol):
    # All accepted SI readings currently require a neutral single component.
    stereos = len(Chem.FindPotentialStereo(mol))
    rings = mol.GetRingInfo().NumRings()
    count = mol.GetNumHeavyAtoms()
    difficulty = "complex" if stereos > 1 or rings >= 3 or count >= 20 else "standard"
    if any(a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for a in mol.GetAtoms()):
        category = "tetrahedral"
    elif stereos:
        category = "double_bond_stereo"
    elif rings >= 2:
        category = "polycyclic"
    else:
        category = "organic"
    return category, difficulty


def _diverse(rows, n):
    """Cover each stratum then maximize minimum Morgan distance with stable ties."""
    if n < 1 or n > len(rows):
        raise ValueError("quota outside reviewed pool")
    selected = []
    remaining = sorted(rows, key=lambda r: r["crop_sha256"])
    generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048, includeChirality=True)
    fps = {r["record_id"]: generator.GetFingerprint(Chem.MolFromSmiles(r["visual_smiles"])) for r in rows}
    covered = Counter()
    distances = dict.fromkeys(fps, 1.0)
    for _ in range(n):
        best = max(remaining, key=lambda r: (
            not covered[r["category"], r["difficulty"]], distances[r["record_id"]]))
        selected.append(best)
        remaining.remove(best)
        covered[best["category"], best["difficulty"]] += 1
        for row in remaining:
            key = row["record_id"]
            distances[key] = min(distances[key], 1.0 - DataStructs.TanimotoSimilarity(
                fps[key], fps[best["record_id"]]))
    return selected


def _check_reading(figure, reading, evidence):
    if figure["status"] != "candidate" or figure["flags"] or figure["formula_check"] != "consistent":
        return "intake_flags_or_formula", None
    if figure["visual_check"] not in ("", "same_graph"):
        return "unresolved_prior_review", None
    required = ("page_index", "object_index", "label", "name", "heading", "inchi", "formula", "graph",
                "ion_formula", "ion_adduct", "parent", "attachment", "page_preview")
    if any(not figure[field].strip() for field in required) or not reading["review_note"].strip():
        return "missing_source_locator_or_review", None
    path = (evidence / figure["crop"]).resolve()
    if not path.is_relative_to(evidence.resolve()) or path.stem != reading["crop_sha256"] or _file_hash(path) != path.stem:
        raise ValueError("unbound or altered image reading")
    smi = reading["visual_smiles"]
    structure = _structure(smi)
    if structure["status"] != "candidate":
        return structure["status"], None
    if (any(structure[k] != figure[k] for k in ("graph", "inchi", "formula")) or
            _formula_check({**figure, **structure}) != "consistent"):
        return "graph_or_formula_conflict", None
    if _structure(figure["inchi"])["graph"] != structure["graph"]:
        return "inchi_roundtrip_conflict", None
    mol = Chem.MolFromSmiles(smi)
    category, difficulty = _stratum(mol)
    with Image.open(path) as image:
        area = _drawing_area(image, bool(reading["caption"]))
        signature = _shape_signature(image, area)
    return {**figure, **reading, "category": category, "difficulty": difficulty, "area_px": area,
            "reference_kind": "literature_only",
            "field_sources": {"graph_inchi_formula": "independent image reading checked against heading via OPSIN",
                              "composition": "SI ion formula with specified adduct",
                              "name_label": "SI heading or numbered section", "image": "source crop identified by SHA-256"}}, signature


def prepare(evidence, database, readings, policy, output):
    if output.exists():
        raise FileExistsError(output)
    frozen = json.loads((evidence / "provisional-groups.json").read_text(encoding="utf-8"))
    fingerprint = frozen.pop("report_sha256")
    if frozen["mode"] != "provisional" or sha256(json.dumps(
            frozen, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != fingerprint:
        raise ValueError("inconsistent provisional snapshot")
    known = {i: group["group_id"] for group in frozen["groups"] for i in group["record_ids"]}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        files = {a: (p, h) for a, p, h in conn.execute(
            "SELECT attachment_id, zotero_parent_id, content_sha256 FROM current_attachments")}
    figures = {row["record_id"]: row for row in _csv(evidence / "si-candidates.csv")}
    if set(figures) != {k for k in known if k.startswith("figure-")} or (
            set(files) != {k.split("-", 1)[1] for k in known if k.startswith("attachment-")}):
        raise ValueError("snapshot roster changed")
    config = json.loads(policy.read_text(encoding="utf-8"))
    reserve = set(config["reserve_groups"])
    if not reserve <= set(known.values()):
        raise ValueError("unknown reserve group")
    pools, reject, seen, shapes = defaultdict(list), {}, set(), {}
    for reading in _csv(readings):
        rid = reading["record_id"]
        if rid in seen or rid not in figures or known[rid] in reserve:
            raise ValueError("invalid, repeated or reserved reading")
        seen.add(rid)
        item = figures[rid]
        if item["parent"] not in config["papers"] or files[item["attachment"]][0] != item["parent"]:
            raise ValueError("missing or mismatched paper")
        if set(reading) != {"record_id", "visual_smiles", "review_note", "caption", "crop_sha256"}:
            raise ValueError("unexpected image-reading columns")
        result, shape = _check_reading(item, reading, evidence)
        if shape is None:
            reject[rid] = result
        else:
            shapes[rid] = shape
            pools[item["parent"]].append(result)
    selected, assignments = {}, {}
    for parent, options in config["papers"].items():
        split = options["split"]
        if split not in DEVELOPMENT_SPLITS:
            raise ValueError("only development sources may be used")
        for row in _diverse(pools[parent], options["quota"]):
            key = row["record_id"]
            selected[key] = row
            assignments[key] = split
    if len(selected) > 100 or len({r["inchi"] for r in selected.values()}) != len(selected):
        raise ValueError("the pilot requires at most 100 unique structures")
    if set(assignments.values()) != set(DEVELOPMENT_SPLITS):
        raise ValueError("both development partitions are required")
    # Retain every provisional connection as a conservative constraint, including
    # candidate-only formula/table matches. Candidate links do not verify identity.
    records, reserved = [], {}
    for key, group in known.items():
        attachment = key.split("-")[1]
        parent, digest = files[attachment]
        if not digest or known["attachment-" + attachment] != group:
            raise ValueError("missing original fingerprint or broken evidence link")
        families = ["provisional:" + group] + ([parent] if parent else [])
        row = {"record_id": key, "literature_families": families, "original_sha256s": [digest]}
        if key in selected:
            row.update(eligible=True, structure_key=selected[key]["graph"], inchi=selected[key]["inchi"])
        records.append(row)
        if group in reserve:
            reserved[key] = "holdout"
    near = []
    ids = sorted(shapes)
    for j, a in enumerate(ids):
        for b in ids[:j]:
            if figures[a]["parent"] != figures[b]["parent"] and float(shapes[a] @ shapes[b]) >= 0.92:
                near.append([a, b])
    partition = build_partition(records, assignments=assignments, frozen_assignments=reserved, near_duplicates=near)
    split_by_id = partition["effective_assignments"]
    if (partition["frozen_conflicts"] or any(split_by_id.get(k) != v for k, v in assignments.items())
            or partition["crossings"]["effective"]["relations"]):
        raise ValueError("quarantine conflicting family, duplicate or reserved assignments before export")
    key = secrets.token_bytes(32)
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "pilot"
        stage.mkdir()
        _json(stage / "private-partition.json", partition)
        _json(stage / "verified-pools.json", pools)
        _json(stage / "excluded.json", reject)
        _json(stage / "policy.json", config)
        summary = {"purpose": "local development only", "provisional_sha256": fingerprint,
                   "readings_sha256": _file_hash(readings), "partition_sha256": partition["report_sha256"],
                   "pool_count": len(shapes), "exclusions": Counter(reject.values()), "pilot_count": len(selected),
                   "groups_reserved_without_verified_benchmark": len(reserve),
                   "crossings": partition["crossings"]["effective"]["pairs_by_kind"],
                   "near_duplicate_pairs_across_papers": len(near), "splits": {}}
        by_inchi = {r["inchi"]: r for r in selected.values()}
        for split in DEVELOPMENT_SPLITS:
            rows = export_development(partition, split=split, key=key)
            path = stage / split
            path.mkdir()
            (path / "draw.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            refs = []
            for row in rows:
                item = by_inchi[row["inchi"]]
                if split_by_id[item["record_id"]] != split:
                    raise ValueError("exported row crossed partitions")
                source = evidence / item["crop"]
                target = path / (row["sample_id"] + ".png")
                target.write_bytes(source.read_bytes())
                if _file_hash(target) != item["crop_sha256"]:
                    raise ValueError("reference image changed")
                refs.append({**row, "split": split, "eligible": True, "group": "autonomous",
                             "category": item["category"], "difficulty": item["difficulty"],
                             "structure_key": item["graph"], "source_record": item["record_id"],
                             "visual_smiles": item["visual_smiles"], "area_px": item["area_px"],
                             "image": target.name, "image_sha256": item["crop_sha256"]})
            _json(path / "references.json", refs)
            summary["splits"][split] = {"count": len(rows), "categories": Counter(r["category"] for r in refs),
                                        "difficulty": Counter(r["difficulty"] for r in refs),
                                        "families": len({known[r["source_record"]] for r in refs}),
                                        "draw_sha256": _file_hash(path / "draw.jsonl"),
                                        "references_sha256": _file_hash(path / "references.json")}
        _json(stage / "summary.json", summary)
        stage.rename(output)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("evidence", "database", "readings", "policy", "output"):
        parser.add_argument(name, type=Path)
    print(json.dumps(prepare(**vars(parser.parse_args())), indent=2))
