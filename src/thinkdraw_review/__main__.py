"""Review explicit local ThinkDraw runs against one independent reference per sample."""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

import numpy as np
import PIL
import rdkit

from skills.thinkdraw.thinkdraw.layout import ACS1996

from .appearance import atom_mapping, measure_layout, measure_style, read_geometry
from .drawing import (COORDINATE_TOLERANCE_PT, PARTS, digest_matches, inspect_run, is_digest,
                      is_text, number, read_canvas, read_reference_identity)
from .pixels import compare_png, decode_png
from .literature import assess
from .scoring import compare_versions, summarize, validate_comparison


def _read_json(path: Path) -> tuple[dict, str]:
    def read_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate JSON field")
        return fields

    def reject_constant(value):
        raise ValueError(f"unsupported JSON number: {value}")

    raw = path.read_bytes()
    data = json.loads(raw, object_pairs_hook=read_fields, parse_constant=reject_constant)
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        raise ValueError("both manifest and protocol require schema 1")
    return data, sha256(raw).hexdigest()


def _load_manifest(path: Path) -> tuple[dict, dict, dict]:
    manifest, digest = _read_json(path)
    if manifest.get("phase") not in ("development", "holdout"):
        raise ValueError("phase must be development or holdout")
    protocol_spec = manifest.get("protocol")
    if not isinstance(protocol_spec, dict) or not is_text(protocol_spec.get("file")):
        raise ValueError("manifest requires the local protocol file and its SHA-256")
    protocol, protocol_digest = _read_json(path.parent / protocol_spec["file"])
    if not digest_matches(protocol_spec.get("sha256"), protocol_digest):
        raise ValueError("protocol SHA-256 does not match the manifest")
    if protocol.get("pillow_version") != PIL.__version__:
        raise ValueError(f"decoder version does not match the protocol: Pillow {PIL.__version__}")
    if protocol.get("alignment") not in ("none", "translate", "rigid") or type(protocol.get("rotation_180_diagnostic")) is not bool:
        raise ValueError("protocol must declare coordinate alignment and whether to report 180-degree diagnostics")
    distance = protocol.get("close_atom_distance_pt")
    if not number(distance) or distance <= 0:
        raise ValueError("protocol must declare a positive close atom distance in pt")
    validate_comparison(protocol.get("comparison"))
    if "literature_measurements" in protocol and (
            protocol["literature_measurements"] != "projected-ink-and-oxygen-v1" or manifest["phase"] != "development"):
        raise ValueError("image-only proxy measurements require a development protocol")

    versions = manifest.get("versions")
    if (not isinstance(versions, dict) or "candidate" not in versions or set(versions) - {"candidate", "baseline"}
            or not all(map(is_text, versions.values()))):
        raise ValueError("declare a candidate version and optionally a baseline version")
    samples = manifest.get("samples")
    if not isinstance(samples, list) or not all(isinstance(row, dict) for row in samples):
        raise ValueError("manifest requires a list of samples")
    seen = set()
    for row in samples:
        for field in ("sample_id", "category", "difficulty"):
            if not is_text(row.get(field)) or not row[field].isprintable():
                raise ValueError(f"every sample requires a printable {field}")
        if row["sample_id"] in seen:
            raise ValueError(f"duplicate sample: {row['sample_id']}")
        seen.add(row["sample_id"])
        if row.get("group") not in ("autonomous", "fixed_layout") or type(row.get("eligible")) is not bool:
            raise ValueError("every sample requires an autonomous or fixed_layout group and a frozen eligibility flag")
        if row["eligible"] and not (is_text(row.get("inchi")) and row["inchi"].startswith("InChI=")):
            raise ValueError("eligible samples must record their blind InChI input")
        if not row["eligible"] and not is_text(row.get("exclusion_reason")):
            raise ValueError("ineligible samples must record the predeclared exclusion reason")
        runs = row.get("runs", {})
        if (not isinstance(runs, dict) or set(runs) - set(versions) or not all(isinstance(spec, dict) for spec in runs.values())):
            raise ValueError("sample runs must name only the declared versions")
        if not isinstance(row.get("reference", {}), dict):
            raise ValueError("reference must be an object")
    return manifest, protocol, {"manifest_sha256": digest, "protocol_sha256": protocol_digest}


