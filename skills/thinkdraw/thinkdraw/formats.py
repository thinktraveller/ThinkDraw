"""Render selected files from a shared two-dimensional layout."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET
import zlib

from PIL import Image, ImageFont
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Geometry import Point2D

from .cdxml import inspect_cdxml, write_cdxml
from .identity import molecule_identity
from .layout import DrawingLayout, positioned_molecule
from .palette import DRAWING_PALETTE


FORMATS = ("svg", "png", "mol", "cdxml")


class FormatError(ValueError):
    """An output cannot be generated or verified with the requested settings."""


class FontError(FormatError):
    """The required Arial font could not be bound."""


class LabelCollision(FormatError):
    """The resolved graph is intact but text obscures part of a bond."""


@dataclass(frozen=True)
class DrawingFiles:
    files: dict[str, bytes]
    font_sha256: str


@dataclass(frozen=True)
class OutputOptions:
    color: bool = True
    formats: tuple[str, ...] = FORMATS

    @classmethod
    def from_request(cls, request: dict) -> OutputOptions:
        color = request.get("color", True)
        if not isinstance(color, bool):
            raise ValueError("color must be true or false")
        if "formats" not in request:
            return cls(color)
        values = request["formats"]
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
            raise ValueError("formats must be a format name or a nonempty list of names")
        selected = tuple(dict.fromkeys(v.strip().lower().removeprefix(".") for v in values))
        if not set(selected).issubset(FORMATS):
            raise ValueError("supported formats are svg, png, mol and cdxml")
        return cls(color, selected)


def _render(mol: Chem.Mol, layout: DrawingLayout, font_path: Path, drawer_type, *,
            bond_units=3.6, color: bool = False) -> bytes:
    canvas, style = layout.canvas, layout.style
    scale = canvas.dpi / 72
    # SetScale in the pinned RDKit version uses an internal text scale bounded
    # by its 6-40 px default limits even when fixedFontSize is set. Use a
    # drawing-only conformer in rescaled depictor units and explicitly compensate
    # that scale. The original coordinates remain in pt in MOL and CDXML.
    unit = bond_units / style.bond_length_pt
    picture = Chem.Mol(mol)
    conf = picture.GetConformer()
    for i, (x, y) in enumerate(layout.coordinates):
        conf.SetAtomPosition(i, (x * unit, y * unit, 0.0))
    drawer = drawer_type(canvas.width_px, canvas.height_px)
    opts = drawer.drawOptions()
    opts.fontFile = str(font_path)
    opts.fixedFontSize = max(1, round(style.label_size_pt * scale))
    internal_scale = min(opts.maxFontSize / 0.6, max(opts.minFontSize / 0.6, scale / unit))
    opts.baseFontSize = style.label_size_pt * scale / internal_scale
    opts.bondLineWidth = style.line_width_pt * scale
    opts.multipleBondOffset = style.bond_spacing_percent / 100
    opts.additionalAtomLabelPadding = style.label_margin_pt / style.label_size_pt
    opts.prepareMolsBeforeDrawing = False
    opts.centreMoleculesBeforeDrawing = False
    opts.padding = 0
    opts.useBWAtomPalette()
    if color:
        opts.updateAtomPalette(DRAWING_PALETTE)
        opts.singleColourBonds = True
        opts.singleColourWedgeBonds = True
    opts.setBackgroundColour(tuple(int(canvas.background[i:i+2], 16) / 255 for i in (1, 3, 5)))
    left, top = canvas.origin_pt
    bottom = top - canvas.height_px / scale
    right = left + canvas.width_px / scale
    drawer.SetScale(canvas.width_px, canvas.height_px, Point2D(left * unit, bottom * unit),
                    Point2D(right * unit, top * unit))
    drawer.DrawMolecule(picture)
    if abs(drawer.FontSize() - style.label_size_pt * scale) > 1e-3:
        raise FormatError("renderer did not preserve the 10 pt ACS label scale")
    for index, point in enumerate(layout.coordinates):
        result = drawer.GetDrawCoords(index)
        if math.dist((result.x, result.y), canvas.to_pixels(point)) > 1e-4:
            raise FormatError(f"{drawer_type.__name__} changed the shared coordinates at atom {index}")
    drawer.FinishDrawing()
    data = drawer.GetDrawingText()
    return data.encode("utf-8") if isinstance(data, str) else data


def _label_conflicts(svg: bytes, layout: DrawingLayout) -> set[int]:
    """Catch a bond endpoint clipped inside its own atom glyph, e.g. P=O."""
    labels, ends, strokes = {}, [], {}
    for path in ET.fromstring(svg).findall(".//{http://www.w3.org/2000/svg}path"):
        name = path.get("class", "")
        atom = re.fullmatch(r"atom-(\d+)", name)
        if atom is None and not name.startswith("bond-"):
            continue
        values = [float(x) for x in re.findall(r"-?(?:\d+(?:\.\d*)?|\.\d+)", path.get("d", ""))]
        if len(values) < 4 or len(values) % 2:
            continue
        if atom:
            xs, ys = values[::2], values[1::2]
            labels.setdefault(int(atom[1]), []).append((min(xs), min(ys), max(xs), max(ys)))
        elif len(values) == 4:
            ids = tuple(map(int, re.findall(r"atom-(\d+)", name)))
            ends.append((ids, values))
            strokes.setdefault(ids, []).append(math.dist(values[:2], values[2:]))
    inset = 0.05 * layout.canvas.dpi / 72
    conflicts = {index for ids, values in ends for index in ids for left, top, right, bottom in labels.get(index, [])
                 for x, y in zip(values[::2], values[1::2])
                 if left + inset < x < right - inset and top + inset < y < bottom - inset}
    # A clipped double bond can still contain two paths while one is barely
    # a dot. Count only a few parallel strokes between labels, not hashed wedges.
    minimum = 2 * layout.style.line_width_pt * layout.canvas.dpi / 72
    for ids, lengths in strokes.items():
        if len(ids) == 2 and all(i in labels for i in ids) and len(lengths) <= 3 and min(lengths) < minimum:
            conflicts.update(ids)
    return conflicts


def _png_resolution(png: bytes, dpi: float) -> bytes:
    """Set physical pixel size without resampling or recompressing the artwork."""
    per_meter = round(dpi / 0.0254)
    if not 1 <= per_meter <= 0xFFFFFFFF:
        raise FormatError("resolution outside PNG limits")
    header = b"pHYs" + struct.pack(">IIB", per_meter, per_meter, 1)
    chunk = struct.pack(">I", 9) + header + struct.pack(">I", zlib.crc32(header))
    cursor, result = 8, [png[:8]]
    while cursor < len(png):
        end = cursor + 12 + struct.unpack_from(">I", png, cursor)[0]
        kind = png[cursor + 4:cursor + 8]
        if kind != b"pHYs":
            result.append(png[cursor:end])
        if kind == b"IHDR":
            result.append(chunk)
        cursor = end
    return b"".join(result)


def render_formats(mol: Chem.Mol, layout: DrawingLayout, font_path: Path, *,
                   options: OutputOptions = OutputOptions()) -> DrawingFiles:
    """Verify the requested files before publishing any of them."""
    selected = options.formats
    if not selected or not set(selected).issubset(FORMATS) or not isinstance(options.color, bool):
        raise FormatError("invalid output options")
    if layout.canvas.width_px * layout.canvas.height_px > 32_000_000:
        raise FormatError("drawing exceeds 32,000,000 pixels")
    font_path = font_path.resolve()
    try:
        font_hash = sha256(font_path.read_bytes()).hexdigest()
        # Match the offline bundle even if the host PATH exposes optional RAQM
        # shaping libraries. These atom labels use simple Latin formula text.
        font = ImageFont.truetype(str(font_path), 100, layout_engine=ImageFont.Layout.BASIC)
    except (OSError, ValueError) as error:
        raise FontError(f"could not load Arial: {error}") from error
    if font.getname() != ("Arial", "Regular"):
        raise FontError(f"required Arial Regular, got {' '.join(font.getname())}")

    with_coordinates = positioned_molecule(mol, layout)
    files = {}
    try:
        prepared = rdMolDraw2D.PrepareMolForDrawing(with_coordinates, addChiralHs=False)
        # Keep the same collision-free pose for every selection. The SVG probe
        # stays in memory when the request does not include an SVG file.
        for units in (3.6, 2.7, 2.0, 4.5):
            svg = _render(prepared, layout, font_path, rdMolDraw2D.MolDraw2DSVG,
                          bond_units=units, color=options.color)
            overlaps = _label_conflicts(svg, layout)
            if not overlaps:
                break
        else:
            raise LabelCollision(f"unresolved bond and label collision at atom(s) {sorted(overlaps)}")
        if "svg" in selected:
            files["svg"] = svg
        if "png" in selected:
            png = _render(prepared, layout, font_path, rdMolDraw2D.MolDraw2DCairo,
                          bond_units=units, color=options.color)
            files["png"] = _png_resolution(png, layout.canvas.dpi)
        _check_visual_files(svg, files.get("png"), layout)
        if "mol" in selected:
            files["mol"] = Chem.MolToMolBlock(with_coordinates, forceV3000=True).encode("utf-8")
            _check_mol(files["mol"], mol, layout)
        if "cdxml" in selected:
            files["cdxml"] = write_cdxml(prepared, layout, font, color=options.color)
            inspect_cdxml(files["cdxml"], mol, layout, color=options.color)
            _check_cdxml_identity(files["cdxml"], mol)
    except FormatError:
        raise
    except (RuntimeError, ValueError, OSError, ET.ParseError) as error:
        raise FormatError(str(error)) from error
    return DrawingFiles({ext: files[ext] for ext in selected}, font_hash)


def _check_visual_files(svg: bytes, png: bytes | None, layout: DrawingLayout) -> None:
    width, height = layout.canvas.width_px, layout.canvas.height_px
    rendered = ET.fromstring(svg)
    if rendered.tag != "{http://www.w3.org/2000/svg}svg" or (
        rendered.get("width"), rendered.get("height")
    ) != (f"{width}px", f"{height}px"):
        raise FormatError("SVG did not preserve the declared canvas")
    if not rendered.findall(".//{http://www.w3.org/2000/svg}path"):
        raise FormatError("SVG contains no structure strokes or glyphs")
    if png is None:
        return
    with Image.open(BytesIO(png)) as image:
        image.load()
        if image.format != "PNG" or image.size != (width, height):
            raise FormatError("PNG did not preserve the declared canvas")
        if all(low == high for low, high in image.convert("RGB").getextrema()):
            raise FormatError("PNG contains no visible structure")


def _check_mol(mdl: bytes, mol: Chem.Mol, layout: DrawingLayout) -> None:
    read_mdl = Chem.MolFromMolBlock(mdl.decode("utf-8"), removeHs=False)
    if read_mdl is None or molecule_identity(read_mdl) != molecule_identity(mol):
        raise FormatError("MOL readback has a different chemical identity")
    xy = read_mdl.GetConformer().GetPositions()[:, :2]
    if any(math.dist(want, got) > 1e-4 for want, got in zip(layout.coordinates, xy, strict=True)):
        raise FormatError("MOL readback has different two-dimensional coordinates")


def _check_cdxml_identity(cdxml: bytes, mol: Chem.Mol) -> None:
    fragments = Chem.MolsFromCDXML(cdxml.decode("utf-8"), removeHs=False)
    if not fragments:
        raise FormatError("CDXML readback yielded no editable fragments")
    combined = fragments[0]
    for fragment in fragments[1:]:
        combined = Chem.CombineMols(combined, fragment)
    if molecule_identity(combined) != molecule_identity(mol):
        raise FormatError("CDXML readback has a different chemical identity")
