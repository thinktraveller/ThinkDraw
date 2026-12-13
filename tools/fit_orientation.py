"""Search a small, fixed family of proper-rotation rules on the training split.

The result is a ranked table of generic choices for development. It contains
no per-structure decisions. Only a complete paired reevaluation can promote one.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import sys

import numpy as np
from PIL import Image
from rdkit.Chem.Draw import rdMolDraw2D

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "skills/thinkdraw"), str(ROOT)]
from thinkdraw.formats import _render
from thinkdraw.identity import resolve_identity
from thinkdraw.layout import _fit_canvas, generate_layout, positioned_molecule, DrawingLayout, ACS1996
from thinkdraw.orientation import orient, rotate, axes
from src.thinkdraw_review.literature import measure_shape


def render(mol, points, font):
    canvas = _fit_canvas(points)
    factor = 216.0 / canvas.dpi
    canvas = replace(canvas, dpi=216.0, width_px=math.ceil(canvas.width_px * factor),
                     height_px=math.ceil(canvas.height_px * factor))
    drawing = DrawingLayout(tuple(points), canvas, ACS1996)
    prepared = rdMolDraw2D.PrepareMolForDrawing(positioned_molecule(mol, drawing), addChiralHs=False)
    data = _render(prepared, drawing, font, rdMolDraw2D.MolDraw2DCairo)
    return Image.open(BytesIO(data)).convert("L")


def training_pairs(directory, expected_hash):
    directory = directory.resolve()
    if directory.name != "dev_train":
        raise ValueError("only dev_train is accepted")
    data = (directory / "references.json").read_bytes()
    if sha256(data).hexdigest() != expected_hash:
        raise ValueError("training snapshot changed")
    rows = json.loads(data)
    if (not 1 <= len(rows) <= 100 or any(r["split"] != "dev_train" or not r["eligible"] for r in rows)
            or len({r["inchi"] for r in rows}) != len(rows)):
        raise ValueError("requires a qualified unique training roster")
    for row in rows:
        path = (directory / row["image"]).resolve()
        if path.parent != directory or path.name != row["sample_id"] + ".png":
            raise ValueError("unexpected training image path")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != row["image_sha256"]:
            raise ValueError("training image changed")
        ref = Image.open(BytesIO(raw)).convert("L").crop(row["area_px"])
        identity = resolve_identity({"mode": "autonomous", "inchi": row["inchi"]})
        if identity.status != "resolved":
            raise ValueError("training structure unavailable")
        yield row["category"], identity.mol, ref


def search(directory, expected_hash, font):
    # Cache both possible directions for each orientation, avoiding a render
    # for every logical rule. This also prevents per-record cherry picking.
    candidates = (("none", 0), ("nearest", 15), ("flat", 30), ("zigzag", 15), ("zigzag", 30))
    measurements, groups = [], []
    for category, mol, reference in training_pairs(directory, expected_hash):
        groups.append(category)
        original = generate_layout(mol).baseline.coordinates
        table = []
        for snap, limit in candidates:
            points = orient(mol, original, snap=snap, limit=limit, direction=())
            features = axes(mol, points)
            costs = [measure_shape(reference, render(mol, pose, font))["metrics"]["projected_ink_distance"]
                     for pose in (points, rotate(points, math.pi))]
            table.append((features, costs))
        measurements.append(table)
    names = list(measurements[0][0][0])
    directions = [()] + [(prefix + key,) for key in names for prefix in ("", "-")]
    directions += [(a, b) for a in ("carbonyl_up", "oxygen_y", "label_x", "-ring_x")
                   for b in ("label_x", "-ring_x", "oxygen_y", "terminal_x", "-terminal_x", "branch_x")
                   if a != b]
    base = np.array([row[0][1][0] for row in measurements])
    groups = np.asarray(groups)
    results = []
    for k, (snap, limit) in enumerate(candidates):
        for direction in directions:
            costs = []
            for row in measurements:
                features, values = row[k]
                reverse = False
                for name in direction:
                    value = features[name.lstrip("-")]
                    if abs(value) > 0.01:
                        reverse = (value < 0) != name.startswith("-")
                        break
                costs.append(values[int(reverse)])
            values = np.array(costs)
            summary = {cat: float(np.median(values[groups == cat])) for cat in sorted(set(groups.tolist()))}
            score = 0.5 * np.median(values) + 0.5 * np.mean(values)
            results.append({"snap": snap, "limit": limit, "direction": direction, "score": float(score),
                            "median": float(np.median(values)), "mean": float(np.mean(values)),
                            "p90": float(np.percentile(values, 90)), "paired_delta": float(np.median(values - base)),
                            "by_category": summary})
    results.sort(key=lambda row: (row["score"], len(row["direction"]), row["p90"]))
    return {"training_sha256": expected_hash, "split": "dev_train", "count": len(base),
            "method": "0.5 median plus 0.5 mean projected ink distance at 216 dpi", "baseline_median": float(np.median(base)),
            "candidate_count": len(results), "ranking": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("train", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", type=Path, default=Path("C:/Windows/Fonts/arial.ttf"))
    args = parser.parse_args()
    report = search(args.train, args.sha256, args.font)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(json.dumps({**report, "ranking": report["ranking"][:3]}, indent=2))
