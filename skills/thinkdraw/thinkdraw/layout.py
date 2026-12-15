"""Generate and record two-dimensional layouts in typographic points."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import math
from numbers import Real
import re
from statistics import median

from rdkit import Chem
from rdkit.Chem import rdCoordGen, rdDepictor

from .orientation import orient, rotate


Point = tuple[float, float]


class LayoutError(ValueError):
    """Invalid fixed-layout input, or a structure that could not be laid out."""


@dataclass(frozen=True)
class DrawingStyle:
    bond_length_pt: float = 14.4
    chain_angle_deg: float = 120.0
    line_width_pt: float = 0.6
    bold_width_pt: float = 2.0
    bond_spacing_percent: float = 18.0
    hash_spacing_pt: float = 2.5
    label_margin_pt: float = 1.6
    label_size_pt: float = 10.0
    font_family: str = "Arial"


ACS1996 = DrawingStyle()


@dataclass(frozen=True)
class Canvas:
    width_px: int
    height_px: int
    dpi: float
    origin_pt: Point  # Cartesian point at the top left of the canvas.
    background: str = "#ffffff"

    def to_pixels(self, point: Point) -> Point:
        scale = self.dpi / 72.0
        return ((point[0] - self.origin_pt[0]) * scale,
                (self.origin_pt[1] - point[1]) * scale)


@dataclass(frozen=True)
class DrawingLayout:
    coordinates: tuple[Point, ...]  # indexed by 0-based RDKit atom ID; Y increases upward
    canvas: Canvas
    style: DrawingStyle


@dataclass(frozen=True)
class LayoutResult:
    baseline: DrawingLayout
    final: DrawingLayout
    method: str
    fallbacks: tuple[str, ...]
    rules: tuple[str, ...]

    def to_dict(self, mol: Chem.Mol) -> dict:
        return {
            "unit": "pt",
            "y_axis": "up",
            "method": self.method,
            "fallbacks": self.fallbacks,
            "rules": self.rules,
            "atoms": [{"atom_id": a.GetIdx(), "element": a.GetSymbol(),
                       "charge": a.GetFormalCharge(), "isotope": a.GetIsotope()}
                      for a in mol.GetAtoms()],
            "bonds": [{"bond_id": b.GetIdx(), "begin": b.GetBeginAtomIdx(),
                       "end": b.GetEndAtomIdx(), "type": str(b.GetBondType()),
                       "stereo": str(b.GetStereo())} for b in mol.GetBonds()],
            "baseline": asdict(self.baseline),
            "final": asdict(self.final),
        }


def positioned_molecule(mol: Chem.Mol, drawing: DrawingLayout) -> Chem.Mol:
    """Copy a graph and attach the layout without mutating the input molecule."""
    return _with_points(mol, drawing.coordinates)


def _with_points(mol: Chem.Mol, points: tuple[Point, ...]) -> Chem.Mol:
    if mol.GetNumAtoms() != len(points):
        raise LayoutError("one layout coordinate is required per atom")
    result = Chem.Mol(mol)
    result.RemoveAllConformers()
    conformer = Chem.Conformer(result.GetNumAtoms())
    conformer.Set3D(False)
    for index, (x, y) in enumerate(points):
        conformer.SetAtomPosition(index, (x, y, 0.0))
    result.AddConformer(conformer, assignId=True)
    return result


def _rdkit_coords(mol: Chem.Mol) -> None:
    rdDepictor.Compute2DCoords(mol, canonOrient=True, forceRDKit=True)


def _ring_template_coords(mol: Chem.Mol) -> None:
    rdDepictor.Compute2DCoords(mol, canonOrient=True, forceRDKit=True, useRingTemplates=True)


def _check_geometry(mol: Chem.Mol, points: tuple[Point, ...]) -> None:
    """Screen atom contacts and invisible bends in the shared ACS 1996 projection."""
    # Conservative margins from ChemDraw 23.1 readback with 14.4 pt bonds.
    # A crossing of two bonds alone is legitimate in a projected cage.
    gap = 3.8
    for i, point in enumerate(points):
        for j in range(i):
            if math.dist(point, points[j]) < gap:
                raise LayoutError(f"atoms {j} and {i} are too close (< {gap} pt)")
    for bond in mol.GetBonds():
        i, j = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        x, y = points[i]
        dx, dy = points[j][0] - x, points[j][1] - y
        length = math.hypot(dx, dy)
        for k, (a, b) in enumerate(points):
            if k == i or k == j:
                continue
            # Endpoints are already covered by the atom-to-atom check.
            if (0 < (a - x) * dx + (b - y) * dy < length * length
                    and abs((a - x) * dy - (b - y) * dx) < gap * length):
                raise LayoutError(f"atom {k} is too close to bond {i}-{j} (< {gap} pt)")

    wedged = None
    for atom in mol.GetAtoms():
        if (atom.GetAtomicNum() != 6 or atom.GetDegree() != 2 or atom.GetIsotope()
                or atom.GetFormalCharge() or atom.GetNumRadicalElectrons()
                or any(b.GetBondType() != Chem.BondType.SINGLE for b in atom.GetBonds())):
            continue
        i = atom.GetIdx()
        a, b = (points[n.GetIdx()] for n in atom.GetNeighbors())
        x, y = points[i]
        dot = (a[0] - x) * (b[0] - x) + (a[1] - y) * (b[1] - y)
        if dot > math.cos(math.radians(160)) * math.dist(a, points[i]) * math.dist(b, points[i]):
            continue
        # Two distinct wedge styles can make an otherwise straight bend visible.
        if wedged is None:
            wedged = _with_points(mol, points)
            Chem.WedgeMolBonds(wedged, wedged.GetConformer())
        if len({b.GetBondDir() for b in wedged.GetAtomWithIdx(i).GetBonds()}) == 1:
            raise LayoutError(f"unlabeled carbon {i} is hidden between nearly collinear single bonds")


def _nominal_points(mol: Chem.Mol, style: DrawingStyle) -> tuple[Point, ...]:
    conformer = mol.GetConformer()
    points = tuple((float(x), float(y)) for x, y, _ in conformer.GetPositions())
    if not all(math.isfinite(value) for point in points for value in point):
        raise LayoutError("non-finite coordinates")
    lengths = []
    covalent = []
    for bond in mol.GetBonds():
        length = math.dist(points[bond.GetBeginAtomIdx()], points[bond.GetEndAtomIdx()])
        if length <= 1e-6:
            raise LayoutError("coincident bonded atoms")
        lengths.append(length)
        if bond.GetBondType() in (Chem.BondType.SINGLE, Chem.BondType.DOUBLE,
                                  Chem.BondType.TRIPLE, Chem.BondType.AROMATIC):
            covalent.append(length)
    scale = style.bond_length_pt / median(covalent or lengths) if lengths else 1.0
    result = [(x * scale, y * scale) for x, y in points]
    # Charged metal labels and arrowheads need more space than a skeletal
    # C-C bond. Translate the entire ligand as one unit, conserving every
    # covalent bond and leaving chelating/ring connections untouched.
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.DATIVE or bond.IsInRing():
            continue
        donor, acceptor = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        x, y = result[donor]
        dx, dy = x - result[acceptor][0], y - result[acceptor][1]
        length = math.hypot(dx, dy)
        extra = max(0.0, 2.05 * style.bond_length_pt / length - 1.0)
        if not extra:
            continue
        ligand, pending = {donor}, [donor]
        while pending:
            atom = mol.GetAtomWithIdx(pending.pop())
            for other in atom.GetNeighbors():
                j = other.GetIdx()
                if {atom.GetIdx(), j} == {donor, acceptor} or j in ligand:
                    continue
                ligand.add(j)
                pending.append(j)
        if acceptor not in ligand:
            for i in ligand:
                result[i] = (result[i][0] + extra * dx, result[i][1] + extra * dy)
    return tuple(result)


def _orient_fragment(mol: Chem.Mol, atom_ids: tuple[int, ...], points: list[Point]) -> bool:
    """Use stable ring-axis or terminal-group orientation without reflecting coordinates."""
    included = set(atom_ids)
    ring_bonds = [b for b in mol.GetBonds() if b.IsInRing() and b.GetBeginAtomIdx() in included]
    if ring_bonds:
        # Sixfold averaging aligns a common hexagonal ring axis while leaving other
        # geometries alone when their individual bond directions disagree.
        directions = []
        for bond in ring_bonds:
            x1, y1 = points[bond.GetBeginAtomIdx()]
            x2, y2 = points[bond.GetEndAtomIdx()]
            directions.append(6 * math.atan2(y2 - y1, x2 - x1))
        sine = sum(math.sin(angle) for angle in directions)
        cosine = sum(math.cos(angle) for angle in directions)
        angle = 0.0
        if math.hypot(sine, cosine) >= len(directions) * 0.8:
            angle = -math.atan2(sine, cosine) / 6
    else:
        # Carbon skeletons use the depictor's baseline axis. For an asymmetric
        # end-labelled chain, place the selected non-carbon end on the right.
        terminal = [i for i in atom_ids if mol.GetAtomWithIdx(i).GetDegree() == 1
                    and mol.GetAtomWithIdx(i).GetAtomicNum() not in (1, 6)]
        center_x = sum(points[i][0] for i in atom_ids) / len(atom_ids)
        angle = math.pi if len(terminal) == 1 and points[terminal[0]][0] < center_x else 0.0
    if abs(angle) < 1e-6:
        return False
    cosine, sine = math.cos(angle), math.sin(angle)
    for i in atom_ids:
        x, y = points[i]
        points[i] = (x * cosine - y * sine, x * sine + y * cosine)
    return True


def _fit_canvas(points: tuple[Point, ...]) -> Canvas:
    # Allow space for atom labels around the positional bounds.
    padding = 2.3 * ACS1996.label_size_pt
    x, y = zip(*points)
    for dpi in (600.0, 432.0, 300.0, 144.0):
        width = math.ceil((max(x) - min(x) + 2 * padding) * dpi / 72)
        height = math.ceil((max(y) - min(y) + 2 * padding) * dpi / 72)
        if width * height <= 32_000_000 and max(width, height) < 32768:
            return Canvas(width, height, dpi, (min(x) - padding, max(y) + padding))
    raise LayoutError("autonomous drawing exceeds the supported canvas size")


def clearance_rotations(layout: DrawingLayout):
    """Offer rigid alternatives for autonomous drawings only, never mirrors."""
    for degrees in (180, 60, -60, 30, -30, 120, -120, 90, -90, 150, -150):
        points = tuple(rotate(layout.coordinates, math.radians(degrees)))
        yield degrees, DrawingLayout(points, _fit_canvas(points), layout.style)


def generate_layout(mol: Chem.Mol) -> LayoutResult:
    if mol.GetNumAtoms() == 0:
        raise LayoutError("cannot lay out an empty molecule")
    fallbacks = []
    methods = [("RDDepictor", _rdkit_coords)]
    if mol.GetRingInfo().NumRings():
        methods.append(("RDDepictor_ring_templates", _ring_template_coords))
    methods.append(("CoordGen", rdCoordGen.AddCoords))
    for method, compute in methods:
        copy = Chem.Mol(mol)
        copy.RemoveAllConformers()
        try:
            compute(copy)
            baseline_points = _nominal_points(copy, ACS1996)
            _check_geometry(mol, baseline_points)
        except (RuntimeError, ValueError) as error:
            fallbacks.append(f"{method}: {error}")
        else:
            break
    else:
        raise LayoutError("; ".join(fallbacks))

    points = list(baseline_points)
    fragments = Chem.GetMolFrags(mol)
    rules = []
    if any(b.GetBondType() == Chem.BondType.DATIVE for b in mol.GetBonds()):
        rules.append("coordination_clearance")
    if len(fragments) == 1 and mol.GetNumHeavyAtoms() >= 5 and not rules:
        points = orient(mol, points, snap="zigzag", limit=30, direction=("oxygen_x",))
        rules.append("dominant_zigzag_oxygen_x")
    else:
        for fragment in fragments:
            if _orient_fragment(mol, fragment, points) and "fragment_orientation" not in rules:
                rules.append("fragment_orientation")

    if len(fragments) > 1:
        left = 0.0
        for fragment in fragments:
            xs, ys = zip(*(points[i] for i in fragment))
            offset_x = left - min(xs)
            offset_y = -0.5 * (min(ys) + max(ys))
            for i in fragment:
                x, y = points[i]
                points[i] = (x + offset_x, y + offset_y)
            # Separation permits opposing atom labels and their formal charges.
            left += max(xs) - min(xs) + 2.0 * ACS1996.bond_length_pt
        rules.append("separate_components")

    final_points = tuple(points)
    if len(fragments) > 1:
        _check_geometry(mol, final_points)
    baseline = DrawingLayout(baseline_points, _fit_canvas(baseline_points), ACS1996)
    final = DrawingLayout(final_points, _fit_canvas(final_points), ACS1996)
    return LayoutResult(baseline, final, method, tuple(fallbacks), tuple(rules))


def _finite(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise LayoutError(f"{field} must be a finite number")
    try:
        number = float(value)
    except OverflowError as error:
        raise LayoutError(f"{field} must be a finite number") from error
    if not math.isfinite(number):
        raise LayoutError(f"{field} must be a finite number")
    return number


def fixed_layout(mol: Chem.Mol, specification: Mapping) -> LayoutResult:
    if not isinstance(specification, Mapping) or specification.get("unit") != "pt":
        raise LayoutError("fixed layout must supply coordinates in pt")
    axis = specification.get("y_axis")
    if axis not in ("up", "down"):
        raise LayoutError("fixed layout must declare its Y-axis direction")
    y_sign = 1 if axis == "up" else -1
    coordinates = specification.get("coordinates")
    if not isinstance(coordinates, list) or len(coordinates) != mol.GetNumAtoms() or not coordinates:
        raise LayoutError("fixed layout requires one entry per atom")
    mapped: dict[int, Point] = {}
    for entry in coordinates:
        if not isinstance(entry, Mapping):
            raise LayoutError("each coordinate must contain atom_id, x and y")
        index = entry.get("atom_id")
        if type(index) is not int or not 0 <= index < mol.GetNumAtoms() or index in mapped:
            raise LayoutError("fixed layout atom IDs must match the 0-based atom mapping")
        mapped[index] = (_finite(entry.get("x"), "x"), y_sign * _finite(entry.get("y"), "y"))
    points = tuple(mapped[i] for i in range(mol.GetNumAtoms()))
    for bond in mol.GetBonds():
        if points[bond.GetBeginAtomIdx()] == points[bond.GetEndAtomIdx()]:
            raise LayoutError("fixed layout has coincident bonded atoms")
    _check_geometry(mol, points)

    export = specification.get("export")
    if not isinstance(export, Mapping):
        raise LayoutError("fixed layout requires export conditions")
    width, height = export.get("width_px"), export.get("height_px")
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise LayoutError("width_px and height_px must be positive integers")
    dpi = _finite(export.get("dpi"), "dpi")
    if dpi <= 0:
        raise LayoutError("dpi must be positive")
    origin = export.get("origin_pt")
    if not isinstance(origin, (tuple, list)) or len(origin) != 2:
        raise LayoutError("origin_pt must give the top-left point in the supplied axes")
    origin_pt = (_finite(origin[0], "origin_pt x"), y_sign * _finite(origin[1], "origin_pt y"))
    background = export.get("background")
    if not isinstance(background, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", background):
        raise LayoutError("background must be a six-digit hexadecimal color")
    for field, expected in asdict(ACS1996).items():
        actual = export.get(field)
        if isinstance(expected, float):
            actual = _finite(actual, field)
        if actual != expected:
            raise LayoutError(f"{field} conflicts with ACS 1996")
    canvas = Canvas(width, height, dpi, origin_pt, background.lower())
    for point in points:
        x, y = canvas.to_pixels(point)
        if not (0 <= x < width and 0 <= y < height):
            raise LayoutError("fixed layout atom center lies outside the export canvas")
    drawing = DrawingLayout(points, canvas, ACS1996)
    return LayoutResult(drawing, drawing, "provided", (), ())
