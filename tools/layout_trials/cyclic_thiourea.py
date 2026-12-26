"""Development-only orientation for fused cyclic thioureas and Se/Te analogues.

Use generate_layout in place of the automatic layout function during a trial.
The packaged Skill and its fixed-layout path do not import this module.
"""
from __future__ import annotations

from dataclasses import replace
import math

from rdkit import Chem

from thinkdraw.layout import _fit_canvas, generate_layout as standard_layout
from thinkdraw.orientation import rotate


# Count all three together: a molecule with both C=Se and C=Te has no
# unambiguous axis, even if only one of those carbons is in the fused ring.
_TERMINAL = Chem.MolFromSmarts("[#6]=[S,Se,Te;D1;+0]")
_RING = Chem.MolFromSmarts("[#6;+0]1~[#7;+0]~[c]~[c]~[#7;+0]~1")


def terminal_axis(mol: Chem.Mol) -> tuple[int, int] | None:
    """Find one C=S/Se/Te on an N-C-N ring fused across the aromatic edge."""
    if len(Chem.GetMolFrags(mol)) != 1 or any(a.GetFormalCharge() for a in mol.GetAtoms()):
        return None
    anchors = mol.GetSubstructMatches(_TERMINAL, maxMatches=2)
    if len(anchors) != 1:
        return None
    carbon, terminal = anchors[0]
    for center, _, left, right, _ in mol.GetSubstructMatches(_RING):
        if center == carbon and mol.GetRingInfo().NumBondRings(
            mol.GetBondBetweenAtoms(left, right).GetIdx()
        ) > 1:
            return carbon, terminal
    return None


def generate_layout(mol: Chem.Mol):
    """Rotate the entire final pose, preserving the pre-rule drawing for review."""
    layout = standard_layout(mol)
    axis = terminal_axis(mol)
    if axis is None or "coordination_clearance" in layout.rules:
        return layout
    points = layout.final.coordinates
    (cx, cy), (tx, ty) = (points[i] for i in axis)
    angle = math.atan2(cx - tx, cy - ty)
    if abs(angle) < 1e-9:
        return layout
    moved = tuple(rotate(points, angle))
    final = replace(layout.final, coordinates=moved, canvas=_fit_canvas(moved))
    return replace(layout, final=final, rules=layout.rules + ("fused_thiourea_axis_down",))
