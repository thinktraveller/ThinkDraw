"""Write and inspect editable ACS 1996 CDXML with an offline XML parser."""

from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET

from PIL.ImageFont import FreeTypeFont
from rdkit import Chem

from .layout import ACS1996, DrawingLayout
from .palette import ELEMENT_RGB, cdxml_channels


_STYLE = {
    "BondLength": ACS1996.bond_length_pt, "ChainAngle": ACS1996.chain_angle_deg,
    "BondSpacing": ACS1996.bond_spacing_percent, "LineWidth": ACS1996.line_width_pt,
    "BoldWidth": ACS1996.bold_width_pt, "MarginWidth": ACS1996.label_margin_pt,
    "HashSpacing": ACS1996.hash_spacing_pt, "LabelSize": ACS1996.label_size_pt,
    "LabelFace": 96, "CaptionSize": 10, "CaptionFace": 0,
}
_ORDER = {Chem.BondType.SINGLE: "1", Chem.BondType.DOUBLE: "2", Chem.BondType.TRIPLE: "3",
          Chem.BondType.QUADRUPLE: "4", Chem.BondType.DATIVE: "dative"}
_WEDGE = {Chem.BondDir.BEGINWEDGE: "WedgeBegin", Chem.BondDir.BEGINDASH: "WedgedHashBegin"}


def _numbers(*values: float) -> str:
    return " ".join(f"{value:.8f}".rstrip("0").rstrip(".") for value in values)


def _color_code(value: str) -> tuple[float, ...]:
    return tuple(int(value[index:index + 2], 16) / 255 for index in (1, 3, 5))


def _stereo_displays(prepared: Chem.Mol) -> dict[int, tuple[int, str]]:
    """Choose a narrow end and style without changing the graph or its atom order."""
    displays = {b.GetIdx(): (b.GetBeginAtomIdx(), _WEDGE[b.GetBondDir()])
                for b in prepared.GetBonds() if b.GetBondDir() in _WEDGE}
    centers = {a.GetIdx() for a in prepared.GetAtoms()
               if a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED}
    scratch = None
    for index, (start, _) in tuple(displays.items()):
        if prepared.GetBondWithIdx(index).GetEndAtomIdx() not in centers:
            continue
        # A wedge spanning two stereocenters is ambiguous in ChemDraw. Prefer
        # an exposed substituent and recompute parity for that specific bond.
        candidates = [b for b in prepared.GetAtomWithIdx(start).GetBonds()
                      if b.GetBondType() == Chem.BondType.SINGLE and b.GetBondDir() == Chem.BondDir.NONE
                      and b.GetIdx() not in displays and b.GetOtherAtomIdx(start) not in centers]
        if not candidates:
            raise ValueError(f"CDXML atom {start} has no unambiguous single bond for a stereo wedge")
        target = min(candidates, key=lambda b: (b.IsInRing(), prepared.GetAtomWithIdx(
            b.GetOtherAtomIdx(start)).GetDegree(), b.GetIdx())).GetIdx()
        if scratch is None:
            scratch = Chem.Mol(prepared)
        bond = scratch.GetBondWithIdx(target)
        Chem.WedgeBond(bond, start, scratch.GetConformer())
        if bond.GetBondDir() not in _WEDGE:
            raise ValueError(f"could not assign CDXML stereo wedge at atom {start}")
        del displays[index]
        displays[target] = start, _WEDGE[bond.GetBondDir()]
    return displays


def _use_node_properties(atom: Chem.Atom) -> bool:
    # ChemDraw reparses explicit text in preference to the node attributes.
    # In formula style the 3 in Fe3+ is a subscript, not the charge magnitude.
    # Leave these labels to the native formatter, which knows the superscripts.
    return abs(atom.GetFormalCharge()) > 1 or bool(atom.GetIsotope())


