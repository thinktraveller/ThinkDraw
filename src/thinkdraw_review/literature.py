"""Image-only development measurements. Never substitute these for original pixels.

A manually marked capital O and a nominal bond establish a scale-free style
measurement. A separate projected-ink distance compares overall shape without
claiming an atom map, interatomic distances or a known source DPI.
"""
from __future__ import annotations

import math
import re
from statistics import median
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image, ImageOps

from .drawing import point


def _gray(decoded):
    if decoded.contract["mode"] not in {"RGB", "L", "RGBA"}:
        raise ValueError("literature measurement requires 8-bit grayscale or RGB")
    array = decoded.samples
    if array.shape[2] == 1:
        return Image.fromarray(array[:, :, 0])
    image = Image.fromarray(array)
    if image.mode == "RGBA":
        white = Image.new("RGB", image.size, "white")
        white.paste(image, mask=image.getchannel("A"))
        image = white
    return image.convert("L")


def _box(analysis, image):
    area = analysis.get("area_px")
    if (not isinstance(area, list) or len(area) != 4 or any(type(x) is not int for x in area)
            or not 0 <= area[0] < area[2] <= image.width or not 0 <= area[1] < area[3] <= image.height):
        raise ValueError("invalid reviewed drawing area")
    return area


def measure_oxygen(gray, analysis):
    """Measure ink boundaries on the source, starting from a reviewed O center."""
    center, bond = analysis.get("oxygen_center_px"), analysis.get("bond_px")
    if not point(center) or not isinstance(bond, list) or len(bond) != 2 or not all(map(point, bond)):
        raise ValueError("expected one oxygen center and two bond endpoints")
    x0, y0, x1, y1 = _box(analysis, gray)
    if any(not (x0 <= x < x1 and y0 <= y < y1) for x, y in [center, *bond]):
        raise ValueError("mark outside drawing area")
    length = math.dist(*bond)
    if length < 10:
        raise ValueError("reference bond too short for a capital-letter measurement")
    cx, cy = center
    radius = 0.38 * length
    left, top = max(x0, math.floor(cx - radius)), max(y0, math.floor(cy - radius))
    right, bottom = min(x1, math.ceil(cx + radius)), min(y1, math.ceil(cy + radius))
    mask = np.asarray(gray.crop((left, top, right, bottom))) <= 160
    # Keep only the 8-connected component closest to the manually marked
    # center. The uninked hole of an O places its nearest ink off center.
    yy, xx = np.nonzero(mask)
    if not len(xx):
        raise ValueError("no oxygen ink near mark")
    closest = np.argmin((xx + left + 0.5 - cx) ** 2 + (yy + top + 0.5 - cy) ** 2)
    pending = [(int(xx[closest]), int(yy[closest]))]
    component = set(pending)
    while pending:
        x, y = pending.pop()
        for v in range(max(0, y - 1), min(mask.shape[0], y + 2)):
            for u in range(max(0, x - 1), min(mask.shape[1], x + 2)):
                if mask[v, u] and (u, v) not in component:
                    component.add((u, v))
                    pending.append((u, v))
    xs, ys = zip(*component)
    box = [min(xs) + left, min(ys) + top, max(xs) + left + 1, max(ys) + top + 1]
    width, height = box[2] - box[0], box[3] - box[1]
    if (not 0.62 <= width / height <= 1.32 or not 0.28 <= height / length <= 0.75
            or not box[0] < cx < box[2] or not box[1] < cy < box[3]):
        raise ValueError("ambiguous oxygen component")
    return {"box_px": box, "height_px": height, "bond_px": bond, "length_px": length,
            "oxygen_height_ratio": height / length}


