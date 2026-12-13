"""Score both ends and both vertical projections using molecular graph properties.

The output is a coordinate proposal for re-drawing from the original graph.
No stored drawing or finished raster is transformed.
"""
import math

from rdkit import Chem


def height_features(mol, points):
    carbonyls, ketones, oxo, unsaturated = [], [], [], []
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.DOUBLE or bond.IsInRing():
            continue
        a, b = bond.GetBeginAtom(), bond.GetEndAtom()
        if a.GetAtomicNum() == 8:
            a, b = b, a
        x1, y1 = points[a.GetIdx()]
        x2, y2 = points[b.GetIdx()]
        norm = math.hypot(x2 - x1, y2 - y1) or 1.0
        if b.GetAtomicNum() == 8:
            dy = (y2 - y1) / norm
            oxo.append(dy)
            if a.GetAtomicNum() == 6:
                carbonyls.append((x1, dy))
                if all(n.GetAtomicNum() in (1, 6) or n.GetIdx() == b.GetIdx() for n in a.GetNeighbors()):
                    ketones.append(dy)
        elif a.GetAtomicNum() == b.GetAtomicNum() == 6:
            unsaturated.append((y2 - y1) * (x2 - x1) / (norm * norm))

    def avg(seq):
        return sum(seq) / max(1, len(seq))

    ordered = sorted(carbonyls)
    return {"ketone": avg(ketones), "oxo": avg(oxo),
            "carbonyl": avg([y for _, y in ordered]), "alkene": avg(unsaturated),
            "left": ordered[0][1] if ordered else 0, "right": ordered[-1][1] if ordered else 0}


def negative(features, keys):
    for name in keys:
        value = features[name.lstrip("-")]
        if abs(value) > 0.01:
            return (value < 0) != name.startswith("-")
    return False


def can_reproject(mol):
    """Avoid changing wedge conventions or axes with potentially fixed chirality."""
    return (all(atom.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED for atom in mol.GetAtoms())
            and all(bond.GetStereo() in (Chem.BondStereo.STEREONONE, Chem.BondStereo.STEREOE,
                                         Chem.BondStereo.STEREOZ, Chem.BondStereo.STEREOTRANS,
                                         Chem.BondStereo.STEREOCIS) for bond in mol.GetBonds()))