def _reference_png(spec: dict, base: Path):
    if not is_text(spec.get("image")) or not is_digest(spec.get("image_sha256")):
        raise ValueError("missing reference PNG path or SHA-256")
    data = (base / spec["image"]).read_bytes()
    if not digest_matches(spec["image_sha256"], sha256(data).hexdigest()):
        raise ValueError("reference PNG fingerprint differs")
    return decode_png(data)


def _fixed_reference(spec: dict, image, geometry, phase: str) -> tuple:
    if not isinstance(spec, dict):
        spec = {}
    reasons = []
    accepted = {"chemdraw_acs1996_original", "self_generated"} if phase == "development" else {"chemdraw_acs1996_original"}
    if spec.get("kind") not in accepted:
        reasons.append("missing_acceptable_original_export")
    if spec.get("verified") is not True or not is_text(spec.get("provenance")):
        reasons.append("missing_verified_provenance")
    if geometry is None:
        reasons.append("missing_verified_original_coordinates")
    try:
        canvas = read_canvas(spec.get("canvas"))
    except ValueError:
        reasons.append("missing_export_canvas_origin_background_or_resolution")
        canvas = None
    if canvas is not None and geometry is not None and canvas.origin_pt != geometry.origin:
        reasons.append("reference_geometry_origin_conflicts_with_export")
    if spec.get("style") != vars(ACS1996):
        reasons.append("missing_or_mismatched_acs_1996_style")
    font = spec.get("font")
    if not isinstance(font, dict) or font.get("family") != "Arial" or not is_text(font.get("version")) or not is_digest(font.get("sha256")):
        reasons.append("missing_verified_font_family_version_or_sha256")

    observed = image.contract if image is not None else {}
    if image is None:
        reasons.append("reference_png_unavailable")
    pixels = spec.get("pixels")
    fields = ("mode", "channels", "bit_depth", "icc_sha256", "gamma", "srgb", "chromaticity")
    if not isinstance(pixels, dict) or any(field not in pixels for field in fields):
        reasons.append("missing_pixel_channel_depth_or_color_metadata_convention")
    elif image is not None and any(pixels[key] != observed[key] for key in fields):
        reasons.append("reference_png_conflicts_with_pixel_convention")
    if image is not None and canvas is not None and (
        (observed["width_px"], observed["height_px"]) != (canvas.width_px, canvas.height_px) or
        not _matches_dpi(observed, canvas.dpi)
    ):
        reasons.append("reference_png_conflicts_with_canvas_or_resolution")
    return reasons, canvas


def _matches_dpi(contract: dict, dpi: float) -> bool:
    # PNG pHYs uses integer pixels per metre. An absent pHYs leaves the
    # independently verified export record as the resolution evidence.
    return contract["dpi"] is None or all(abs(value - dpi) <= 0.013 for value in contract["dpi"])


def _strict(fixed, canvas, ref_geometry, strict_reasons, mapping_error, mapped, run, part, receipt, raw) -> dict:
    missing = list(strict_reasons)
    if mapping_error:
        missing.append(mapping_error)
    if missing:
        return {"status": "unassessable", "reasons": missing, "different_pixels": None}
    if run["status"] != "verified":
        return {"status": "failed", "reasons": [run["status"]], "different_pixels": None}
    reasons = []
    if part.layout.canvas != canvas:
        reasons.append("output_export_conditions_differ")
    displaced = [i for i, j in enumerate(mapped) if math.dist(ref_geometry.coordinates[i], part.layout.coordinates[j]) > COORDINATE_TOLERANCE_PT]
    if displaced:
        reasons.append("output_coordinates_differ")
    font = receipt.get("font")
    if not isinstance(font, dict) or not digest_matches(font.get("sha256"), fixed["font"]["sha256"].lower()):
        reasons.append("output_font_fingerprint_differs")
    raw_count = raw.get("different_pixels")
    if raw_count is None:
        reasons.append(raw.get("reason") or "output_pixel_conditions_differ")
    else:
        fields = ("icc_sha256", "gamma", "srgb", "chromaticity")
        if any(raw["reference"][field] != raw["output"][field] for field in fields):
            reasons.append("output_color_metadata_differs")
        if not _matches_dpi(raw["output"], canvas.dpi):
            reasons.append("output_png_resolution_differs")
        if raw_count:
            reasons.append("raw_pixels_differ")
    return {"status": "failed" if reasons else "passed", "reasons": reasons, "different_pixels": raw_count,
            "displaced_reference_atoms": displaced}


