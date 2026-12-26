"""Experimental orientation for neutral 2-azaspiro[3.3]heptan-6-ones.

Use this automatic layout entry alongside cyclic_thiourea in a trial copy.
Fixed coordinates and the packaged Skill do not use these rules.
"""
from __future__ import annotations

from dataclasses import replace
import math

from rdkit import Chem

from thinkdraw.layout import LayoutResult, _fit_canvas
from thinkdraw.orientation import rotate
from .cyclic_thiourea import generate_layout as previous_layout, terminal_axis


# The carbonyl carbon and nitrogen must each be opposite the shared carbon.
# R1 excludes further fusions. N substitution may add an acyclic carbonyl.
_CORE = Chem.MolFromSmarts(
    "[O;D1]=[C;R1]1-[CH2;R1]-[C;D4;R2]2(-[CH2;R1]-1)-[CH2;R1]-[N;X3;R1]-[CH2;R1]-2"
)
_FOUR_RING_CARBONYL = Chem.MolFromSmarts("[C;r4]=[O;D1]")


def spiro_ketone_axis(mol: Chem.Mol) -> tuple[int, int] | None:
    """Return the unique four-membered ring C→O unless another rule has priority."""
    if len(Chem.GetMolFrags(mol)) != 1 or any(a.GetFormalCharge() for a in mol.GetAtoms()):
        return None
    if len(mol.GetSubstructMatches(_FOUR_RING_CARBONYL, maxMatches=2)) != 1:
        return None
    match = mol.GetSubstructMatch(_CORE)
    if not match or terminal_axis(mol) is not None:
        return None
    oxygen, carbon = match[:2]
    return carbon, oxygen


def generate_layout(mol: Chem.Mol) -> LayoutResult:
    """Align the ketone with the upper-right diagonal by a single rigid rotation."""
    layout = previous_layout(mol)
    if "coordination_clearance" in layout.rules:
        return layout
    axis = spiro_ketone_axis(mol)
    if axis is None:
        return layout
    points = layout.final.coordinates
    (cx, cy), (ox, oy) = (points[i] for i in axis)
    delta = math.pi / 4 - math.atan2(oy - cy, ox - cx)
    if abs(delta) < 1e-9:
        return layout
    moved = tuple(rotate(points, delta))
    final = replace(layout.final, coordinates=moved, canvas=_fit_canvas(moved))
    return replace(layout, final=final, rules=layout.rules + ("azaspiro_ketone_upper_right",))
