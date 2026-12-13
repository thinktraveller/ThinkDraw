"""Local journal for the A-3-002 development pilot.

The caller supplies a stratified, reviewed dev_validation roster, the protocol
and A-3-001 report JSON bytes, and fingerprints for dispatch and regression
evidence. Promotion requires an improvement under 2A and a passing regression.
"""

from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3


MAX_STRUCTURES = 100
MAX_ROUNDS = 10
NO_IMPROVEMENT_LIMIT = 3
_PHASES = ("baseline", "final")
_FORMATS = {"svg", "png", "mol", "cdxml"}
_RUN_STATUSES = ("not_generated", "invalid_output", "identity_unassessable", "verified")
_COMPARISON_STATUSES = ("blocked", "unassessable", "no_improvement", "improved")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _fingerprint(value):
    return sha256(_encode(value).encode("utf-8")).hexdigest()


def _object(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _json_bytes(raw, label):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError(f"duplicate fields in {label}")
        return fields

    if not isinstance(raw, bytes):
        raise ValueError(f"{label} requires the original JSON bytes")
    value = _object(json.loads(raw, object_pairs_hook=unique_fields), label)
    _encode(value)  # Reject non-finite values throughout the input.
    return value


def _text(value, label):
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError(f"{label} must be nonempty printable text")
    return value


def _digest(value, label):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value, re.IGNORECASE) is None:
        raise ValueError(f"{label} must be a SHA-256 digest")
    return value.lower()


def _now():
    return datetime.now(timezone.utc).isoformat()


def version_fingerprint(package_sha256, rules_sha256):
    """Return a version record. Use its `id` in the A-3-001 report roles."""
    version = {"package_sha256": _digest(package_sha256, "package"), "rules_sha256": _digest(rules_sha256, "rules")}
    return {"id": _fingerprint(version), **version}


def _version(value):
    value = _object(value, "version")
    version = version_fingerprint(value.get("package_sha256"), value.get("rules_sha256"))
    if value.get("id", version["id"]) != version["id"]:
        raise ValueError("version ID does not match its package and rules")
    return version


def _roster(samples):
    if not isinstance(samples, (list, tuple)) or not 1 <= len(samples) <= MAX_STRUCTURES:
        raise ValueError(f"the validation roster must contain 1 to {MAX_STRUCTURES} structures")
    rows, seen_ids, seen_structures = [], set(), set()
    for sample in samples:
        sample = _object(sample, "sample")
        if sample.get("split") != "dev_validation" or sample.get("eligible") is not True:
            raise ValueError("the pilot roster requires eligible dev_validation samples")
        row = {key: _text(sample.get(key), key) for key in ("sample_id", "category", "difficulty")}
        structure = _text(sample.get("structure_key"), "verified structure key")
        sample_id = row["sample_id"]
        if sample_id in seen_ids or structure in seen_structures:
            raise ValueError("the roster contains a duplicate sample ID or structure")
        seen_ids.add(sample_id)
        seen_structures.add(structure)
        rows.append({**row, "split": "dev_validation", "structure_sha256": sha256(structure.encode("utf-8")).hexdigest()})
    return sorted(rows, key=lambda row: row["sample_id"])


def _run_evidence(run):
    run = _object(run, "reviewed run")
    status = run.get("status")
    if status not in _RUN_STATUSES:
        raise ValueError("every sample and version must have a terminal review status")
    receipt = run.get("receipt_sha256")
    if receipt is not None:
        receipt = _digest(receipt, "drawing receipt")
    appearance = _object(run.get("appearance"), "reviewed appearance")
    for phase in _PHASES:
        measurements = _object(appearance.get(phase), f"{phase} appearance")
        for metric in ("layout", "style", "pixels"):
            _text(_object(measurements.get(metric), metric).get("status"), f"{phase} {metric} assessment status")
    parts = _object(run.get("parts", {}), "reviewed drawing parts")
    files = {}
    for phase in _PHASES:
        part = _object(parts.get(phase, {}), f"{phase} drawing")
        hashes = _object(part.get("files", {}), f"{phase} file hashes")
        if status == "verified" and (set(hashes) != _FORMATS or part.get("file_checks_passed") is not True
                                     or part.get("identity") != "verified"):
            raise ValueError("verified drawing must pass identity and all four formats in both phases")
        files[phase] = {key: _digest(value, f"{phase} {key}") for key, value in hashes.items()}
    if status == "verified" and (receipt is None or run.get("reported_status") != "success"
                                 or run.get("chemical_correct") is not True):
        raise ValueError("verified drawing lacks its success receipt or independent chemical check")
    return {"status": status, "receipt_sha256": receipt, "files": files, "appearance_sha256": _fingerprint(appearance)}


