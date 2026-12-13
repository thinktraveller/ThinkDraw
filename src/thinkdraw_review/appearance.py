"""Measure geometry and appearance where reference evidence can be matched."""

from dataclasses import dataclass
from itertools import combinations
import math
import re
from statistics import median
import xml.etree.ElementTree as ET

import numpy as np
from rdkit import Chem

from .drawing import DrawingPart, is_digest, is_text, number, point


LAYOUT_METRICS = frozenset({"projected_ink_distance", "log_aspect_error",
                            "atom_position_mae_pt", "bond_length_mae_pt", "bond_angle_mae_deg",
                            "bond_crossing_count_error", "close_atom_pair_count_error"})
STYLE_MEASUREMENTS = ("bond_stroke_width_pt", "label_size_pt", "bond_spacing_percent", "label_margin_pt")
STYLE_METRICS = frozenset({*(f"{name}_error" for name in STYLE_MEASUREMENTS),
                           "label_bbox_mae_pt", "font_mismatch", "oxygen_height_ratio_error"})


@dataclass(frozen=True)
class ReferenceGeometry:
    coordinates: tuple[tuple[float, float], ...]
    origin: tuple[float, float]
    evidence: str
    label_boxes: dict[int, tuple]


def _box(value) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 4 and all(map(number, value)) and (
        value[0] < value[2] and value[1] < value[3]
    )


def read_geometry(data: dict, mol: Chem.Mol) -> ReferenceGeometry:
    if not isinstance(data, dict) or not is_text(data.get("evidence")):
        raise ValueError("missing independent geometry evidence")
    if data.get("unit") != "pt" or data.get("y_axis") not in ("up", "down"):
        raise ValueError("reference geometry must declare point units and a Y-axis direction")
    points, origin = data.get("coordinates"), data.get("origin_pt")
    if not isinstance(points, list) or len(points) != mol.GetNumAtoms() or not all(map(point, points)) or not point(origin):
        raise ValueError("reference geometry requires an origin and one point per independent atom index")
    boxes = data.get("label_boxes_pt", {})
    atom_keys = {str(i) for i in range(len(points))}
    if not isinstance(boxes, dict) or any(
        key not in atom_keys or not _box(value) for key, value in boxes.items()
    ):
        raise ValueError("label boxes must give valid canvas-relative, Y-down bounds for reference atom indices")
    sign = 1 if data["y_axis"] == "up" else -1
    return ReferenceGeometry(tuple((x, sign * y) for x, y in points), (origin[0], sign * origin[1]),
                             data["evidence"], {int(key): tuple(value) for key, value in boxes.items()})


def atom_mapping(reference: Chem.Mol, output: Chem.Mol, spec: dict, *, require_evidence: bool = False) -> tuple:
    """Return output indices in reference order, accepting only verified graph matches."""
    count = reference.GetNumAtoms()
    if count != output.GetNumAtoms():
        raise ValueError("atom counts do not support a bijection")
    params = Chem.SubstructMatchParameters()
    params.useChirality = True
    params.useEnhancedStereo = True
    params.maxMatches = 2
    params.uniquify = False
    supplied = spec.get("atom_map")
    if supplied is None and not require_evidence:
        matches = output.GetSubstructMatches(reference, params)
        if len(matches) != 1:
            raise ValueError("graph matching is absent or ambiguous; supply an independently verified atom map")
        return matches[0], "unique_chiral_graph_match"
    if not is_text(spec.get("mapping_evidence")):
        raise ValueError("missing independent atom mapping evidence")
    if not isinstance(supplied, list) or any(type(i) is not int for i in supplied) or sorted(supplied) != list(range(count)):
        raise ValueError("atom map must map every reference index to a unique output atom index")
    # Constrain the match to the supplied bijection, while retaining all native
    # chemical atom and bond properties in the query and target.
    target, query = Chem.Mol(output), Chem.Mol(reference)
    params.atomProperties = ["thinkdraw_review_map"]
    for i, j in enumerate(supplied):
        query.GetAtomWithIdx(i).SetProp("thinkdraw_review_map", str(i))
        target.GetAtomWithIdx(j).SetProp("thinkdraw_review_map", str(i))
    if target.GetSubstructMatch(query, params) != tuple(supplied):
        raise ValueError("supplied atom map does not preserve the independently verified graph")
    return tuple(supplied), spec["mapping_evidence"]


