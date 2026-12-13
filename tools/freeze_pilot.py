"""A-3-003. Export the exact winning local archive and its non-identifying release record.

No retraining, network access, original publications or holdout inputs are used.
The drawing and review job receipts remain in the private experiment directory.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]
from build_bundle import RUNTIME_ORIGIN, SKILL_FILES
from local_pilot import SPLITS, digest, draw_inputs, metrics, put, read, require
from src.thinkdraw_review.rounds import MAX_ROUNDS, NO_IMPROVEMENT_LIMIT, RoundJournal, version_fingerprint
from src.thinkdraw_review.scoring import compare_versions


def fingerprint(data):
    return sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def source_files(commit):
    revision = git("rev-parse", "--verify", commit + "^{commit}").decode().strip()
    names = ["skills/thinkdraw/" + path for path in SKILL_FILES] + ["tools/build_bundle.py", "environment.yml"]
    hashes = {}
    for name in names:
        content = git("show", revision + ":" + name)
        require(content == (ROOT / name).read_bytes().replace(b"\r\n", b"\n"), "winning source changed: " + name)
        hashes[name] = fingerprint(content)
    return revision, hashes


def check_archive(archive, version, sources):
    require(digest(archive) == version["package_sha256"], "selected package changed")
    with ZipFile(archive) as z:
        data = z.read("thinkdraw/bundle-manifest.json")
        manifest = json.loads(data)
        files = manifest["files_sha256"]
        require(manifest["runtime_source_sha256"] == RUNTIME_ORIGIN, "unrecognized runtime source")
        require(sorted(z.namelist()) == sorted("thinkdraw/" + name for name in [*files, "bundle-manifest.json"]),
                "unexpected or repeated ZIP members")
        rules = {}
        for name, expected in files.items():
            require("\\" not in name and ":" not in name and not name.startswith("/") and
                    not set(name.split("/")) & {"", ".", ".."}, "unsafe archive path")
            if not name.startswith(("licenses/", "runtime/")):
                rules[name] = expected
                require(expected == sources["skills/thinkdraw/" + name], "packaged source differs: " + name)
            require(fingerprint(z.read("thinkdraw/" + name)) == expected, "member hash mismatch: " + name)
        require(set(rules) == set(SKILL_FILES), "packaged skill file list differs")
        require(version_fingerprint(version["package_sha256"], fingerprint(json.dumps(rules, sort_keys=True).encode()))
                == version, "rule fingerprint differs")
        return manifest, fingerprint(data)


def sources_and_protocol(data, study, db, expected_bindings):
    require(digest(study / "bindings.json") == expected_bindings, "development bindings changed")
    bindings = read(study / "bindings.json")
    protocol = study / "protocol.json"
    freeze = db["freeze"]
    require(bindings["partition"] == freeze["partition_sha256"] and
            bindings["protocol"] == digest(protocol) == freeze["protocol_sha256"] and
            read(protocol) == freeze["protocol"], "frozen data or scoring protocol changed")
    reviewer = {p.name: digest(p) for p in (ROOT / "src/thinkdraw_review").glob("*.py")}
    require(reviewer == bindings["reviewer"], "reviewer changed")
    summary = read(data / "summary.json")
    payload = draw_inputs(data, bindings, summary)
    rosters = {}
    for split in SPLITS:
        registry = study / split / "registry.json"
        require(digest(registry) == bindings["rosters"][split], "reference registry changed")
        rows = read(registry)
        lookup = {r["sample_id"]: r for r in rows}
        require(len(rows) == len(lookup) == summary["splits"][split]["count"], "unexpected split size")
        for row in rows:
            require(row["split"] == split and row["eligible"], "wrong development split")
            ref = row["reference"]
            image = Path(ref["image"]).resolve()
            identity = Path(ref["identity"]["mol"]).resolve()
            require(image.parent == data / split and identity.parent == study / split, "unexpected reference location")
            require(digest(image) == ref["image_sha256"] and digest(identity) == ref["identity"]["sha256"],
                    "frozen development reference changed")
        rosters[split] = lookup
    return bindings, rosters, fingerprint(payload)


def audit_round(folder, entry, number, bindings, rosters, payload_hash, regression, font_hash):
    version = entry["candidate"] if number else entry["version"]
    job = read(folder / "version.json")
    summary = read(folder / "summary.json")
    require(job["version"] == version and summary["package_sha256"] == version["package_sha256"] and
            job["driver_sha256"] == digest(ROOT / "tools/local_pilot.py") and summary["round"] == number and
            not summary["official_blind_evaluation"] and summary["protocol_sha256"] == bindings["protocol"],
            "job metadata differs")
    archive = Path(job["archive"])
    require(archive.is_file() and digest(archive) == version["package_sha256"], "archived version changed")
    for role, prefix in (("A", "draw"), ("B", "review")):
        req = digest(folder / (prefix + "-request.json"))
        receipt = folder / (prefix + "-receipt.json")
        require(digest(receipt) in entry["dispatches"][role][req] and read(receipt)["request_sha256"] == req,
                "incorrect dispatch evidence")
    work = read(folder / "draw-request.json")
    drawing = read(folder / "draw-receipt.json")
    directory = (folder / drawing["output"]).resolve()
    require(directory.parent == folder and digest(directory / "drawing.json") == drawing["drawing_sha256"],
            "drawing manifest differs")
    drawn = read(directory / "drawing.json")
    records = {r["sample_id"]: r for r in drawn["records"]}
    require(work["version"] == version and work["worker_sha256"] == digest(ROOT / "tools/draw_isolated.py")
            and work["stdin_sha256"] == drawn["request_sha256"] == payload_hash
            and drawn["python_audit_canary"] == "denied" and drawn["os_isolation"] is False
            and len(records) == work["rows"] == len(drawn["records"])
            and set(records) == set().union(*(set(r) for r in rosters.values())), "drawing requests changed")
    request = read(folder / "review-request.json")
    reports = read(folder / "review-receipt.json")["reports"]
    require(request["reviewer"] == bindings["reviewer"], "review source differs")
    checked = 0
    for split in SPLITS:
        path = folder / ("review-" + split) / "report.json"
        report = read(path)
        versions = {"candidate": version["id"]}
        if number:
            versions["baseline"] = entry["best_before"]["id"]
        require(digest(path) == reports[split] and report["protocol_sha256"] == bindings["protocol"]
                and digest(folder / (split + ".json")) == request["manifests"][split] == report["manifest_sha256"]
                and report["versions"] == versions and metrics(path) == summary[split], "review metadata differs")
        rows = report["samples"]
        require(len(rows) == len(rosters[split]) and {r["sample_id"] for r in rows} == set(rosters[split]),
                "reviewed roster differs")
        for row in rows:
            sid = row["sample_id"]
            run = row["runs"]["candidate"]
            base = (directory / sid).resolve()
            require(base.parent == directory and digest(base / "result.json") == run["receipt_sha256"]
                    == records[sid]["receipt_sha256"], "drawing receipt changed")
            result = read(base / "result.json")
            require(result["status"] == records[sid]["status"], "reported status differs")
            if run["status"] != "verified":
                continue
            require(result["status"] == "success" and result["font"]["sha256"] == font_hash
                    and run["chemical_correct"] is True and len(result["files"]) == 8, "verification result differs")
            for phase in ("baseline", "final"):
                part = run["parts"][phase]
                require(part["file_checks_passed"] and set(part["files"]) == {"svg", "png", "cdxml", "mol"},
                        "incomplete drawing")
                for ext, expected in part["files"].items():
                    name = phase + "/structure." + ext
                    require(digest(base / name) == expected == result["files"][name], "reviewed output changed")
                    checked += 1
        if split == "dev_validation":
            require(reports[split] == entry["review"]["sha256"], "recorded validation evidence changed")
            if number:
                decision = compare_versions(rows, report["protocol"]["comparison"])
                require(decision == entry["review"]["comparison_2a"] == report["comparison_2a"]
                        and decision["status"] == summary["verdict"], "decision differs from paired measurements")
    reg = read(folder / "regression.json")
    require(reg["script_sha256"] == digest(regression) and reg["passed"] == summary["regression_passed"],
            "regression evidence changed")
    if number:
        audit = folder / "regression-and-training.json"
        evidence = read(audit)
        require(digest(audit) == entry["regression"]["sha256"] and
                digest(folder / "regression.json") == evidence["public_regression_sha256"] and
                evidence["train_report_sha256"] == reports["dev_train"] and
                evidence["passed"] == entry["regression"]["passed"], "regression gate differs")
    return archive, {"number": number, "package": version["package_sha256"], "rules": version["rules_sha256"],
                     "summary": digest(folder / "summary.json"), "reports": reports,
                     "regression": digest(folder / "regression.json"), "checked_files": checked,
                     "verified": {s: summary[s]["verified"] for s in SPLITS},
                     "promoted": summary.get("promoted"), "status": summary.get("verdict", "baseline"),
                     "no_improvement": summary["consecutive_no_improvement"], "seconds_drawing": drawing["elapsed_s"]}


def collect(args):
    rounds = args.work.resolve()
    ledger = rounds / "development.sqlite3"
    require(digest(ledger) == args.journal_sha256, "journal does not match pin")
    db = RoundJournal(ledger).state()
    require(db["stop_reason"] and not db["pause_reason"], "pilot must reach its stopping rule first")
    bindings, rosters, payload_hash = sources_and_protocol(args.data.resolve(), args.study.resolve(),
                                                          db, args.bindings_sha256)
    font_hash = digest(args.font)
    winner = db["freeze"]["baseline"]["version"]
    best_number, streak, stop = 0, 0, None
    runs, archives = [], []
    for n, record in enumerate([db["freeze"]["baseline"], *db["rounds"]]):
        folder = rounds / f"local-{n:02d}"
        archive, checked = audit_round(folder, record, n, bindings, rosters, payload_hash, args.regression, font_hash)
        summary = read(folder / "summary.json")
        if n:
            require(not stop and record["round"] == n and record["status"] == "complete" and
                    record["best_before"] == winner and record["freeze_sha256"] == db["freeze_sha256"],
                    "round sequence changed")
            promote = checked["status"] == "improved" and record["regression"]["passed"]
            if promote:
                best_number, winner, streak = n, record["candidate"], 0
            else:
                streak += 1
            if n == MAX_ROUNDS:
                stop = "round_limit"
            elif streak == NO_IMPROVEMENT_LIMIT:
                stop = "consecutive_no_improvement"
            require(record["best_after"] == winner and record["promoted"] == promote == checked["promoted"]
                    and record["stop_reason"] == stop and record["consecutive_no_improvement"] == streak,
                    "best version or stopping sequence changed")
        require(summary["best_package"] == winner["package_sha256"] and summary["stop_reason"] == stop
                and checked["no_improvement"] == streak, "round summary disagrees with journal")
        runs.append(checked)
        archives.append(archive)
    require(winner == db["best"] and db["best_round"] == best_number and db["stop_reason"] == stop
            and db["consecutive_no_improvement"] == streak, "journal winner is inconsistent")
    commit, files = source_files(args.source_commit)
    original = archives[best_number]
    manifest, signature = check_archive(original, winner, files)
    require(digest(args.rebuilt) == winner["package_sha256"], "rebuild differs from selected archive")
    selected = rounds / f"local-{best_number:02d}"
    require(signature == read(selected / "regression.json")["manifest_sha256"], "wrong regression package")
    require(all(runs[best_number]["verified"][s] == len(rosters[s]) for s in SPLITS), "winner has coverage gaps")
    require(digest(ledger) == args.journal_sha256, "journal changed while exporting")
    record = {
        "task": "A-3-003", "release": "local_experiment", "official_blind_evaluation": False,
        "platform": manifest["platform"], "entry": manifest["entry"], "distribution": manifest["distribution_status"],
        "font_sha256": font_hash, "source_commit": commit, "sources": files, "runtime_origin": RUNTIME_ORIGIN,
        "package": winner, "manifest_sha256": signature, "members_checked": len(manifest["files_sha256"]),
        "bytes": original.stat().st_size, "rebuilt_identical": True, "journal_sha256": args.journal_sha256,
        "bindings_sha256": args.bindings_sha256, "freeze_sha256": db["freeze_sha256"],
        "study": bindings, "comparison": db["freeze"]["protocol"]["comparison"],
        "draw_inputs_sha256": payload_hash, "rounds": runs, "best_round": best_number, "stop_reason": stop,
        "previous_promotion": max([r["number"] for r in runs if r["promoted"] and r["number"] < best_number] or [0]),
        "reviewed_outputs": sum(r["checked_files"] for r in runs),
    }
    return original, record


def publish(original, record, target):
    name = "thinkdraw-windows-x64.zip"
    expected = record["package"]["package_sha256"]
    sidecar = (expected + "  " + name + "\n").encode("ascii")
    if target.exists():
        require(read(target / "freeze.json") == record and digest(target / name) == expected and
                (target / (name + ".sha256")).read_bytes() == sidecar, "existing delivery differs")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "delivery"
        stage.mkdir()
        shutil.copyfile(original, stage / name)
        require(digest(stage / name) == expected, "export copy differs")
        (stage / (name + ".sha256")).write_bytes(sidecar)
        put(stage / "freeze.json", record)
        stage.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("work", "data", "study", "regression", "rebuilt", "output", "font"):
        parser.add_argument("--" + key, type=Path, required=True)
    for key in ("source-commit", "bindings-sha256", "journal-sha256"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args()
    archive, metadata = collect(args)
    publish(archive, metadata, args.output.resolve())
    print(json.dumps({k: metadata[k] for k in ("best_round", "stop_reason", "package", "bytes",
                                               "members_checked", "reviewed_outputs", "rebuilt_identical")}))