def _review(raw, freeze, versions):
    report = _json_bytes(raw, "A-3-001 report")
    if type(report.get("schema")) is not int or report["schema"] != 1 or report.get("task") != "A-3-001":
        raise ValueError("an A-3-001 report with schema 1 is required")
    if report.get("phase") != "development":
        raise ValueError("only development reports can enter the pilot journal")
    if (report.get("protocol_sha256") != freeze["protocol_sha256"]
            or _encode(report.get("protocol")) != _encode(freeze["protocol"])):
        raise ValueError("review protocol differs from the frozen protocol")
    if report.get("versions") != {role: version["id"] for role, version in versions.items()}:
        raise ValueError("review version roles do not match the frozen baseline and requested candidate")

    roster = {sample["sample_id"]: sample for sample in freeze["samples"]}
    samples = report.get("samples")
    if not isinstance(samples, list) or len(samples) != len(roster):
        raise ValueError("review must cover every frozen sample exactly once")
    runs = {role: {} for role in versions}
    references = {}
    for row in samples:
        row = _object(row, "reviewed sample")
        sample_id = _text(row.get("sample_id"), "reviewed sample ID")
        if sample_id not in roster or sample_id in references:
            raise ValueError("review must cover every frozen sample exactly once")
        if row.get("group") != "autonomous" or row.get("eligible") is not True or any(
            row.get(key) != roster[sample_id][key] for key in ("category", "difficulty")
        ):
            raise ValueError("review group, eligibility or stratum differs from the frozen roster")
        references[sample_id] = _fingerprint(_object(row.get("reference"), "independent reference evidence"))
        reviewed = _object(row.get("runs"), "sample runs")
        if set(reviewed) != set(versions):
            raise ValueError("every frozen sample must have results for all declared roles")
        for role in versions:
            runs[role][sample_id] = _run_evidence(reviewed[role])
    evidence = {"sha256": sha256(raw).hexdigest(), "manifest_sha256": _digest(report.get("manifest_sha256"), "review manifest"),
                "reference_sha256_by_sample": references}
    if "baseline" in versions:
        comparison = _object(report.get("comparison_2a"), "2A comparison")
        if comparison.get("status") not in _COMPARISON_STATUSES:
            raise ValueError("review must include a completed 2A decision")
        evidence["comparison_2a"] = comparison
    return evidence, runs


def _coverage(samples, runs):
    counts = Counter()
    for sample in samples:
        if runs[sample["sample_id"]]["status"] == "verified":
            counts.update([(), (sample["category"],), (sample["category"], sample["difficulty"])])
    return counts


def _requests(dispatches):
    dispatches = _object(dispatches, "baseline dispatches")
    if set(dispatches) != {"A", "B"}:
        raise ValueError("baseline requires A and B dispatch evidence")
    result = {}
    for role, request in dispatches.items():
        request = _object(request, f"dispatch {role}")
        key = _digest(request.get("request_sha256"), f"request {role}")
        result[role] = {key: [_digest(request.get("receipt_sha256"), f"receipt {role}")]}
    return result