def _angle(a, b, c) -> float | None:
    u, v = a - b, c - b
    norm = np.linalg.norm(u) * np.linalg.norm(v)
    return math.degrees(math.acos(np.clip(u @ v / norm, -1, 1))) if norm else None


def _orientation(a, b, c) -> float:
    u, v = b - a, c - a
    return u[0] * v[1] - u[1] * v[0]


def _crossings(coordinates: np.ndarray, edges: list) -> list:
    crossings = []
    for (a, b), (c, d) in combinations(edges, 2):
        if len({a, b, c, d}) != 4:
            continue
        p, q, r, s = coordinates[[a, b, c, d]]
        if _orientation(p, q, r) * _orientation(p, q, s) < 0 and _orientation(r, s, p) * _orientation(r, s, q) < 0:
            crossings.append([[a, b], [c, d]])
    return crossings


def _close_pairs(coordinates: np.ndarray, edges: list, minimum: float) -> list:
    bonded = {tuple(sorted(edge)) for edge in edges}
    return [[a, b] for a, b in combinations(range(len(coordinates)), 2)
            if (a, b) not in bonded and math.dist(coordinates[a], coordinates[b]) < minimum]


def _align(want: np.ndarray, got: np.ndarray, method: str) -> np.ndarray:
    if method == "none":
        return got
    center = want.mean(axis=0)
    centered = got - got.mean(axis=0)
    if method == "rigid":
        left, _, right = np.linalg.svd(centered.T @ (want - center))
        orientation = -1 if np.linalg.det(left @ right) < 0 else 1
        centered = centered @ left @ np.diag([1, orientation]) @ right
    return centered + center


def measure_layout(mol: Chem.Mol, ref: ReferenceGeometry, part: DrawingPart, mapping: tuple,
                   *, alignment: str, close_atom_distance_pt: float) -> dict:
    want = np.asarray(ref.coordinates) - ref.origin
    observed = np.asarray(part.layout.coordinates)[list(mapping)] - part.layout.canvas.origin_pt
    got = _align(want, observed, alignment)
    edges = [(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()) for bond in mol.GetBonds()]
    crossings = {"reference": _crossings(want, edges), "output": _crossings(got, edges)}
    close_pairs = {"reference": _close_pairs(want, edges, close_atom_distance_pt),
                   "output": _close_pairs(got, edges, close_atom_distance_pt)}

    positions = [{"atom": i, "output_atom": mapping[i], "reference": want[i].tolist(),
                  "output": observed[i].tolist(), "aligned_output": got[i].tolist(),
                  "error_pt": math.dist(want[i], got[i])} for i in range(len(want))]
    lengths = [{"atoms": [a, b], "reference_pt": math.dist(want[a], want[b]),
                "output_pt": math.dist(got[a], got[b])} for a, b in edges]
    angles = []
    missing_angles = []
    for atom in mol.GetAtoms():
        b = atom.GetIdx()
        for a, c in combinations([neighbor.GetIdx() for neighbor in atom.GetNeighbors()], 2):
            left, right = _angle(want[a], want[b], want[c]), _angle(got[a], got[b], got[c])
            if left is None or right is None:
                missing_angles.append([a, b, c])
            else:
                angles.append({"atoms": [a, b, c], "reference_deg": left, "output_deg": right})
    return {
        "status": "measured", "evidence": ref.evidence, "alignment": alignment,
        "coordinate_frame": "canvas-relative pt, x right, y up",
        "metrics": {
            "atom_position_mae_pt": sum(pos["error_pt"] for pos in positions) / len(positions),
            "bond_length_mae_pt": sum(abs(x["reference_pt"] - x["output_pt"]) for x in lengths) / len(lengths) if lengths else None,
            "bond_angle_mae_deg": sum(abs(x["reference_deg"] - x["output_deg"]) for x in angles) / len(angles) if angles else None,
            "bond_crossing_count_error": abs(len(crossings["reference"]) - len(crossings["output"])),
            "close_atom_pair_count_error": abs(len(close_pairs["reference"]) - len(close_pairs["output"])),
        },
        "positions": positions, "bond_lengths": lengths, "angles": angles, "unmeasurable_angles": missing_angles,
        "bond_crossings": crossings, "close_atom_pairs": close_pairs,
    }