def _visual_reviews(sample, run_spec, run, parts, receipt, reference, protocol, phase, destination) -> dict:
    spec, mol, geometry, image = reference
    is_fixed = sample["group"] == "fixed_layout"
    fixed = spec.get("fixed")
    strict_reasons, canvas = _fixed_reference(fixed, image, geometry, phase) if is_fixed else ([], None)
    if is_fixed and not is_text(run_spec.get("mapping_evidence")):
        strict_reasons.append("missing_independent_atom_mapping_evidence")
    results = {}
    for name in PARTS:
        part = parts.get(name)
        unavailable = {"status": "unassessable", "reason": run["status"]}
        layout, style, raw = unavailable, unavailable, unavailable
        mapping, mapping_error = None, None
        if run["status"] == "verified":
            try:
                mapping, mapping_basis = atom_mapping(mol, part.mol, run_spec, require_evidence=is_fixed)
            except ValueError as error:
                mapping_error = str(error)
                layout = {"status": "unassessable", "reason": mapping_error}
            else:
                layout = {"status": "unassessable", "reason": "missing_independent_geometry"}
                if geometry is not None:
                    layout = measure_layout(mol, geometry, part, mapping,
                                            alignment="none" if is_fixed else protocol["alignment"],
                                            close_atom_distance_pt=protocol["close_atom_distance_pt"])
                    layout["atom_map"] = mapping
                    layout["mapping_evidence"] = mapping_basis
            style = measure_style(spec.get("style"), geometry, part, mapping, receipt)
            if image is None:
                raw = {"status": "unassessable", "reason": "missing_original_reference_png"}
            else:
                try:
                    output_png = decode_png(part.files["png"])
                except (OSError, ValueError) as error:
                    raw = {"status": "unassessable", "reason": f"output PNG: {error}"}
                else:
                    destination.mkdir(parents=True, exist_ok=True)
                    raw = compare_png(image, output_png, destination / f"{name}-difference.png",
                                      rotate_180=protocol["rotation_180_diagnostic"])
                    if not is_fixed and protocol.get("literature_measurements"):
                        try:
                            layout, style = assess(spec.get("marks", {}), image, output_png, part)
                        except ValueError as error:
                            layout = style = {"status": "unassessable", "reason": str(error)}
        results[name] = {"layout": layout, "style": style, "pixels": raw}
        if is_fixed:
            results[name]["strict"] = _strict(fixed, canvas, geometry, strict_reasons, mapping_error, mapping, run, part, receipt, raw)
    return results


def _review_sample(sample, versions, base, protocol, phase, destination) -> dict:
    row = {key: sample[key] for key in ("sample_id", "group", "category", "difficulty", "eligible")}
    if not sample["eligible"]:
        return {**row, "exclusion_reason": sample["exclusion_reason"]}
    spec = sample.get("reference", {})
    failures = {}
    mol, geometry, image = None, None, None
    try:
        mol = read_reference_identity(spec.get("identity"), base)
    except (OSError, ValueError, RuntimeError) as error:
        failures["identity"] = str(error)
    if mol is not None:
        try:
            geometry = read_geometry(spec.get("geometry"), mol)
        except ValueError as error:
            failures["geometry"] = str(error)
    try:
        image = _reference_png(spec, base)
    except (OSError, ValueError) as error:
        failures["image"] = str(error)

    row["reference"] = {"image_sha256": image.sha256 if image is not None else None, "missing_or_unusable": failures}
    if protocol.get("literature_measurements") and sample["group"] == "autonomous":
        row["reference"]["marks"] = spec.get("marks")
    if mol is not None:
        row["reference"]["identity_evidence"] = spec["identity"]["evidence"]
        if "sha256" in spec["identity"]:
            row["reference"]["identity_mol_sha256"] = spec["identity"]["sha256"]
    if sample["group"] == "fixed_layout" and isinstance(spec.get("fixed"), dict):
        row["reference"]["source"] = {key: spec["fixed"].get(key) for key in ("provenance", "kind", "verified")}
    row["runs"] = {}
    for version in versions:
        run_spec = sample.get("runs", {}).get(version, {})
        run, parts, receipt = inspect_run(run_spec, base, sample, mol)
        run["appearance"] = _visual_reviews(sample, run_spec, run, parts, receipt, (spec, mol, geometry, image),
                                            protocol, phase, destination / version)
        if (destination / version).is_dir():
            run["difference_image_directory"] = f"{destination.name}/{version}"
        row["runs"][version] = run
    return row


