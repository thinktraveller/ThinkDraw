"""Run a trusted local ThinkDraw drawing job with a restricted Python I/O policy.

This entry supports development experiments, not hostile code or agent isolation.
Uses an isolated package interpreter, anonymized stdin, and a new output tree.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time


def policy(skill, output, font):
    roots = (skill, output)
    blocked = []

    def inside(path, directory):
        return path == directory or path.is_relative_to(directory)

    def guard(event, args):
        if event in ("open", "os.listdir", "os.scandir"):
            obj = args[0]
            if isinstance(obj, int):
                return
            path = Path(os.fsdecode(obj or ".")).resolve()
            write = event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if (inside(path, output) if write else
                    path == font or any(inside(path, allowed) for allowed in roots)):
                return
        elif (not event.startswith(("socket.", "subprocess.", "winreg.")) and
              event not in ("os.system", "os.startfile", "os.exec", "os.spawn")):
            return
        blocked.append(event)
        raise PermissionError("drawing I/O outside this job is disabled: " + event)

    sys.addaudithook(guard)
    return blocked


def main():
    if not (sys.flags.isolated and sys.dont_write_bytecode):
        raise RuntimeError("launch the package interpreter with -I -B")
    package = Path(sys.executable).resolve().parents[2]
    if not (package / "run.py").is_file() or Path.cwd().resolve() != package:
        raise RuntimeError("unexpected working directory or runtime")
    output = Path(sys.argv[1]).resolve()
    output.mkdir(exist_ok=False)
    font = Path(os.environ["SystemRoot"]) / "Fonts/arial.ttf"
    blocked = policy(package, output, font.resolve())
    # A synthetic local sibling file proves that the cooperative Python guard
    # is actually installed before the engine sees the development requests.
    try:
        (output.parent / "canary.txt").read_bytes()
    except PermissionError:
        if blocked != ["open"]:
            raise
    else:
        raise RuntimeError("the read boundary was not active")
    sys.path.insert(0, str(package))
    from run import _draw

    start = time.monotonic()
    records = []
    request_digest = hashlib.sha256()
    for line in sys.stdin.buffer:
        request_digest.update(line)
        request = json.loads(line)
        if (set(request) != {"sample_id", "inchi"} or
                not re.fullmatch(r"td-[0-9a-f]{64}", request["sample_id"]) or
                not isinstance(request["inchi"], str) or not request["inchi"].startswith("InChI=")):
            raise ValueError("invalid autonomous development row")
        code = request["sample_id"]
        dest = output / code
        if dest.exists():
            raise ValueError("repeated development ID")
        for delay in (0.1, 0.25, 0.5, 1.0, None):
            try:
                result = _draw({"mode": "autonomous", **request}, dest, font, None)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or dest.exists() or delay is None:
                    raise
                time.sleep(delay)
        if result["status"] != "success":
            dest.mkdir()
            (dest / "result.json").write_text(json.dumps(result, ensure_ascii=True), encoding="utf-8")
        records.append({"sample_id": code, "status": result["status"],
                        "receipt_sha256": hashlib.sha256((dest / "result.json").read_bytes()).hexdigest()})
    if not records or blocked != ["open"]:
        raise RuntimeError(f"empty job or unexpected denied events: {blocked}")
    manifest = {"mode": "trusted_local_process", "role": "drawing", "os_isolation": False,
                "python_audit_canary": "denied", "request_sha256": request_digest.hexdigest(),
                "interpreter_sha256": hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
                "pid": os.getpid(), "elapsed_s": round(time.monotonic() - start, 3), "records": records}
    (output / "drawing.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({"rows": len(records), "elapsed_s": manifest["elapsed_s"], "canary": "denied"}))


if __name__ == "__main__":
    main()