def _stroke_widths(svg: bytes, dpi: float) -> list:
    strokes = []
    for path in ET.fromstring(svg).findall(".//{http://www.w3.org/2000/svg}path"):
        bond = re.search(r"\bbond-(\d+)\b", path.get("class", ""))
        width = re.search(r"(?:^|;)\s*stroke-width:(\d+(?:\.\d+)?|\.\d+)px(?:;|$)", path.get("style", ""))
        if bond and width and "L" in path.get("d", ""):
            strokes.append({"bond": int(bond[1]), "width_pt": float(width[1]) * 72 / dpi,
                            "path_px": path.get("d")})
    return strokes


def _overlapping_boxes(boxes: dict) -> list:
    overlapping = []
    for (i, a), (j, b) in combinations(sorted(boxes.items()), 2):
        if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
            overlapping.append([i, j])
    return overlapping


def measure_style(reference: dict, geometry: ReferenceGeometry | None, part: DrawingPart,
                  mapping: tuple | None, receipt: dict) -> dict:
    if not isinstance(reference, dict) or not is_text(reference.get("evidence")):
        return {"status": "unassessable", "reason": "missing_independent_style_evidence"}
    measured = reference.get("measurements")
    if not isinstance(measured, dict):
        return {"status": "unassessable", "reason": "missing_reference_style_measurements"}
    cdxml = ET.fromstring(part.files["cdxml"])
    strokes = _stroke_widths(part.files["svg"], part.layout.canvas.dpi)
    label_nodes = cdxml.findall("./page/fragment/n/t/s")
    observed = {
        "bond_stroke_width_pt": median(s["width_pt"] for s in strokes) if strokes else None,
        "label_size_pt": median(float(node.get("size")) for node in label_nodes) if label_nodes else None,
        "bond_spacing_percent": float(cdxml.get("BondSpacing")),
        "label_margin_pt": float(cdxml.get("MarginWidth")),
    }
    metrics = {f"{field}_error": abs(measured[field] - value)
               for field, value in observed.items() if value is not None and number(measured.get(field))}
    fonts = {node.get("id"): node.get("name") for node in cdxml.findall("./fonttable/font")}
    font = receipt.get("font") if isinstance(receipt.get("font"), dict) else {}
    observed.update(font_family=fonts.get(cdxml.get("LabelFont")), font_sha256=font.get("sha256"))
    if is_digest(measured.get("font_sha256")):
        if is_digest(observed["font_sha256"]):
            metrics["font_mismatch"] = int(measured["font_sha256"].lower() != observed["font_sha256"].lower())
    elif is_text(measured.get("font_family")):
        metrics["font_mismatch"] = int(measured["font_family"] != observed["font_family"])

    label_report = {}
    if geometry is not None and mapping is not None and geometry.label_boxes:
        by_reference = {str(j + 2): i for i, j in enumerate(mapping)}
        boxes = {}
        for node in cdxml.findall("./page/fragment/n"):
            label = node.find("./t")
            if label is not None and node.get("id") in by_reference:
                try:
                    values = tuple(map(float, label.get("BoundingBox", "").split()))
                except ValueError:
                    continue
                if _box(values):
                    boxes[by_reference[node.get("id")]] = values
        shared = sorted(geometry.label_boxes.keys() & boxes.keys())
        if shared:
            metrics["label_bbox_mae_pt"] = sum(
                abs(want - got) for i in shared for want, got in zip(geometry.label_boxes[i], boxes[i])
            ) / (4 * len(shared))
        label_report = {"reference_boxes_pt": geometry.label_boxes, "output_boxes_pt": boxes,
                        "matched_atoms": shared, "missing_atoms": sorted(geometry.label_boxes.keys() - boxes.keys()),
                        "new_atoms": sorted(boxes.keys() - geometry.label_boxes.keys()),
                        "reference_overlaps": _overlapping_boxes(geometry.label_boxes),
                        "output_overlaps": _overlapping_boxes(boxes)}
    return {"status": "measured" if metrics else "unassessable", "evidence": reference["evidence"], "metrics": metrics,
            "reference": measured, "output": observed, "bond_strokes": strokes, "label_boxes": label_report,
            "cdxml_declared_style_fields": ["bond_spacing_percent", "label_margin_pt"],
            "reason": None if metrics else "no_comparable_style_measurements"}