def evaluate(manifest_path: Path, output: Path) -> dict:
    manifest, protocol, fingerprints = _load_manifest(manifest_path)
    if output.exists():
        raise FileExistsError(f"review destination already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".thinkdraw-review-", dir=output.parent) as temporary:
        staging = Path(temporary) / "report"
        staging.mkdir()
        versions = manifest["versions"]
        rows = [_review_sample(sample, versions, manifest_path.parent, protocol, manifest["phase"], staging / f"sample-{index:04d}")
                for index, sample in enumerate(manifest["samples"], 1)]
        report = {"schema": 1, "task": "A-3-001", "phase": manifest["phase"], "protocol": protocol,
                  **fingerprints, "decoder": f"Pillow {PIL.__version__}", "numpy": np.__version__,
                  "rdkit": rdkit.__version__, "versions": versions, "samples": rows, "summary": summarize(rows, versions)}
        if "baseline" in versions:
            report["comparison_2a"] = compare_versions(rows, protocol.get("comparison"))
        (staging / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        for delay in (0.1, 0.2, 0.4, 0.8):
            try:
                staging.rename(output)
                break
            except PermissionError as error:
                # Windows scanners can briefly hold a handle to a new report.
                if getattr(error, "winerror", None) not in (5, 32) or output.exists():
                    raise
                sleep(delay)
        else:
            staging.rename(output)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.thinkdraw_review", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Manifest schema 1
  Use phase development or holdout, protocol {file, sha256}, versions, and samples.
  Set versions.candidate and, for 2A comparison, versions.baseline to batch identifiers.
  All file paths are relative to the manifest directory unless they are absolute.

Sample
  Set sample_id, group (autonomous or fixed_layout), category, difficulty and eligible.
  Ineligible rows record exclusion_reason. Eligible rows record inchi, reference and runs.
  runs.candidate and runs.baseline may give output (the run.py output directory) or failure.
  A supplied atom_map lists output atom indices in reference order and needs mapping_evidence.

Independent reference
  reference.image and image_sha256 identify the original PNG. reference.identity gives
  evidence and one of inchi or {mol, sha256}. reference.geometry gives evidence,
  unit (pt), y_axis (up or down), origin_pt, and coordinates in reference atom order.
  Optional label_boxes_pt maps atom indices to [x0,y0,x1,y1] canvas-relative bounds, Y down.
  reference.style gives evidence and measurements such as bond_stroke_width_pt and label_size_pt.

Fixed-layout proof
  Supply reference.fixed with provenance, verified=true, kind chemdraw_acs1996_original
  (self_generated is also allowed in development), canvas, ACS 1996 style, and a font with
  family, version and sha256. The canvas gives width_px, height_px, dpi, origin_pt (Y up),
  and background (#rrggbb). pixels gives mode, channels, bit_depth, icc_sha256, gamma, srgb,
  and chromaticity. Use null for absent color metadata. Fixed runs require an explicit atom map.

Protocol schema 1
  Declare pillow_version, alignment (none, translate or rigid), close_atom_distance_pt,
  and rotation_180_diagnostic (boolean). comparison is optional. It takes layout_metric,
  style_metric, min_pairs_by_category, min_improvement and max_regression (layout/style),
  aggregation=median_paired_delta, and tie_rule=retain_baseline.

The output directory contains report.json and difference masks where PNG arrays are comparable.""",
    )
    parser.add_argument("manifest", type=Path, help="schema 1 JSON review manifest")
    parser.add_argument("output", type=Path, help="new review directory")
    args = parser.parse_args()
    try:
        report = evaluate(args.manifest, args.output)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"thinkdraw review: {error}\n")
    print(json.dumps({"report": str(args.output / "report.json"), "samples": len(report["samples"]),
                      "comparison_2a": report.get("comparison_2a", {}).get("status")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
