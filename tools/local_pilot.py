"""Run one restartable local development round with distinct draw and review processes.

This is a local experiment, never proof of separate Codex identities or a holdout
evaluation. The drawing worker receives only opaque IDs and InChIs via stdin.
The reviewer receives the independent references after all drawings are sealed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256, file_digest
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.thinkdraw_review.rounds import RoundJournal, version_fingerprint

SPLITS = ("dev_train", "dev_validation")
ENGINE = "trusted_local_process"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def put(path, value):
    data = (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    if path.is_file():
        require(path.read_bytes() == data, "a frozen local record changed: " + path.name)
    else:
        with path.open("xb") as stream:
            stream.write(data)
    return digest(path)


def checked_bundle(archive, expected, installation):
    require(digest(archive) == expected, "unexpected package hash")
    with ZipFile(archive) as z:
        manifest = z.read("thinkdraw/bundle-manifest.json")
        files = json.loads(manifest)["files_sha256"]
        require(set(z.namelist()) == {"thinkdraw/" + k for k in [*files, "bundle-manifest.json"]}
                and len(z.infolist()) == len(files) + 1, "unexpected package entries")
        if not installation.exists():
            installation.parent.mkdir(exist_ok=True, parents=True)
            with TemporaryDirectory(dir=installation.parent) as tmp:
                for entry in z.infolist():
                    path = (Path(tmp) / entry.filename).resolve()
                    require(path.is_relative_to(Path(tmp).resolve() / "thinkdraw") and ":" not in entry.filename,
                            "unsafe package member")
                    z.extract(entry, tmp)
                (Path(tmp) / "thinkdraw").rename(installation)
        require((installation / "bundle-manifest.json").read_bytes() == manifest, "installed manifest differs")
    require({p.relative_to(installation).as_posix() for p in installation.rglob("*") if p.is_file()}
            == set(files) | {"bundle-manifest.json"}, "unexpected installed files")
    for name, wanted in files.items():
        path = (installation / name).resolve()
        require(path.is_relative_to(installation) and digest(path) == wanted, "installed file mismatch: " + name)
    rules = {k: v for k, v in files.items() if k.split("/")[0] not in {"licenses", "runtime"}}
    return version_fingerprint(expected, sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest())


def draw_inputs(data, bindings, summary):
    require(summary["partition_sha256"] == bindings["partition"], "development partition changed")
    ids, inchis, rows = set(), set(), []
    for split in SPLITS:
        path = data / split / "draw.jsonl"
        require(digest(path) == summary["splits"][split]["draw_sha256"], "drawing roster changed")
        for line in path.read_bytes().splitlines():
            row = json.loads(line)
            require(set(row) == {"sample_id", "inchi"} and row["sample_id"] not in ids and row["inchi"] not in inchis,
                    "invalid or duplicate development request")
            ids.add(row["sample_id"])
            inchis.add(row["inchi"])
            rows.append(line)
    require(len(rows) == summary["pilot_count"] and 1 <= len(rows) <= 100, "outside pilot budget")
    return b"\n".join(sorted(rows, key=lambda line: json.loads(line)["sample_id"])) + b"\n"


def clean_env(directory):
    system = Path(os.environ["SystemRoot"])
    return {"SystemRoot": str(system), "WINDIR": str(system), "PATH": str(system / "System32"),
            "TEMP": str(directory), "TMP": str(directory), "OPENBLAS_NUM_THREADS": "1"}


def execute(command, cwd, env, log, *, stdin=None):
    start = time.monotonic()
    result = subprocess.run(command, input=stdin, cwd=cwd, env=env, capture_output=True, timeout=1800)
    log.write_bytes(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError(f"process exit {result.returncode}. See {log.name} in {log.parent.name}")
    return round(time.monotonic() - start, 3)


def run_draw(work, package, version, payload):
    wrapper = ROOT / "tools/draw_isolated.py"
    job = {"role": "drawing", "execution": ENGINE, "version": version, "worker_sha256": digest(wrapper),
           "stdin_sha256": sha256(payload).hexdigest(), "rows": len(payload.splitlines())}
    request = put(work / "draw-request.json", job)
    canary = work / "canary.txt"
    if not canary.exists():
        canary.write_text("synthetic access probe\n", encoding="ascii")
    ticket = work / "draw-receipt.json"
    if not ticket.exists():
        attempt = 1
        while (work / f"draw-{attempt}").exists():
            attempt += 1
        output = work / f"draw-{attempt}"
        elapsed = execute([package / "runtime/python/python.exe", "-I", "-B", wrapper, output],
                          package, clean_env(work), work / f"draw-{attempt}.log", stdin=payload)
        put(ticket, {"execution": ENGINE, "output": output.name, "request_sha256": request,
                     "drawing_sha256": digest(output / "drawing.json"), "elapsed_s": elapsed})
    receipt = read(ticket)
    path = work / receipt["output"]
    require(receipt["request_sha256"] == request and digest(path / "drawing.json") == receipt["drawing_sha256"],
            "drawing receipt mismatch")
    manifest = read(path / "drawing.json")
    require(manifest["mode"] == ENGINE and manifest["python_audit_canary"] == "denied" and
            manifest["request_sha256"] == job["stdin_sha256"], "drawing process boundary mismatch")
    submissions = {r["sample_id"]: r["receipt_sha256"] for r in manifest["records"]}
    require(set(submissions) == {json.loads(x)["sample_id"] for x in payload.splitlines()}, "missing drawings")
    for sid, value in submissions.items():
        require(digest(path / sid / "result.json") == value, "changed drawing result")
    return {"request_sha256": request, "receipt_sha256": digest(ticket)}, path, submissions


def run_review(work, study, bindings, roles, journal, batch, round_number):
    protocol = study / "protocol.json"
    require(digest(protocol) == bindings["protocol"], "frozen protocol changed")
    reports, rosters, inputs = {}, {}, {}
    for split in SPLITS:
        registry = study / split / "registry.json"
        require(digest(registry) == bindings["rosters"][split], "review roster changed")
        rows = read(registry)
        require(all(r["split"] == split and r["eligible"] and r["group"] == "autonomous" for r in rows),
                "only autonomous development data allowed")
        rosters[split] = rows
        for row in rows:
            row["runs"] = {role: {"output": str(folder / row["sample_id"])} for role, (_, folder) in roles.items()}
        spec = {"schema": 1, "phase": "development", "protocol": {"file": str(protocol), "sha256": digest(protocol)},
                "versions": {role: v["id"] for role, (v, _) in roles.items()}, "samples": rows}
        inputs[split] = put(work / (split + ".json"), spec)
    request = put(work / "review-request.json", {"execution": ENGINE, "manifests": inputs, "reviewer": bindings["reviewer"]})
    if round_number:
        journal.record_dispatch(batch, "B", request_sha256=request)
    for split in SPLITS:
        out = work / ("review-" + split)
        if not out.exists():
            execute([sys.executable, "-s", "-B", "-m", "src.thinkdraw_review", work / (split + ".json"), out],
                    ROOT, clean_env(work), work / (split + ".log"))
        file = out / "report.json"
        require(read(file)["manifest_sha256"] == inputs[split], "review report differs from request")
        reports[split] = file
    receipt = put(work / "review-receipt.json", {"execution": ENGINE, "request_sha256": request,
                                                 "reports": {split: digest(p) for split, p in reports.items()}})
    return {"request_sha256": request, "receipt_sha256": receipt}, reports, rosters


def metrics(report, role="candidate"):
    r = read(report)
    runs = [row["runs"][role] for row in r["samples"]]
    info = {"rows": len(runs), "statuses": Counter(x["status"] for x in runs),
            "verified": sum(x["status"] == "verified" for x in runs), "metrics": {}}
    for phase in ("baseline", "final"):
        info["metrics"][phase] = {}
        for name in ("layout", "style"):
            metric = r["protocol"]["comparison"][name + "_metric"]
            vals = [v for x in runs if x["status"] == "verified"
                    and (v := x["appearance"][phase][name].get("metrics", {}).get(metric)) is not None]
            info["metrics"][phase][name] = {"pairs": len(vals), "median": median(vals) if vals else None}
    return info


def run(args):
    workroot, data, study, install = [p.resolve() for p in (args.work, args.data, args.study, args.install)]
    require(not (install.is_relative_to(data) or install.is_relative_to(study) or workroot.is_relative_to(install)),
            "package cannot contain experiment materials")
    require(digest(study / "bindings.json") == args.bindings_sha256, "development bindings changed")
    bindings = read(study / "bindings.json")
    require({f.name: digest(f) for f in (ROOT / "src/thinkdraw_review").glob("*.py")} == bindings["reviewer"],
            "the frozen reviewer changed")
    payload = draw_inputs(data, bindings, read(data / "summary.json"))
    version = checked_bundle(args.archive.resolve(), args.package_sha256, install)
    n = args.round
    require(0 <= n <= 10, "invalid round")
    batch = f"local-{n:02d}"
    work = workroot / batch
    work.mkdir(exist_ok=True, parents=True)
    journal = RoundJournal(workroot / "development.sqlite3")
    roles = {"candidate": (version, None)}
    if n:
        state = journal.state()
        last = state["rounds"][-1] if state["rounds"] else None
        if last and last["round"] == n and last["status"] == "complete":
            require(version == last["candidate"] and args.change == last["change"], "completed round differs")
            if (work / "summary.json").exists():
                return read(work / "summary.json")
            best_number = next((r["round"] for r in state["rounds"][:-1]
                                if r["candidate"] == last["best_before"]), 0)
            roles["baseline"] = (last["best_before"], None)
        else:
            expected = len(state["rounds"]) + (0 if last and last["status"] == "pending" else 1)
            require(n == expected, "unexpected round number")
            journal.start_round(batch, version, change=args.change)
            roles["baseline"] = (state["best"], None)
            best_number = state["best_round"]
        best_dir = workroot / f"local-{best_number:02d}"
        roles["baseline"] = (roles["baseline"][0], best_dir / read(best_dir / "draw-receipt.json")["output"])
    elif (work / "summary.json").is_file():
        require(version == journal.state()["freeze"]["baseline"]["version"], "baseline package changed")
        return read(work / "summary.json")

    put(work / "version.json", {"version": version, "archive": str(args.archive.resolve()), "change": args.change,
                                "execution": ENGINE, "driver_sha256": digest(Path(__file__))})
    drawing, folder, submissions = run_draw(work, install, version, payload)
    roles["candidate"] = (version, folder)
    finished = n and last and last["round"] == n and last["status"] == "complete"
    if n and not finished:
        journal.record_dispatch(batch, "A", **drawing)
        for sample in journal.state()["freeze"]["samples"]:
            sid = sample["sample_id"]
            journal.record_drawing(batch, sid, receipt_sha256=submissions[sid])
    review, reports, rosters = run_review(work, study, bindings, roles, journal, batch, n if not finished else 0)
    require({r["sample_id"]: r["inchi"] for rows in rosters.values() for r in rows} ==
            {r["sample_id"]: r["inchi"] for r in map(json.loads, payload.splitlines())}, "review inputs differ")
    for rows in rosters.values():
        require(all(r["reference"]["identity"]["sha256"] == digest(Path(r["reference"]["identity"]["mol"]))
                    and r["reference"]["image_sha256"] == digest(Path(r["reference"]["image"])) for r in rows),
                "reference changed since freeze")
    validation = reports["dev_validation"].read_bytes()
    info = {split: metrics(file) for split, file in reports.items()}
    regression = work / "regression.json"
    if not regression.exists():
        execute([install / "runtime/python/python.exe", "-I", "-B", args.regression.resolve(), install, regression],
                install, clean_env(work), work / "regression.log")
    checks = read(regression)
    require(checks.get("script_sha256") == digest(args.regression.resolve()), "regression script differs")
    info.update(regression_passed=checks["passed"], package_sha256=args.package_sha256, change=args.change,
                execution=ENGINE, official_blind_evaluation=False, round=n, protocol_sha256=bindings["protocol"])
    if n:
        if not finished:
            journal.record_dispatch(batch, "B", **review)
        # All development cases have the same structure, output and coverage
        # gates. Only validation may promote a version based on appearance.
        from src.thinkdraw_review.scoring import compare_versions
        train_report = read(reports["dev_train"])
        train_gate = compare_versions(train_report["samples"], None)
        passed = checks["passed"] and train_gate.get("reason") == "missing_comparison_protocol"
        audit = put(work / "regression-and-training.json", {"public_regression_sha256": digest(regression),
                    "train_report_sha256": digest(reports["dev_train"]), "gate": train_gate, "passed": passed})
        item = journal.complete_round(batch, review=validation, regression={"passed": passed, "sha256": audit})
        verdict = item["review"]["comparison_2a"]
        info.update(verdict=verdict["status"], reason=verdict.get("reason"), promoted=item["promoted"],
                    paired_delta=verdict.get("appearance", {}).get("final", {}).get("overall", {}).get("medians"),
                    train_gate_passed=passed, best_package=item["best_after"]["package_sha256"],
                    consecutive_no_improvement=item["consecutive_no_improvement"], stop_reason=item["stop_reason"])
    else:
        journal.freeze(samples=rosters["dev_validation"], partition_sha256=bindings["partition"],
                       protocol=(study / "protocol.json").read_bytes(), baseline=version, baseline_report=validation,
                       baseline_dispatches={"A": drawing, "B": review})
        info.update(best_package=version["package_sha256"], consecutive_no_improvement=0, stop_reason=None)
    put(work / "summary.json", info)
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("work", "archive", "install", "data", "study", "regression"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("bindings-sha256", "package-sha256", "change"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--round", type=int, required=True)
    print(json.dumps(run(parser.parse_args()), indent=2))
