"""Development-only linker candidates from the unpromoted projection trials."""
from __future__ import annotations

import math
from statistics import median

from rdkit import Chem
from rdkit.Chem import rdDepictor

from thinkdraw.orientation import axes, orient, rotate
from .projection import can_reproject, height_features, negative


def linkages(mol):
    """Bonds connecting nonterminal groups outside rings."""
    return [(b.GetBeginAtomIdx(), b.GetEndAtomIdx()) for b in mol.GetBonds()
            if not b.IsInRing() and min(b.GetBeginAtom().GetDegree(), b.GetEndAtom().GetDegree()) >= 2]


def sampled(mol, length, flips, seed):
    """Sample rotatable bonds only. Discard depictions with distorted bond lengths."""
    other = Chem.Mol(mol)
    rdDepictor.Compute2DCoords(other, canonOrient=True, forceRDKit=True, nSample=80, sampleSeed=seed,
                              nFlipsPerSample=flips, permuteDeg4Nodes=True, useRingTemplates=True)
    points = [tuple(map(float, p[:2])) for p in other.GetConformer().GetPositions()]
    lengths = [math.dist(points[b.GetBeginAtomIdx()], points[b.GetEndAtomIdx()]) for b in other.GetBonds()]
    nominal = median(lengths)
    if nominal < 1e-6 or any(abs(d / nominal - 1) > 0.06 for d in lengths):
        return None
    return [(x * length / nominal, y * length / nominal) for x, y in points]


def project(mol, points, links, step=0):
    """Snap the bridge to a conventional zigzag and test its three distinct axes."""
    x, y = 0.0, 0.0
    for i, j in links:
        a, b = points[i], points[j]
        angle = math.atan2(b[1] - a[1], b[0] - a[0])
        x += math.cos(6 * angle)
        y += math.sin(6 * angle)
    if math.hypot(x, y) <= 0.4 * len(links):
        snapped = orient(mol, points, snap="zigzag", direction=())
    else:
        angle = math.remainder(math.pi / 6 - math.atan2(y, x) / 6, math.pi / 3)
        snapped = rotate(points, angle)
    return rotate(snapped, step * math.pi / 3)


def geometry(points, links, length):
    xs, ys = zip(*points)
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    core = {i for pair in links for i in pair}
    run = max(xs[i] for i in core) - min(xs[i] for i in core)
    rise = max(ys[i] for i in core) - min(ys[i] for i in core)
    tilt = sum(max(0, abs(ys[i] - ys[j]) / length - 0.52) for i, j in links)
    # Penalize a close contact rather than hiding it behind a larger bounding box.
    clash = sum(max(0, 0.95 - math.dist(a, b) / length) for i, a in enumerate(points) for b in points[:i])
    return {"width": width / length, "height": height / length, "run": run / length,
            "rise": rise / length, "tilt": tilt, "clash": clash}


def utility(stats, mode):
    x = stats
    shape = x["width"] - x["height"]
    bridge = x["run"] - x["rise"] - 1.5 * x["tilt"]
    value = {"width": x["width"], "wide": shape, "bridge": bridge + 0.2 * shape,
             "balanced": shape + bridge, "low": 0.3 * x["width"] - x["height"]}[mode]
    return value - 30 * x["clash"]


def options(mol, points, length, links):
    seeds = [(0, 0), (3, 42), (4, 7), (2, 43), (5, 13)]
    for i, (flips, seed) in enumerate(seeds):
        try:
            coords = points if i == 0 else sampled(mol, length, flips, seed)
        except (ValueError, RuntimeError):
            continue
        if coords is not None:
            for step in (0, -1, 1):
                pose = project(mol, coords, links, step)
                yield i, pose, geometry(pose, links, length)


def group_direction(mol, points):
    """Orient the weighted centroid of non-ring heteroatoms towards the right."""
    xs = [p[0] for p in points]
    center = sum(xs) / len(xs)
    ring_n = [xs[a.GetIdx()] for a in mol.GetAtoms() if a.IsInRing() and a.GetAtomicNum() == 7]
    if ring_n:
        offset = (center - sum(ring_n) / len(ring_n)) / max(1e-9, max(xs) - min(xs))
        if abs(offset) > 0.01:
            return offset
    weights = {7: 1, 8: 1, 15: 2, 16: 2}
    values = [xs[atom.GetIdx()] for atom in mol.GetAtoms() if not atom.IsInRing()
              for _ in range(weights.get(atom.GetAtomicNum(), 0))]
    if values:
        offset = (sum(values) / len(values) - center) / max(1e-9, max(xs) - min(xs))
        if abs(offset) > 0.01:
            return offset
    return axes(mol, points)["oxygen_x"]


def arrange(mol, points, length):
    """Choose one clear projection from the original and four seeded samples."""
    if mol.GetNumAtoms() > 100 or not can_reproject(mol):
        return None
    links = linkages(mol)
    if len(links) > 24:
        return None
    pose = orient(mol, points, snap="zigzag", direction=())
    label = "dominant_zigzag"
    if len(links) >= 3:
        i, choice, stats = max(options(mol, points, length, links), key=lambda o: utility(o[2], "balanced"))
        if stats["clash"] <= 0.01:
            pose = choice
            label = f"balanced_linkage_sample_{i}"
    if group_direction(mol, pose) < -0.01:
        pose = rotate(pose, math.pi)
    if negative(height_features(mol, pose), ("ketone", "carbonyl", "left")):
        pose = [(x, -y) for x, y in pose]
        label += "_carbonyl_up"
    return pose, label


def guarded_arrangement(mol, points, length):
    """Keep the conventional projection unless a bent bridge or a low oxo group warrants a change."""
    if mol.GetNumAtoms() > 100 or not can_reproject(mol):
        return None
    links = linkages(mol)
    previous = orient(mol, points, snap="zigzag", direction=("oxygen_x",))
    heights = height_features(mol, previous)
    if heights["oxo"] < -0.6 and heights["carbonyl"] < -0.3:
        return arrange(mol, points, length)
    if not 3 <= len(links) <= 24:
        return None
    old = geometry(previous, links, length)
    if old["tilt"] < 0.05:
        return None
    proposal = arrange(mol, points, length)
    if proposal:
        new = geometry(proposal[0], links, length)
        if utility(new, "balanced") - utility(old, "balanced") >= 0.15:
            return proposal
    return None
