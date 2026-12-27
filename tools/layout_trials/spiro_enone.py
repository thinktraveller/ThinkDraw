"""Development-only orientation of E-ethylidene spirocyclopentanones.

Chain this module after spiro_ketone for automatic layout trials only.
"""
from __future__ import annotations

from dataclasses import replace
import math

from rdkit import Chem

from thinkdraw.layout import LayoutResult, _fit_canvas
from thinkdraw.orientation import rotate
from .spiro_ketone import generate_layout as previous_layout


# The slash pair requires carbonyl C and methyl on opposite sides of C=C.
# Match a symmetric four- or six-membered companion ring with N/O opposite
# the spiro atom. Only the five-membered ring supplies the orientation axis.
_ENONE = "[O;D1]=[C;R1]1/[C;R1](=[CH;R0]/[CH3])-[CH2;R1]-[C;D4;R2]2(-[CH2;R1]-1)-"
_CORES = tuple(
    Chem.MolFromSmarts(_ENONE + arm + "[N,O;R1]-" + arm + "2")
    for arm in ("[CH2;R1]-", "[CH2;R1]-[CH2;R1]-")
)


def enone_axis(mol: Chem.Mol) -> tuple[int, int, int] | None:
    """Return ring alkene C, external CH and adjacent carbonyl C in one core."""
    if mol.GetRingInfo().NumRings() != 2 or len(Chem.GetMolFrags(mol)) != 1:
        return None
    if any(a.GetFormalCharge() or a.GetNumRadicalElectrons() for a in mol.GetAtoms()):
        return None
    for query in _CORES:
        hit = mol.GetSubstructMatch(query, useChirality=True)
        if hit:
            # Leave other stereochemical decisions to the existing layout.
            if len(Chem.FindPotentialStereo(mol)) != 1:
                return None
            _, carbonyl, ring, outer = hit[:4]
            return ring, outer, carbonyl
    return None


def generate_layout(mol: Chem.Mol) -> LayoutResult:
    """Place the exocyclic alkene to the right without flipping the drawing."""
    layout = previous_layout(mol)
    if "coordination_clearance" in layout.rules:
        return layout
    axis = enone_axis(mol)
    if axis is None:
        return layout
    points = layout.final.coordinates
    (x, y), (tx, ty), (cx, cy) = (points[i] for i in axis)
    dx, dy = tx - x, ty - y
    # Rotation alone cannot put the carbonyl above a rightward alkene
    # when the two branches have the opposite planar arrangement.
    if dx * (cy - y) - dy * (cx - x) <= 0:
        return layout
    delta = -math.atan2(dy, dx)
    if abs(delta) < 1e-9:
        return layout
    moved = tuple(rotate(points, delta))
    final = replace(layout.final, coordinates=moved, canvas=_fit_canvas(moved))
    return replace(layout, final=final, rules=layout.rules + ("spiro_enone_ethylidene_right",))