def _atom_label(atom: Chem.Atom) -> tuple[str, str, str]:
    isotope, charge, hydrogen = atom.GetIsotope(), atom.GetFormalCharge(), atom.GetTotalNumHs()
    if atom.GetAtomicNum() == 6 and atom.GetDegree() and not isotope and not charge and not atom.GetNumRadicalElectrons():
        return "", "", ""
    element = (str(isotope) if isotope else "") + atom.GetSymbol()
    hydrogens = "H" + (str(hydrogen) if hydrogen > 1 else "") if hydrogen else ""
    magnitude = str(abs(charge)) if abs(charge) > 1 else ""
    # Formula labels require ASCII hyphen-minus. An en dash gives an unparsed atom.
    sign = ("+" if charge > 0 else "-") if charge else ""
    return element, hydrogens, magnitude + sign


def _text(parent: ET.Element | None, font: FreeTypeFont, position: tuple[float, float], text: str,
          center_offset: float, face: int) -> tuple[float, float, float, float]:
    scale = 10 / font.size
    x, y = position
    left = x - center_offset * scale
    # The node's atom center falls near the optical center of the capital.
    baseline = y + (font.getbbox("H", anchor="ls")[3] - font.getbbox("H", anchor="ls")[1]) * scale / 2
    bbox = tuple(edge * scale + (left if i % 2 == 0 else baseline)
                 for i, edge in enumerate(font.getbbox(text, anchor="ls")))
    if parent is None:
        return bbox  # Reserve label space even when the reader typesets it.
    node = ET.SubElement(parent, "t", {"p": _numbers(left, baseline), "BoundingBox": _numbers(*bbox),
                                        "Justification": "Left"})
    ET.SubElement(node, "s", {"font": "3", "size": "10", "face": str(face)}).text = text
    return bbox


