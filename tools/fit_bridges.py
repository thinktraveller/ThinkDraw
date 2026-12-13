"""Compare a fixed geometry search family only on a hashed training directory."""
from __future__ import annotations

import argparse
from itertools import product
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fit_orientation import ACS1996, axes, generate_layout, measure_shape, orient, render, rotate, training_pairs
from layout_trials.bridges import linkages, options, utility


def describe(mol, points):
    features = axes(mol, points)
    weights = {6: 0, 7: 1, 8: 1, 15: 2, 16: 2}
    centers = {k: [] for k in ("ring_n", "ring_heavy", "branched", "acyclic", "carbonyl")}
    for i, atom in enumerate(mol.GetAtoms()):
        z = atom.GetAtomicNum()
        if atom.IsInRing() and z == 7:
            centers["ring_n"].append(i)
        if atom.IsInRing() and z != 6:
            centers["ring_heavy"].append(i)
        if not atom.IsInRing() and weights.get(z, 0):
            centers["acyclic"].extend([i] * weights[z])
        if atom.GetDegree() >= 4:
            centers["branched"].append(i)
        if z == 6 and any(b.GetOtherAtom(atom).GetAtomicNum() == 8 and b.GetBondTypeAsDouble() == 2
                          for b in atom.GetBonds()):
            centers["carbonyl"].append(i)
    x = np.array(points)[:, 0]
    for tag, ids in centers.items():
        features[tag] = float((np.mean(x[ids]) - np.mean(x)) / np.ptp(x)) if ids and np.ptp(x) else 0
    return features


def search(directory, expected, font):
    modes = ("width", "wide", "bridge", "balanced", "low")
    cuts = (2, 3, 4, 5)
    counts = (1, 2, 5)
    directions = [("oxygen_x",), ("oxygen_y", "oxygen_x"), ("label_x",), ("carbonyl_up", "oxygen_x"),
                  ("-ring_heavy", "oxygen_x"), ("-ring_n", "oxygen_x"), ("acyclic", "oxygen_x"),
                  ("branched", "-ring_heavy", "oxygen_x"), ("-carbonyl", "oxygen_x"), ("terminal_x", "oxygen_x"),
                  ("-label_x",), ("-ring_x", "oxygen_x")]
    choices = list(product(cuts, counts, modes, directions))
    rows, classes, base = [], [], []
    for category, mol, ref in training_pairs(directory, expected):
        layout = generate_layout(mol)
        cache = {}
        def distance(pose):
            p = np.asarray(pose)
            key = tuple(np.round((p - p.mean(axis=0)).ravel(), 3))
            if key not in cache:
                cache[key] = measure_shape(ref, render(mol, pose, font))["metrics"]["projected_ink_distance"]
            return cache[key]
        classes.append(category)
        default = distance(orient(mol, layout.baseline.coordinates, snap="zigzag", direction=("oxygen_x",)))
        base.append(default)
        links = linkages(mol)
        selected = {}
        if len(links) >= min(cuts):
            opts = list(options(mol, layout.baseline.coordinates, ACS1996.bond_length_pt, links))
            for count, mode in product(counts, modes):
                _, pose, _ = max((o for o in opts if o[0] < count), key=lambda o: utility(o[2], mode))
                f = describe(mol, pose)
                costs = (distance(pose), distance(rotate(pose, math.pi)))
                for direction in directions:
                    rev = next(((f[k.lstrip("-")] < 0) != k.startswith("-") for k in direction
                                if abs(f[k.lstrip("-")]) > 0.01), False)
                    selected[count, mode, direction] = costs[int(rev)]
        rows.append([default if len(links) < cut else selected[count, mode, direction]
                     for cut, count, mode, direction in choices])
    base = np.array(base)
    classes = np.array(classes)
    def stats(values):
        return {"score": float(0.5 * (np.mean(values) + np.median(values))),
                "median": float(np.median(values)), "mean": float(np.mean(values)),
                "p90": float(np.percentile(values, 90)),
                "improved": int((values < base - 0.001).sum()), "worse": int((values > base + 0.001).sum()),
                "by_category": {str(k): float(np.median(values[classes == k])) for k in np.unique(classes)}}
    rankings = []
    for (cut, count, mode, direction), values in zip(choices, np.array(rows).T, strict=True):
        rankings.append({"cut": cut, "count": count, "mode": mode, "direction": list(direction), **stats(values)})
    rankings.sort(key=lambda r: (r["score"], r["p90"], r["count"]))
    return {"training_sha256": expected, "split": "dev_train", "count": len(rows), "dpi": 216,
            "baseline": stats(base), "candidate_count": len(rankings), "ranking": rankings}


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
    print(json.dumps({**report, "ranking": report["ranking"][:2]}, indent=2))
