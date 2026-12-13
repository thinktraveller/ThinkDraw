"""Measure whether conventional vertical orientations reduce training error."""
from pathlib import Path
import argparse
import json
import math
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fit_bridges import describe
from fit_orientation import ACS1996, generate_layout, measure_shape, orient, render, rotate, training_pairs
from layout_trials.bridges import linkages, options, utility
from layout_trials.projection import can_reproject, height_features, negative


def choose_base(mol, baseline, mode):
    links = linkages(mol)
    if len(links) >= 3 and mode != "direct":
        _, pose, stats = max(options(mol, baseline, ACS1996.bond_length_pt, links),
                             key=lambda item: utility(item[2], mode))
        if stats["clash"] <= .01:
            return pose
    return orient(mol, baseline, snap="zigzag", direction=())


def search(directory, fingerprint, font):
    horiz = [("oxygen_x",), ("acyclic", "oxygen_x"), ("-ring_heavy", "oxygen_x"),
             ("-ring_n", "acyclic", "oxygen_x"), ("branched", "-ring_heavy", "oxygen_x"),
             ("terminal_x", "oxygen_x"), ("-ring_x", "oxygen_x"), ("label_x",)]
    vert = [(), ("ketone",), ("carbonyl",), ("oxo",), ("left",), ("right",), ("alkene",),
            ("ketone", "carbonyl", "left"), ("ketone", "carbonyl", "right"),
            ("ketone", "carbonyl", "alkene"), ("ketone", "alkene", "left"),
            ("carbonyl", "alkene"), ("carbonyl", "left"), ("carbonyl", "right"),
            ("alkene", "ketone", "carbonyl"), ("alkene", "carbonyl", "right"),
            ("ketone", "carbonyl", "alkene", "right")]
    modes = ("direct", "low", "wide", "balanced", "bridge")
    costs, groups = [], []
    for category, mol, ref in training_pairs(directory, fingerprint):
        before = generate_layout(mol).baseline.coordinates
        can_flip = can_reproject(mol)
        cache = {}
        def loss(xy):
            p = np.asarray(xy)
            key = tuple(np.round((p - p.mean(axis=0)).ravel(), 3))
            if key not in cache:
                cache[key] = measure_shape(ref, render(mol, xy, font))["metrics"]["projected_ink_distance"]
            return cache[key]
        groups.append(category)
        row = {}
        for mode in modes:
            xy = choose_base(mol, before, mode)
            f = describe(mol, xy)
            for h in horiz:
                xx = rotate(xy, math.pi) if negative(f, h) else xy
                vf = height_features(mol, xx)
                values = loss(xx), loss([(x, -y) for x, y in xx]) if can_flip else None
                for v in vert:
                    row[mode, h, v] = values[int(can_flip and negative(vf, v))]
        costs.append(row)
    groups = np.asarray(groups)
    base = np.array([r["direct", ("oxygen_x",), ()] for r in costs])
    def summarize(values):
        return {"score": float(.5 * (np.mean(values) + np.median(values))), "mean": float(np.mean(values)),
                "median": float(np.median(values)), "p90": float(np.percentile(values, 90)),
                "improved": int((values < base - .001).sum()), "worse": int((values > base + .001).sum()),
                "medians": {str(k):float(np.median(values[groups == k])) for k in np.unique(groups)}}
    ranking = []
    for k in costs[0]:
        ranking.append({"mode": k[0], "x": k[1], "y": k[2], **summarize(np.array([r[k] for r in costs]))})
    ranking.sort(key=lambda r:(r["score"], r["p90"]))
    return dict(split="dev_train", training_sha256=fingerprint, count=len(groups), dpi=216,
                baseline=summarize(base), candidate_count=len(ranking), ranking=ranking)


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
