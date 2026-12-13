"""General orientation rules learned on independent diagram measurements.

Only proper rotations are used. No template coordinates, reference images,
molecule identifiers or fitted model weights are required at inference.
"""
from __future__ import annotations

import math

from rdkit import Chem


def rotate(points, angle):
    c, s = math.cos(angle), math.sin(angle)
    return [(x * c - y * s, x * s + y * c) for x, y in points]


def dominant_axis(mol, points):
    """Fit one sixfold axis, giving non-ring skeleton bonds extra influence."""
    x, y, total = 0.0, 0.0, 0.0
    for bond in mol.GetBonds():
        a, b = points[bond.GetBeginAtomIdx()], points[bond.GetEndAtomIdx()]
        angle = math.atan2(b[1] - a[1], b[0] - a[0])
        weight = 1 if bond.IsInRing() else 2
        x += weight * math.cos(6 * angle)
        y += weight * math.sin(6 * angle)
        total += weight
    return math.atan2(y, x) / 6, math.hypot(x, y) / max(total, 1)


def axes(mol, points):
    """Properties that decide which end of an otherwise equivalent axis is up."""
    atoms = list(mol.GetAtoms())
    xs, ys = zip(*points)
    # Express these offsets in units of the larger span.
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-9)
    dx = [(x - mx) / span for x in xs]
    dy = [(y - my) / span for y in ys]
    ring_x, ring_y, label_x, label_y, branch_x, ox, oy, tail, carbonyl = [], [], [], [], [], [], [], [], []
    for i, atom in enumerate(atoms):
        if atom.IsInRing():
            ring_x.append(dx[i])
            ring_y.append(dy[i])
        if atom.GetAtomicNum() in (7, 8, 15, 16):
            label_x.append(dx[i])
            label_y.append(dy[i])
        if atom.GetDegree() > 2 and not atom.IsInRing():
            branch_x.append(dx[i])
        if atom.GetDegree() == 1 and atom.GetAtomicNum() == 8:
            bond = atom.GetBonds()[0]
            if bond.GetBondType() == Chem.BondType.DOUBLE:
                j = bond.GetOtherAtomIdx(i)
                oy.append(dy[i] - dy[j])
                ox.append(dx[i])
                if atoms[j].GetAtomicNum() == 6:
                    carbonyl.append(dy[i] - dy[j])
        if atom.GetDegree() == 1 and atom.GetAtomicNum() == 6:
            tail.append(dx[i])
    def average(v):
        return sum(v) / max(1, len(v))
    return {"ring_x": average(ring_x), "ring_y": average(ring_y),
            "label_x": average(label_x), "label_y": average(label_y), "branch_x": average(branch_x),
            "oxygen_x": average(ox), "oxygen_y": average(oy), "terminal_x": average(tail),
            "carbonyl_up": average(carbonyl)}


def orient(mol, points, *, snap, direction, limit=30):
    """Snap the prevailing chain angle, then choose direction from graph features."""
    angle, confidence = dominant_axis(mol, points)
    if confidence > 0.20 and snap != "none":
        offset = {"flat": 0, "zigzag": math.pi / 6, "nearest": 0}[snap]
        period = math.pi / (6 if snap == "nearest" else 3)
        turn = math.remainder(offset - angle, period)
        if abs(turn) <= math.radians(limit) + 1e-6:
            points = rotate(points, turn)
    if direction:
        features = axes(mol, points)
        for test in direction:
            v = features[test.lstrip("-")]
            if abs(v) > 0.01:
                if (v < 0) != test.startswith("-"):
                    points = rotate(points, math.pi)
                break
    return points