class RoundJournal:
    """Record one frozen pilot in a SQLite file using atomic, serialized updates."""

    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def _connection(self, *, create=False, write=False):
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.path.is_file():
            raise ValueError("the pilot has not been frozen")
        with closing(sqlite3.connect(self.path, isolation_level=None)) as connection, connection:
            if write:
                connection.execute("PRAGMA synchronous = FULL")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection

    @staticmethod
    def _load(connection):
        row = connection.execute("SELECT document FROM pilot WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("the pilot has not been frozen")
        state = json.loads(row[0])
        if state["schema"] != 1 or state["freeze_sha256"] != _fingerprint(state["freeze"]):
            raise ValueError("journal schema or frozen inputs differ")
        return state

    @contextmanager
    def _edit(self):
        with self._connection(write=True) as connection:
            state = self._load(connection)
            yield state
            connection.execute("UPDATE pilot SET document = ? WHERE id = 1", (_encode(state),))

    def freeze(self, *, samples, partition_sha256, protocol, baseline, baseline_report, baseline_dispatches):
        """Freeze validation inputs and the already reviewed initial baseline."""
        from .scoring import validate_comparison

        roster = _roster(samples)
        parsed = _json_bytes(protocol, "review protocol")
        comparison = _object(parsed.get("comparison"), "frozen 2A comparison")
        minimums = _object(comparison.get("min_pairs_by_category"), "minimum pairs by category")
        if (type(parsed.get("schema")) is not int or parsed["schema"] != 1 or not minimums
                or any(type(count) is not int or count < 1 for count in minimums.values())):
            raise ValueError("a schema 1 protocol with positive per-category pair minimums is required")
        validate_comparison(comparison)
        strata = Counter((sample["category"], sample["difficulty"]) for sample in roster)
        categories = Counter(sample["category"] for sample in roster)
        baseline = _version(baseline)
        frozen = {"samples": roster, "partition_sha256": _digest(partition_sha256, "development partition"),
                  "strata": [{"category": category, "difficulty": difficulty, "count": count}
                             for (category, difficulty), count in sorted(strata.items())],
                  "category_shortages": {key: minimum - categories[key] for key, minimum in minimums.items()
                                         if categories[key] < minimum},
                  "categories_without_minimum": sorted(set(categories) - set(minimums)),
                  "protocol": parsed, "protocol_sha256": sha256(protocol).hexdigest()}
        review, runs = _review(baseline_report, frozen, {"candidate": baseline})
        frozen["baseline"] = {"version": baseline, "review": review, "drawings": runs["candidate"],
                              "dispatches": _requests(baseline_dispatches)}
        state = {"schema": 1, "task": "A-3-002", "freeze": frozen, "freeze_sha256": _fingerprint(frozen),
                 "best": baseline, "best_round": 0, "rounds": [], "consecutive_no_improvement": 0,
                 "pause_reason": None, "interruptions": [], "stop_reason": None}
        with self._connection(create=True, write=True) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS pilot (id INTEGER PRIMARY KEY CHECK(id = 1), document TEXT NOT NULL)")
            inserted = connection.execute("INSERT OR IGNORE INTO pilot VALUES (1, ?)", (_encode(state),))
            if inserted.rowcount == 1:
                return state
            existing = self._load(connection)
            if existing["freeze_sha256"] != state["freeze_sha256"]:
                raise ValueError("this journal is already frozen with different inputs")
            return existing

    def state(self):
        with self._connection() as connection:
            return self._load(connection)

    @staticmethod
    def _running(state):
        if state["stop_reason"] is not None:
            raise ValueError(f"the pilot has stopped: {state['stop_reason']}")
        if state["pause_reason"] is not None:
            raise ValueError("resume the paused pilot before recording more work")

    @staticmethod
    def _lookup(state, batch_id):
        return next((item for item in state["rounds"] if item["batch_id"] == batch_id), None)

    def _pending(self, state, batch_id):
        self._running(state)
        item = self._lookup(state, batch_id)
        if item is None or item["status"] != "pending":
            raise ValueError("the batch is not the pending round")
        return item

    def start_round(self, batch_id, candidate, *, change):
        """Record one change and bind the batch ID to its candidate fingerprints."""
        batch_id, candidate, change = _text(batch_id, "batch ID"), _version(candidate), _text(change, "change")
        with self._edit() as state:
            existing = self._lookup(state, batch_id)
            if existing is not None:
                if candidate != existing["candidate"] or change != existing["change"]:
                    raise ValueError("batch ID is already bound to different work")
                return existing
            self._running(state)
            rounds = state["rounds"]
            if rounds and rounds[-1]["status"] == "pending":
                raise ValueError("complete or resume the pending round first")
            if candidate == state["freeze"]["baseline"]["version"] or any(r["candidate"] == candidate for r in rounds):
                raise ValueError("candidate version was already used in this pilot")
            item = {"round": len(rounds) + 1, "batch_id": batch_id, "status": "pending", "started_at": _now(),
                    "freeze_sha256": state["freeze_sha256"], "candidate": candidate, "change": change,
                    "best_before": state["best"], "dispatches": {"A": {}, "B": {}}, "submissions": {}}
            rounds.append(item)
            return item

    def record_dispatch(self, batch_id, role, *, request_sha256, receipt_sha256=None):
        """Checkpoint an agent request or receipt by fingerprint, including retries."""
        if role not in ("A", "B"):
            raise ValueError("the dispatch role must be A or B")
        request = _digest(request_sha256, "agent request")
        receipt = None if receipt_sha256 is None else _digest(receipt_sha256, "agent receipt")
        with self._edit() as state:
            item = self._pending(state, batch_id)
            if role == "B" and len(item["submissions"]) != len(state["freeze"]["samples"]):
                raise ValueError("B requires completed A submissions for the entire roster")
            receipts = item["dispatches"][role].setdefault(request, [])
            if receipt is not None and receipt not in receipts:
                receipts.append(receipt)

    def record_drawing(self, batch_id, sample_id, *, receipt_sha256=None, failure=None):
        """Checkpoint a final A submission or a documented terminal generation failure."""
        if (receipt_sha256 is None) == (failure is None):
            raise ValueError("record either the drawing receipt or a terminal failure")
        submission = ({"receipt_sha256": _digest(receipt_sha256, "drawing receipt")} if failure is None
                      else {"failure": _text(failure, "generation failure")})
        with self._edit() as state:
            item = self._pending(state, batch_id)
            if not any(item["dispatches"]["A"].values()):
                raise ValueError("record a drawing agent receipt before its submissions")
            if sample_id not in {sample["sample_id"] for sample in state["freeze"]["samples"]}:
                raise ValueError("drawing is outside the frozen roster")
            previous = item["submissions"].setdefault(sample_id, submission)
            if previous != submission:
                raise ValueError("a different drawing submission is already recorded for this sample")

    def pause(self, reason):
        reason = _text(reason, "pause reason")
        with self._edit() as state:
            if state["pause_reason"] == reason:
                return state
            self._running(state)
            rounds = state["rounds"]
            pending = rounds[-1] if rounds and rounds[-1]["status"] == "pending" else None
            state["pause_reason"] = reason
            state["interruptions"].append({"reason": reason, "paused_at": _now(), "resumed_at": None,
                                          "batch_id": pending["batch_id"] if pending else None})
            return state

    def resume(self):
        with self._edit() as state:
            if state["pause_reason"] is not None:
                state["pause_reason"] = None
                state["interruptions"][-1]["resumed_at"] = _now()
            self._running(state)
            return state

    def complete_round(self, batch_id, *, review, regression):
        """Atomically commit a complete B report and the regression evidence.

        A rejected candidate leaves the previous best active and records its
        fingerprint for restoring that version from the caller's artifact store.
        """
        regression = _object(regression, "regression evidence")
        if type(regression.get("passed")) is not bool:
            raise ValueError("regression evidence must declare a Boolean result")
        regression = {"passed": regression["passed"], "sha256": _digest(regression.get("sha256"), "regression report")}
        if not isinstance(review, bytes):
            raise ValueError("complete review requires the original report bytes")
        report_digest = sha256(review).hexdigest()
        with self._edit() as state:
            prior = self._lookup(state, batch_id)
            if prior is not None and prior["status"] == "complete":
                if report_digest != prior["review"]["sha256"] or regression != prior["regression"]:
                    raise ValueError("the batch is already complete with different evidence")
                return prior

            item = self._pending(state, batch_id)
            if not any(item["dispatches"]["B"].values()):
                raise ValueError("a completed B dispatch receipt is required")
            freeze = state["freeze"]
            evidence, runs = _review(review, freeze, {"baseline": state["best"], "candidate": item["candidate"]})
            best_round = state["best_round"]
            best = state["rounds"][best_round - 1] if best_round else freeze["baseline"]
            if runs["baseline"] != best["drawings"]:
                raise ValueError("reviewed baseline differs from the registered best drawings or their assessments")
            if evidence["reference_sha256_by_sample"] != freeze["baseline"]["review"]["reference_sha256_by_sample"]:
                raise ValueError("independent reference evidence differs from the frozen baseline")
            for sample_id, drawing in runs["candidate"].items():
                submission = item["submissions"][sample_id]
                if (drawing["receipt_sha256"] != submission.get("receipt_sha256")
                        or drawing["receipt_sha256"] is None and drawing["status"] not in ("not_generated", "invalid_output")):
                    raise ValueError("reviewed candidate drawing does not match the A submission")

            improved = evidence["comparison_2a"]["status"] == "improved"
            if improved:
                if freeze["category_shortages"] or freeze["categories_without_minimum"]:
                    raise ValueError("2A improvement contradicts the frozen minimum pairs by category")
                baseline_coverage = _coverage(freeze["samples"], runs["baseline"])
                candidate_coverage = _coverage(freeze["samples"], runs["candidate"])
                blocked = any(run["status"] in ("invalid_output", "identity_unassessable")
                              for run in runs["candidate"].values())
                if blocked or not baseline_coverage <= candidate_coverage:
                    raise ValueError("2A improvement contradicts the identity, format or coverage gates")
            # Recompute from the samples. A stale or edited verdict must not
            # cause either a promotion or an early stop.
            from .scoring import compare_versions

            measured = compare_versions(json.loads(review)["samples"], freeze["protocol"]["comparison"])
            if _encode(measured) != _encode(evidence["comparison_2a"]):
                raise ValueError("2A comparison differs from the frozen scoring rule and sample measurements")
            promoted = improved and regression["passed"]
            if promoted:
                state.update(best=item["candidate"], best_round=item["round"], consecutive_no_improvement=0)
            else:
                state["consecutive_no_improvement"] += 1
            streak = state["consecutive_no_improvement"]
            if item["round"] == MAX_ROUNDS:
                state["stop_reason"] = "round_limit"
            elif streak == NO_IMPROVEMENT_LIMIT:
                state["stop_reason"] = "consecutive_no_improvement"
            item.update(status="complete", completed_at=_now(), review=evidence, drawings=runs["candidate"], regression=regression,
                        promoted=promoted, best_after=state["best"], rollback_to=None if promoted else state["best"],
                        consecutive_no_improvement=streak, stop_reason=state["stop_reason"])
            return item