def write_cdxml(prepared: Chem.Mol, layout: DrawingLayout, font: FreeTypeFont, *,
                caption: str = "", color: bool = True) -> bytes:
    """Serialize the same atom centers and wedge directions used for depiction."""
    canvas = layout.canvas
    width = canvas.width_px * 72 / canvas.dpi
    height = canvas.height_px * 72 / canvas.dpi
    bound = _numbers(0, 0, width, height)
    coordinates = tuple((x - canvas.origin_pt[0], canvas.origin_pt[1] - y)
                        for x, y in layout.coordinates)
    root = ET.Element("CDXML", {**{name: f"{value:g}" for name, value in _STYLE.items()},
                                "CreationProgram": "ThinkDraw", "BoundingBox": bound,
                                "LabelFont": "3", "CaptionFont": "3", "color": "0", "bgcolor": "1",
                                "FractionalWidths": "yes", "InterpretChemically": "yes",
                                "ShowTerminalCarbonLabels": "no", "ShowNonTerminalCarbonLabels": "no"})
    colors = ET.SubElement(root, "colortable")
    for value in (canvas.background, "#000000"):
        ET.SubElement(colors, "color", dict(zip(("r", "g", "b"), map(str, _color_code(value)))))
    color_ids = {}
    fonts = ET.SubElement(root, "fonttable")
    ET.SubElement(fonts, "font", {"id": "3", "charset": "iso-8859-1", "name": "Arial"})
    page = ET.SubElement(root, "page", {"id": "1", "BoundingBox": bound, "WidthPages": "1", "HeightPages": "1"})
    displays = _stereo_displays(prepared)
    ids = itertools.count(2 + prepared.GetNumAtoms())
    bottom = 0.0
    for atom_ids in Chem.GetMolFrags(prepared):
        fragment = ET.SubElement(page, "fragment", {"id": str(next(ids))})
        bounds = []
        for index in atom_ids:
            atom = prepared.GetAtomWithIdx(index)
            x, y = coordinates[index]
            data = {"id": str(2 + index), "p": _numbers(x, y), "Element": str(atom.GetAtomicNum())}
            if atom.GetFormalCharge():
                data["Charge"] = str(atom.GetFormalCharge())
            if atom.GetIsotope():
                data["Isotope"] = str(atom.GetIsotope())
            automatic = _use_node_properties(atom)
            if (atom.GetFormalCharge() or atom.GetIsotope() or atom.GetNumExplicitHs()
                    or atom.GetSymbol() != "C" or atom.GetDegree() == 0):
                data["NumHydrogens"] = str(atom.GetTotalNumHs())
            node = ET.SubElement(fragment, "n", data)
            bounds.append((x, y, x, y))
            element, hydrogens, charge = _atom_label(atom)
            if not element:
                continue
            to_left = bool(hydrogens and atom.GetDegree() == 1 and coordinates[atom.GetNeighbors()[0].GetIdx()][0] > x)
            prefix = hydrogens if to_left else ""
            label = prefix + element + ("" if to_left else hydrogens) + charge
            offset = font.getlength(prefix) + font.getlength(element) / 2
            bounds.append(_text(None if automatic else node, font, (x, y), label, offset, 96))
            rgb = ELEMENT_RGB.get(atom.GetAtomicNum())
            if color and rgb and rgb != (0, 0, 0):
                if rgb not in color_ids:
                    # CDXML reserves indices 0 and 1 for foreground and background.
                    color_ids[rgb] = str(len(colors) + 2)
                    ET.SubElement(colors, "color", cdxml_channels(rgb))
                # A property-only ion has no text child. Its node still needs color.
                for item in node.iter():
                    item.set("color", color_ids[rgb])

        for index in atom_ids:
            for bond in prepared.GetAtomWithIdx(index).GetBonds():
                if bond.GetBeginAtomIdx() != index:
                    continue
                order = _ORDER.get(bond.GetBondType())
                if order is None:
                    raise ValueError(f"CDXML cannot serialize bond type {bond.GetBondType()}")
                start, display = displays.get(bond.GetIdx(), (index, None))
                data = {"id": str(next(ids)), "B": str(2 + start),
                        "E": str(2 + bond.GetOtherAtomIdx(start)), "Order": order}
                if display:
                    data["Display"] = display
                ET.SubElement(fragment, "b", data)
        fragment.set("BoundingBox", _numbers(min(box[0] for box in bounds), min(box[1] for box in bounds),
                                              max(box[2] for box in bounds), max(box[3] for box in bounds)))
        bottom = max(bottom, max(box[3] for box in bounds))
    if caption:
        if any(ord(char) < 32 for char in caption):
            raise ValueError("CDXML caption must be a single line")
        box = _text(page, font, (ACS1996.label_margin_pt, height - 8), caption, 0, 0)
        if box[0] < 0 or box[2] > width or box[1] < bottom + ACS1996.label_margin_pt or box[3] > height:
            raise ValueError("CDXML caption would overlap the structure or canvas boundary")
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _inspect_atom_label(node: ET.Element, atom: Chem.Atom) -> None:
    """Check both channels. RDKit can recover Charge even when the label is invalid."""
    index = atom.GetIdx()
    charge = atom.GetFormalCharge()
    if node.get("Charge", "0") != str(charge) or node.get("Isotope", "0") != str(atom.GetIsotope()):
        raise ValueError(f"CDXML atom {index} has a different charge or isotope")
    if (charge or atom.GetIsotope()) and node.get("NumHydrogens") != str(atom.GetTotalNumHs()):
        raise ValueError(f"CDXML atom {index} has a different hydrogen count")
    if _use_node_properties(atom):
        if node.find("t") is not None:
            raise ValueError(f"CDXML atom {index} requires an unambiguous property-based label")
        return
    texts = node.findall("t")
    if not texts and not charge:
        return
    if len(texts) != 1 or len(texts[0]) != 1 or texts[0][0].tag != "s":
        raise ValueError(f"CDXML atom {index} has missing or ambiguous label text")
    label = texts[0][0].text or ""
    element, hydrogens, _ = _atom_label(atom)
    suffix = {0: "", 1: "+", -1: "-"}[charge]
    if label not in (element + hydrogens + suffix, hydrogens + element + suffix):
        raise ValueError(f"CDXML atom {index} label disagrees with its chemical properties")


