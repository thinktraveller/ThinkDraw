"""Validate submitted files and compare their chemical identity with B's evidence."""

from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from rdkit import Chem

from skills.thinkdraw.thinkdraw.cdxml import inspect_cdxml
from skills.thinkdraw.thinkdraw.formats import _check_visual_files
from skills.thinkdraw.thinkdraw.identity import molecule_identity, resolve_identity
from skills.thinkdraw.thinkdraw.layout import ACS1996, Canvas, DrawingLayout, DrawingStyle


PARTS = ("baseline", "final")
FORMATS = ("svg", "png", "mol", "cdxml")
COORDINATE_TOLERANCE_PT = 1e-4  # Precision of the drawing engine's MOL readback.


def is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_digest(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-fA-F0-9]{64}", value))


def digest_matches(expected, actual: str) -> bool:
    return is_digest(expected) and expected.lower() == actual


def number(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def point(value) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(number(x) for x in value)


def read_mol(data: bytes) -> Chem.Mol:
    molecule = Chem.MolFromMolBlock(data.decode("utf-8"), removeHs=False)
    if molecule is None or not molecule.GetNumAtoms():
        raise ValueError("MOL readback yielded no atoms")
    return molecule


def read_reference_identity(evidence: dict, base: Path) -> Chem.Mol:
    if not isinstance(evidence, dict) or not is_text(evidence.get("evidence")):
        raise ValueError("missing independent identity evidence")
    inchi, mol_path = evidence.get("inchi"), evidence.get("mol")
    if is_text(inchi) == is_text(mol_path):
        raise ValueError("independent identity requires one complete InChI or fingerprinted MOL")
    if is_text(inchi):
        identity = resolve_identity({"mode": "autonomous", "inchi": inchi})
        if identity.status != "resolved":
            raise ValueError(f"independent InChI could not be verified: {identity.code}")
        return identity.mol
    data = (base / mol_path).read_bytes()
    if not digest_matches(evidence.get("sha256"), sha256(data).hexdigest()):
        raise ValueError("independent MOL fingerprint is missing or differs")
    mol = read_mol(data)
    if any(atom.GetAtomicNum() == 0 or atom.HasQuery() for atom in mol.GetAtoms()) or any(
        bond.HasQuery() for bond in mol.GetBonds()
    ):
        raise ValueError("independent MOL does not specify an exact graph")
    return mol


def read_canvas(data: dict) -> Canvas:
    if not isinstance(data, dict):
        raise ValueError("canvas is missing")
    width, height = data.get("width_px"), data.get("height_px")
    if type(width) is not int or type(height) is not int or width < 1 or height < 1:
        raise ValueError("canvas dimensions must be positive integers")
    dpi, origin, background = data.get("dpi"), data.get("origin_pt"), data.get("background")
    if not number(dpi) or dpi <= 0 or not point(origin):
        raise ValueError("canvas requires positive DPI and a two-dimensional origin")
    if not isinstance(background, str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", background):
        raise ValueError("canvas requires a six-digit hexadecimal background")
    return Canvas(width, height, dpi, tuple(origin), background.lower())


def _read_layout(receipt: dict, part: str) -> DrawingLayout:
    if not isinstance(receipt, dict) or receipt.get("unit") != "pt" or receipt.get("y_axis") != "up":
        raise ValueError("drawing receipt must declare point coordinates with the Y axis up")
    data = receipt.get(part)
    if not isinstance(data, dict):
        raise ValueError("drawing layout is missing")
    coordinates = data.get("coordinates")
    if not isinstance(coordinates, list) or not coordinates or not all(map(point, coordinates)):
        raise ValueError("drawing layout contains invalid atom coordinates")
    style = data.get("style")
    if not isinstance(style, dict) or style != vars(ACS1996):
        raise ValueError("drawing layout does not declare the ACS 1996 style")
    return DrawingLayout(tuple(map(tuple, coordinates)), read_canvas(data.get("canvas")), DrawingStyle(**style))


@dataclass
class DrawingPart:
    files: dict[str, bytes] = field(default_factory=dict, repr=False)
    hashes: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    identity: str = "unassessable"
    mol: Chem.Mol | None = None
    layout: DrawingLayout | None = None

    def report(self) -> dict:
        return {"files": self.hashes, "file_checks_passed": not self.errors,
                "errors": self.errors, "identity": self.identity}


def _check_part(directory: Path, part: str, receipt: dict, expected_identity) -> DrawingPart:
    result = DrawingPart()
    hashes = receipt.get("files")
    if not isinstance(hashes, dict):
        hashes = {}
    for ext in FORMATS:
        name = f"{part}/structure.{ext}"
        try:
            data = (directory / name).read_bytes()
        except OSError:
            result.errors.append(f"missing_or_unreadable_{ext}")
            continue
        result.files[ext] = data
        result.hashes[ext] = sha256(data).hexdigest()
        if not digest_matches(hashes.get(name), result.hashes[ext]):
            result.errors.append(f"fingerprint_mismatch_{ext}")

    try:
        result.layout = _read_layout(receipt.get("layout"), part)
    except ValueError as error:
        result.errors.append(f"layout: {error}")

    identities = []
    if "mol" in result.files:
        try:
            result.mol = read_mol(result.files["mol"])
            identities.append(molecule_identity(result.mol))
            if result.layout is not None:
                conformer = result.mol.GetConformer()
                if conformer.Is3D() or len(result.layout.coordinates) != result.mol.GetNumAtoms() or any(
                    math.dist(want, got[:2]) > COORDINATE_TOLERANCE_PT or abs(got[2]) > COORDINATE_TOLERANCE_PT
                    for want, got in zip(result.layout.coordinates, conformer.GetPositions(), strict=True)
                ):
                    raise ValueError("MOL positions differ from the two-dimensional drawing layout")
        except (ValueError, RuntimeError) as error:
            result.errors.append(f"mol: {error}")
    if "cdxml" in result.files:
        try:
            fragments = Chem.MolsFromCDXML(result.files["cdxml"].decode("utf-8"), removeHs=False)
            if not fragments:
                raise ValueError("CDXML readback yielded no editable fragments")
            combined = fragments[0]
            for fragment in fragments[1:]:
                combined = Chem.CombineMols(combined, fragment)
            identities.append(molecule_identity(combined))
            if result.mol is not None and result.layout is not None:
                inspect_cdxml(result.files["cdxml"], result.mol, result.layout)
        except (ValueError, RuntimeError, ET.ParseError) as error:
            result.errors.append(f"cdxml: {error}")

    if len(identities) == 2 and identities[0] != identities[1]:
        result.errors.append("mol_cdxml_identity_mismatch")
    if identities and any(receipt.get("identity") != identity.to_dict() for identity in identities):
        result.errors.append("receipt_identity_mismatch")
    if expected_identity is not None:
        if any(identity != expected_identity for identity in identities):
            result.identity = "mismatch"
        elif len(identities) == 2:
            result.identity = "verified"

    if "svg" in result.files and "png" in result.files and result.layout is not None:
        try:
            _check_visual_files(result.files["svg"], result.files["png"], result.layout)
        except (OSError, ValueError, ET.ParseError) as error:
            result.errors.append(f"visual_formats: {error}")
    return result


def inspect_run(spec: dict, base: Path, sample: dict, reference: Chem.Mol | None) -> tuple[dict, dict, dict]:
    """Read a single submitted drawing, preserving generation and validation failures."""
    if not is_text(spec.get("output")):
        return {"status": "not_generated", "reason": spec.get("failure", "no_output")}, {}, {}
    directory = base / spec["output"]
    try:
        raw = (directory / "result.json").read_bytes()
        receipt = json.loads(raw)
        if not isinstance(receipt, dict):
            raise ValueError("result must be a JSON object")
    except (OSError, ValueError) as error:
        status = "invalid_output" if directory.exists() else "not_generated"
        return {"status": status, "reason": f"receipt: {error}"}, {}, {}
    output = {"receipt_sha256": sha256(raw).hexdigest(), "reported_status": receipt.get("status")}
    if receipt.get("status") != "success":
        return {**output, "status": "not_generated", "reason": receipt.get("code") or "generation_failed"}, {}, receipt

    expected = {"sample_id": sample["sample_id"], "mode": sample["group"], "source": "inchi",
                "used_input": sample["inchi"]}
    errors = [f"receipt_{key}_mismatch" for key, value in expected.items() if receipt.get(key) != value]
    font = receipt.get("font")
    if not isinstance(font, dict) or not is_digest(font.get("sha256")) or font.get("properties") != vars(ACS1996):
        errors.append("missing_or_inconsistent_receipt_font_evidence")
    identity = molecule_identity(reference) if reference is not None else None
    parts = {name: _check_part(directory, name, receipt, identity) for name in PARTS}
    if any(part.identity == "mismatch" for part in parts.values()):
        errors.append("independent_identity_mismatch")
    if any(part.errors for part in parts.values()):
        errors.append("four_format_check_failed")
    verified = all(part.identity == "verified" for part in parts.values())
    status = "invalid_output" if errors else "verified" if verified else "identity_unassessable"
    return {**output, "status": status, "errors": errors, "chemical_correct": verified,
            "parts": {name: part.report() for name, part in parts.items()}}, parts, receipt