def _projection(gray):
    # Translation and one uniform scale factor only. No mirroring, rotation,
    # anisotropic scaling, or matching to an alternative reference pose.
    ink = ImageOps.invert(gray)
    box = ink.point(lambda p: 255 if p > 80 else 0).getbbox()
    if not box or min(box[2] - box[0], box[3] - box[1]) < 3:
        raise ValueError("insufficient drawing area")
    cropped = ink.crop(box)
    normalized = ImageOps.contain(cropped, (144, 144), Image.Resampling.LANCZOS)
    a = np.asarray(normalized, dtype=np.float64)
    yy, xx = np.nonzero(a > 12)
    mass = a[yy, xx]
    if not len(mass):
        raise ValueError("empty projected ink")
    mass /= mass.sum()
    xx = (xx - np.dot(xx, mass)) / 144
    yy = (yy - np.dot(yy, mass)) / 144
    projections = []
    for angle in np.arange(12) * math.pi / 12:
        coord = (math.cos(angle) * xx + math.sin(angle) * yy) * 144 + 216
        lower = np.floor(coord).astype(int)
        high = mass * (coord - lower)
        bins = np.bincount(lower, weights=mass - high, minlength=433)
        bins += np.bincount(lower + 1, weights=high, minlength=433)
        projections.append(bins.cumsum())
    return np.array(projections), box, cropped.width / cropped.height


def measure_shape(reference, output):
    a, box_a, aspect_a = _projection(reference)
    b, box_b, aspect_b = _projection(output)
    errors = np.abs(a - b).sum(axis=1) / 144
    return {"reference_box": box_a, "output_box": box_b, "reference_aspect": aspect_a, "output_aspect": aspect_b,
            "direction_errors": errors.tolist(), "metrics": {"projected_ink_distance": float(errors.mean()),
                                                              "log_aspect_error": abs(math.log(aspect_a / aspect_b))}}


def _svg_oxygen(part):
    svg = ET.fromstring(part.files["svg"])
    labels = {}
    for path in svg.findall(".//{http://www.w3.org/2000/svg}path"):
        atom = re.fullmatch(r"atom-(\d+)", path.get("class", ""))
        if atom is None:
            continue
        i = int(atom[1])
        if i >= part.mol.GetNumAtoms():
            raise ValueError("unknown SVG atom index")
        element = part.mol.GetAtomWithIdx(i)
        if element.GetAtomicNum() != 8 or element.GetFormalCharge() or element.GetIsotope() or element.GetTotalNumHs():
            continue
        data = path.get("d", "")
        if re.search("[a-zA-Z]", re.sub(r"[MLQCZ]", "", data)):
            raise ValueError("unsupported SVG path command for oxygen")
        numbers = [float(x) for x in re.findall(r"-?(?:\d+(?:\.\d*)?|\.\d+)", data)]
        if len(numbers) < 6 or len(numbers) % 2:
            raise ValueError("unsupported SVG oxygen path")
        labels.setdefault(i, []).extend(numbers[1::2])
    if not labels:
        raise ValueError("no comparable single O glyph")
    lengths = [math.dist(part.layout.coordinates[b.GetBeginAtomIdx()], part.layout.coordinates[b.GetEndAtomIdx()])
               for b in part.mol.GetBonds()]
    nominal = median(lengths) * part.layout.canvas.dpi / 72
    if nominal <= 0:
        raise ValueError("invalid output bond scale")
    ratios = {str(i): (max(ys) - min(ys)) / nominal for i, ys in labels.items()}
    return {"oxygen_height_ratio": median(ratios.values()), "by_atom": ratios, "length_px": nominal}


def assess(spec, image, output, part):
    """Return two independent measurements and keep the raw comparison separate."""
    source = _gray(image)
    area = _box(spec, source)
    shape = measure_shape(source.crop(area), _gray(output))
    layout = {"status": "measured", "evidence": "source drawing area vs output ink, no source atom coordinates",
              "area_px": area, "alignment": "center of ink and uniform long-side normalization", **shape}
    try:
        expected, observed = measure_oxygen(source, spec), _svg_oxygen(part)
        error = abs(expected["oxygen_height_ratio"] - observed["oxygen_height_ratio"])
        style = {"status": "measured", "evidence": "independently marked literature O and nominal bond vs SVG paths",
                 "reference": expected, "output": observed, "metrics": {"oxygen_height_ratio_error": error}}
    except (ValueError, ET.ParseError) as exc:
        style = {"status": "unassessable", "reason": str(exc)}
    return layout, style
