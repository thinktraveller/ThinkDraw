"""Read one JSON request and publish a fully verified local drawing batch."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


# The bundle path must also work when the interpreter is started with -I.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _draw(request, output: Path, arial: Path, opsin) -> dict:
    from thinkdraw.formats import FontError, FormatError, render_formats
    from thinkdraw.identity import resolve_identity, resolve_layout_fallback
    from thinkdraw.layout import LayoutError, fixed_layout, generate_layout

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

    result = {**identity.to_dict(), "layout": layout.to_dict(mol)}
    try:
        final = render_formats(mol, layout.final, arial)
        baseline = final if layout.baseline == layout.final else render_formats(mol, layout.baseline, arial)
    except FontError as error:
        return {**result, "status": "environment_error", "format_error": str(error)}
    except FormatError as error:
        return {**result, "status": "generation_failed", "format_error": str(error)}

    files = {
        **{f"baseline/structure.{ext}": data for ext, data in baseline.files.items()},
        **{f"final/structure.{ext}": data for ext, data in final.files.items()},
    }
    result.update(status="success", files={name: sha256(data).hexdigest() for name, data in files.items()},
                  font={"sha256": final.font_sha256, "properties": asdict(layout.final.style)},
                  native_cdxml_validation="not_run")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".thinkdraw-", dir=output.parent) as temporary:
        staging = Path(temporary) / "drawing"
        (staging / "baseline").mkdir(parents=True)
        (staging / "final").mkdir()
        for name, data in files.items():
            (staging / name).write_bytes(data)
        (staging / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        staging.rename(output)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="UTF-8 JSON request file")
    parser.add_argument("output", type=Path, help="new destination directory")
    parser.add_argument("--arial", type=Path, default=Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts/arial.ttf")
    parser.add_argument("--opsin-jar", type=Path)
    parser.add_argument("--java", type=Path)
    args = parser.parse_args()
    if args.java and not args.opsin_jar:
        parser.error("--java requires --opsin-jar")
    try:
        request = json.loads(args.request.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as error:
        result = {"status": "invalid_input", "error": str(error)}
    else:
        try:
            if args.output.exists():
                raise FileExistsError(f"destination already exists: {args.output}")
            from thinkdraw.identity import OpsinConfig
            opsin = OpsinConfig(jar=args.opsin_jar, java=args.java or "java") if args.opsin_jar else None
            result = _draw(request, args.output, args.arial, opsin)
        except (OSError, ImportError) as error:
            result = {"status": "environment_error", "error": str(error)}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
