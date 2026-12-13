"""Render and cross-check four files from a shared two-dimensional layout."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from PIL import Image, ImageFont
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Geometry import Point2D

from .cdxml import inspect_cdxml, write_cdxml
from .identity import molecule_identity
from .layout import DrawingLayout, positioned_molecule


class FormatError(ValueError):
    """An output cannot be generated or verified with the requested settings."""


class FontError(FormatError):
    """The required Arial font could not be bound."""


@dataclass(frozen=True)
class DrawingFiles:
    files: dict[str, bytes]
    font_sha256: str


def _render(mol: Chem.Mol, layout: DrawingLayout, font_path: Path, drawer_type) -> bytes:
    canvas, style = layout.canvas, layout.style
    scale = canvas.dpi / 72
    drawer = drawer_type(canvas.width_px, canvas.height_px)
    opts = drawer.drawOptions()
    opts.fontFile = str(font_path)
    opts.fixedFontSize = max(1, round(style.label_size_pt * scale))
    opts.bondLineWidth = style.line_width_pt * scale
    opts.multipleBondOffset = style.bond_spacing_percent / 100
    opts.additionalAtomLabelPadding = style.label_margin_pt / style.label_size_pt
    opts.prepareMolsBeforeDrawing = False
    opts.centreMoleculesBeforeDrawing = False
    opts.padding = 0
    opts.useBWAtomPalette()
    opts.setBackgroundColour(tuple(int(canvas.background[i:i+2], 16) / 255 for i in (1, 3, 5)))
    left, top = canvas.origin_pt
    bottom = top - canvas.height_px / scale
    right = left + canvas.width_px / scale
    drawer.SetScale(canvas.width_px, canvas.height_px, Point2D(left, bottom), Point2D(right, top))
    drawer.DrawMolecule(mol)
    for index, point in enumerate(layout.coordinates):
        result = drawer.GetDrawCoords(index)
        if math.dist((result.x, result.y), canvas.to_pixels(point)) > 1e-4:
            raise FormatError(f"{drawer_type.__name__} changed the shared coordinates at atom {index}")
    drawer.FinishDrawing()
    data = drawer.GetDrawingText()
    return data.encode("utf-8") if isinstance(data, str) else data


def render_formats(mol: Chem.Mol, layout: DrawingLayout, font_path: Path) -> DrawingFiles:
    """Keep every format in memory until all graph, geometry and format checks pass."""
    if layout.canvas.width_px * layout.canvas.height_px > 32_000_000:
        raise FormatError("drawing exceeds 32,000,000 pixels")
    font_path = font_path.resolve()
    try:
        font_hash = sha256(font_path.read_bytes()).hexdigest()
        font = ImageFont.truetype(str(font_path), 100)
    except (OSError, ValueError) as error:
        raise FontError(f"could not load Arial: {error}") from error
    if font.getname() != ("Arial", "Regular"):
        raise FontError(f"required Arial Regular, got {' '.join(font.getname())}")

    with_coordinates = positioned_molecule(mol, layout)
    try:
        prepared = rdMolDraw2D.PrepareMolForDrawing(with_coordinates, addChiralHs=False)
        svg = _render(prepared, layout, font_path, rdMolDraw2D.MolDraw2DSVG)
        png = _render(prepared, layout, font_path, rdMolDraw2D.MolDraw2DCairo)
        mdl = Chem.MolToMolBlock(with_coordinates, forceV3000=True).encode("utf-8")
        cdxml = write_cdxml(prepared, layout, font)
        inspect_cdxml(cdxml, mol, layout)
        _check_visual_files(svg, png, layout)
        _check_round_trips(mdl, cdxml, mol, layout)
    except (RuntimeError, ValueError, OSError, ET.ParseError) as error:
        raise FormatError(str(error)) from error
    return DrawingFiles({"svg": svg, "png": png, "mol": mdl, "cdxml": cdxml}, font_hash)


def _check_visual_files(svg: bytes, png: bytes, layout: DrawingLayout) -> None:
    width, height = layout.canvas.width_px, layout.canvas.height_px
    rendered = ET.fromstring(svg)
    if rendered.tag != "{http://www.w3.org/2000/svg}svg" or (
        rendered.get("width"), rendered.get("height")
    ) != (f"{width}px", f"{height}px"):
        raise FormatError("SVG did not preserve the declared canvas")
    if not rendered.findall(".//{http://www.w3.org/2000/svg}path"):
        raise FormatError("SVG contains no structure strokes or glyphs")
    with Image.open(BytesIO(png)) as image:
        image.load()
        if image.format != "PNG" or image.size != (width, height):
            raise FormatError("PNG did not preserve the declared canvas")
        if all(low == high for low, high in image.convert("RGB").getextrema()):
            raise FormatError("PNG contains no visible structure")


def _check_round_trips(mdl: bytes, cdxml: bytes, mol: Chem.Mol, layout: DrawingLayout) -> None:
    reference = molecule_identity(mol)
    read_mdl = Chem.MolFromMolBlock(mdl.decode("utf-8"), removeHs=False)
    if read_mdl is None or molecule_identity(read_mdl) != reference:
        raise FormatError("MOL readback has a different chemical identity")
    xy = read_mdl.GetConformer().GetPositions()[:, :2]
    if any(math.dist(want, got) > 1e-4 for want, got in zip(layout.coordinates, xy, strict=True)):
        raise FormatError("MOL readback has different two-dimensional coordinates")
    fragments = Chem.MolsFromCDXML(cdxml.decode("utf-8"), removeHs=False)
    if not fragments:
        raise FormatError("CDXML readback yielded no editable fragments")
    combined = fragments[0]
    for fragment in fragments[1:]:
        combined = Chem.CombineMols(combined, fragment)
    if molecule_identity(combined) != reference:
        raise FormatError("CDXML readback has a different chemical identity")