def inspect_cdxml(data: bytes, mol: Chem.Mol, layout: DrawingLayout, *, color: bool | None = None) -> None:
    """Check ACS attributes, object IDs, label formatting and physical atom centers."""
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("CDXML validation accepts XML without DTDs or entity declarations")
    root = ET.fromstring(data.decode("utf-8"))
    if root.tag != "CDXML" or any(item.tag in {"picture", "embeddedobject"} for item in root.iter()):
        raise ValueError("CDXML must contain editable chemical objects")
    if root.get("InterpretChemically") != "yes" or any(
        item.get("IgnoreWarnings", "no") != "no" or item.get("InterpretChemically", "yes") != "yes"
        for item in root.iter()
    ):
        raise ValueError("CDXML chemical interpretation and warnings must remain enabled")
    ids = [item.get("id") for item in root.iter() if "id" in item.attrib and item.tag != "font"]
    if len(ids) != len(set(ids)):
        raise ValueError("CDXML contains duplicate object IDs")
    fonts = {f.get("id"): f.get("name") for f in root.findall("./fonttable/font")}
    style_keys = {*_STYLE, "LabelFont", "CaptionFont"}
    for key, expected in _STYLE.items():
        if not math.isclose(float(root.get(key, "nan")), expected, abs_tol=1e-10):
            raise ValueError(f"CDXML {key} differs from ACS 1996")
    for name in ("LabelFont", "CaptionFont"):
        if fonts.get(root.get(name)) != "Arial":
            raise ValueError(f"CDXML {name} is not Arial")
    for item in list(root.iter())[1:]:
        if style_keys.intersection(item.attrib):
            raise ValueError("CDXML contains a local ACS style override")
    for fragment in root.findall("./page/fragment"):
        node_ids = {item.get("id") for item in fragment.findall("./n")}
        for bond in fragment.findall("./b"):
            if bond.get("B") not in node_ids or bond.get("E") not in node_ids or bond.get("B") == bond.get("E"):
                raise ValueError("CDXML contains an invalid bond reference")
    for group, face in (("./page/fragment/n/t/s", "96"), ("./page/t/s", "0")):
        for label in root.findall(group):
            if fonts.get(label.get("font")) != "Arial" or label.get("size") != "10" or label.get("face") != face:
                raise ValueError("CDXML contains a non-ACS atom label or caption")
    nodes = {node.get("id"): node for node in root.findall("./page/fragment/n")}
    bonds = root.findall("./page/fragment/b")
    if len(nodes) != mol.GetNumAtoms() or len(bonds) != mol.GetNumBonds():
        raise ValueError("CDXML atom or bond count differs from the input structure")
    if color is not None:
        table = {str(i): row.attrib for i, row in enumerate(root.findall("./colortable/color"), 2)}
        if any(bond.get("color", "0") != "0" for bond in bonds):
            raise ValueError("CDXML bonds must keep the foreground color")
    origin_x, origin_y = layout.canvas.origin_pt
    for index, (x, y) in enumerate(layout.coordinates):
        atom = mol.GetAtomWithIdx(index)
        node = nodes.get(str(2 + index))
        if node is None or node.get("Element") != str(atom.GetAtomicNum()):
            raise ValueError(f"CDXML atom {index} does not match the shared mapping")
        _inspect_atom_label(node, atom)
        if color is not None:
            rgb = ELEMENT_RGB.get(atom.GetAtomicNum()) if color else None
            ref = node.get("color", "0")
            if rgb and rgb != (0, 0, 0):
                if table.get(ref) != cdxml_channels(rgb):
                    raise ValueError(f"CDXML atom {index} has the wrong element color")
            elif ref != "0":
                raise ValueError(f"CDXML atom {index} must keep the foreground color")
            if any(item.get("color", "0") != ref for item in node.iter()):
                raise ValueError(f"CDXML atom {index} has inconsistent label colors")
        position = tuple(map(float, node.get("p", "").split()))
        if len(position) != 2 or not math.dist(position, (x - origin_x, origin_y - y)) < 1e-6:
            raise ValueError(f"CDXML atom {index} has different physical coordinates")
