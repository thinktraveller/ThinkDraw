"""Select conservative fallback gates on hashed training images alone."""
import argparse
from itertools import product
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fit_orientation import ACS1996, generate_layout, measure_shape, orient, render, training_pairs
from layout_trials.bridges import arrange, geometry, linkages, utility
from layout_trials.projection import height_features


def train(directory, fingerprint, font):
    rows, groups, before, after = [], [], [], []
    length = ACS1996.bond_length_pt
    for category, mol, ref in training_pairs(directory, fingerprint):
        original = generate_layout(mol).baseline.coordinates
        previous = orient(mol, original, snap="zigzag", direction=("oxygen_x",))
        alternative = arrange(mol, original, length)
        proposed = alternative[0] if alternative else previous
        links = linkages(mol)
        tilt, gain = 0.0, 0.0
        if links:
            a = geometry(previous, links, length)
            b = geometry(proposed, links, length)
            tilt = a["tilt"]
            gain = utility(b, "balanced") - utility(a, "balanced")
        h = height_features(mol, previous)
        rows.append((len(links), tilt, gain, h["oxo"], h["carbonyl"]))
        groups.append(category)
        original_cost, proposed_cost = [
            measure_shape(ref, render(mol, xy, font))["metrics"]["projected_ink_distance"]
            for xy in (previous, proposed)]
        before.append(original_cost)
        after.append(proposed_cost)
    base = np.array(before)
    groups = np.array(groups)
    def summarize(cost):
        diff = cost - base
        return {"mean": float(cost.mean()), "median": float(np.median(cost)),
                "p90": float(np.percentile(cost, 90)), "worst_increase": float(diff.max()),
                "better": int((diff < -0.001).sum()), "worse": int((diff > 0.001).sum()),
                "score": float(.5 * (cost.mean() + np.median(cost)) + np.maximum(0, diff).mean()),
                "medians": {str(k):float(np.median(cost[groups == k])) for k in np.unique(groups)}}
    rankings = []
    for n, bend, margin, upper in product((2,3,4,5), (0, .05, .15, .3), (.15, .4, 1, 2.5), (-2,-.6,-.3,0)):
        selected = np.array([(count >= n and tilt >= bend and gain >= margin)
                             or (oxo < upper and carbonyl < -0.3)
                             for count, tilt, gain, oxo, carbonyl in rows])
        values = np.where(selected, after, before)
        rankings.append(dict(links=n, tilt=bend, margin=margin, oxo_upper=upper, selected=int(selected.sum()),
                             **summarize(values)))
    rankings.sort(key=lambda r:(r["score"], r["worst_increase"], r["selected"], -r["margin"], -r["links"]))
    return dict(split="dev_train", training_sha256=fingerprint, count=len(rows), dpi=216, baseline=summarize(base),
                unguarded=summarize(np.array(after)), candidate_count=len(rankings), ranking=rankings)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("train", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", type=Path, default=Path("C:/Windows/Fonts/arial.ttf"))
    args = parser.parse_args()
    report = train(args.train, args.sha256, args.font)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(json.dumps({**report, "ranking": report["ranking"][:1]}, indent=2))
