"""Read one JSON request and publish a fully verified local drawing batch."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time


# The bundle path must also work when the interpreter is started with -I.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _publish(staged: Path, output: Path):
    """Retry only transient Windows handle contention, never replace a destination."""
    for delay in (0.1, 0.25, 0.5, 1.0, None):
        if output.exists():
            raise FileExistsError(f"destination already exists: {output}")
        try:
            staged.rename(output)
            return
        except PermissionError as error:
            if delay is None or getattr(error, "winerror", None) not in (5, 32):
                raise
            time.sleep(delay)


def _parse_json(text):
    def unique(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError("duplicate JSON field")
        return row

    def invalid(value):
        raise ValueError(f"invalid JSON number: {value}")
    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid)


def _deliver(root: Path, stem: str, files: dict[str, bytes]) -> dict[str, str]:
    """Keep only verified final artwork in the format-first delivery tree."""
    paths = {}
    for ext, data in files.items():
        relative = f"deliverables/{ext.upper()}/{stem}.{ext}"
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        paths[ext] = relative
    return paths


def _draw(request, output: Path, arial: Path, opsin, *, batch_root: Path | None = None) -> dict:
    from thinkdraw.formats import FontError, FormatError, LabelCollision, OutputOptions, render_formats
    from thinkdraw.identity import resolve_identity, resolve_layout_fallback
    from thinkdraw.layout import LayoutError, clearance_rotations, fixed_layout, generate_layout

    # Keep output preferences separate from chemical evidence. The autonomous
    # assessment still accepts only an opaque sample ID and an InChI.
    options = OutputOptions()
    if isinstance(request, dict) and request.get("mode", "daily") in ("daily", "fixed_layout"):
        try:
            options = OutputOptions.from_request(request)
        except ValueError as error:
            return {"status": "invalid_input", "code": "invalid_output_options", "message": str(error)}
        request = {key: value for key, value in request.items() if key not in ("color", "formats")}
    identity = resolve_identity(request, opsin=opsin)
    if identity.status != "resolved":
        return identity.to_dict()
    mol = identity.mol
    is_fixed = request.get("mode") == "fixed_layout"
    try:
        layout = fixed_layout(mol, request["layout"]) if is_fixed else generate_layout(mol)
    except LayoutError as error:
        if is_fixed:
            return {**identity.to_dict(), "status": "invalid_input", "layout_error": str(error)}
        identity = resolve_layout_fallback(request, identity, str(error), opsin=opsin)
        if identity.status != "resolved":
            return identity.to_dict()
        mol = identity.mol
        try:
            layout = generate_layout(mol)
        except LayoutError as fallback_error:
            return {**identity.to_dict(), "status": "generation_failed", "layout_error": str(fallback_error)}

    def render_phase(original):
        try:
            return original, render_formats(mol, original, arial, options=options), 0
        except LabelCollision:
            if is_fixed:
                raise
            for degrees, alternative in clearance_rotations(original):
                try:
                    return alternative, render_formats(mol, alternative, arial, options=options), degrees
                except LabelCollision:
                    continue
            raise

    result = {**identity.to_dict(), "layout": layout.to_dict(mol),
              "output_options": {"color": options.color, "formats": list(options.formats)}}
    try:
        chosen = render_phase(layout.final)
        initial = chosen if layout.baseline == layout.final else render_phase(layout.baseline)
        final, baseline = chosen[1], initial[1]
        turns = tuple(f"{phase}_label_clearance_{angle}deg"
                      for phase, angle in (("baseline", initial[2]), ("final", chosen[2])) if angle)
        if turns:
            layout = replace(layout, baseline=initial[0], final=chosen[0], rules=layout.rules + turns)
            result["layout"] = layout.to_dict(mol)
    except FontError as error:
        return {**result, "status": "environment_error", "format_error": str(error)}
    except (FormatError, LayoutError) as error:
        return {**result, "status": "generation_failed", "format_error": str(error)}

    files = {
        **{f"baseline/structure.{ext}": data for ext, data in baseline.files.items()},
        **{f"final/structure.{ext}": data for ext, data in final.files.items()},
    }
    result.update(status="success", files={name: sha256(data).hexdigest() for name, data in files.items()},
                  font={"sha256": final.font_sha256, "properties": asdict(layout.final.style)},
                  native_cdxml_validation="not_run" if "cdxml" in options.formats else "not_requested")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".thinkdraw-", dir=output.parent) as temporary:
        staging = Path(temporary) / "drawing"
        (staging / "baseline").mkdir(parents=True)
        (staging / "final").mkdir()
        for name, data in files.items():
            (staging / name).write_bytes(data)
        # Preserve the original paths and hashes for review and frozen pilots.
        # Batch paths are relative to batch.json, not the individual result.
        if batch_root is None:
            result["deliverables"] = _deliver(staging, "structure", final.files)
        (staging / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _publish(staging, output)
        if batch_root is not None:
            result["deliverables"] = _deliver(batch_root, output.name, final.files)
    return result


def _batch(source: Path, output: Path, arial: Path, opsin) -> dict:
    """Publish successes independently and explain every rejected JSONL record."""
    output.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with TemporaryDirectory(prefix=".thinkdraw-batch-", dir=output.parent) as temporary:
        staging = Path(temporary) / "batch"
        staging.mkdir()
        with source.open(encoding="utf-8-sig") as stream:
            for line_no, raw in enumerate(stream, 1):
                if not raw.strip():
                    continue
                directory = f"item-{line_no:05d}"
                try:
                    row = _parse_json(raw)
                except (ValueError, RecursionError) as exc:
                    result = {"status": "invalid_input", "error": str(exc)}
                else:
                    result = _draw(row, staging / directory, arial, opsin, batch_root=staging)
                if result["status"] == "success":
                    rows.append({"line": line_no, "directory": directory, "status": "success",
                                 "sample_id": result.get("sample_id"), "source": result.get("source"),
                                 "output_options": result["output_options"], "deliverables": result["deliverables"]})
                else:
                    rows.append({"line": line_no, **result})
        if not rows:
            return {"status": "invalid_input", "error": "batch requires at least one JSON request"}
        count = sum(x["status"] == "success" for x in rows)
        report = {"status": "success" if count == len(rows) else "incomplete",
                  "total": len(rows), "succeeded": count, "items": rows}
        (staging / "batch.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        _publish(staging, output)
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="UTF-8 JSON request file")
    parser.add_argument("output", type=Path, help="new destination directory")
    parser.add_argument("--arial", type=Path, default=Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts/arial.ttf")
    parser.add_argument("--opsin-jar", type=Path)
    parser.add_argument("--java", type=Path)
    parser.add_argument("--batch", action="store_true", help="read one JSON request per nonblank UTF-8 line")
    args = parser.parse_args()
    if args.java and not args.opsin_jar:
        parser.error("--java requires --opsin-jar")
    try:
        request = None if args.batch else _parse_json(args.request.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        result = {"status": "invalid_input", "error": str(error)}
    else:
        try:
            if args.output.exists():
                raise FileExistsError(f"destination already exists: {args.output}")
            from thinkdraw.identity import OpsinConfig
            opsin = OpsinConfig(jar=args.opsin_jar, java=args.java or "java") if args.opsin_jar else None
            if args.batch:
                result = _batch(args.request, args.output, args.arial, opsin)
            else:
                result = _draw(request, args.output, args.arial, opsin)
        except (UnicodeError, RecursionError) as error:
            result = {"status": "invalid_input", "error": str(error)}
        except (OSError, ImportError) as error:
            result = {"status": "environment_error", "error": str(error)}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
