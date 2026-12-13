"""Apply the predeclared 2A decision order to a common sample roster."""

from collections import Counter
from statistics import median

from .appearance import LAYOUT_METRICS, STYLE_METRICS
from .drawing import is_text, number


def validate_comparison(value):
    if value is None:
        return
    if not isinstance(value, dict) or value.get("aggregation") != "median_paired_delta" or value.get("tie_rule") != "retain_baseline":
        raise ValueError("comparison must declare median_paired_delta and retain_baseline")
    for name, supported in (("layout", LAYOUT_METRICS), ("style", STYLE_METRICS)):
        metric = value.get(f"{name}_metric")
        if not isinstance(metric, str) or metric not in supported:
            raise ValueError(f"unsupported or missing primary {name} metric")
    for name, accept_zero in (("min_improvement", False), ("max_regression", True)):
        field = value.get(name)
        if not isinstance(field, dict) or not all(
            number(v := field.get(metric)) and (v >= 0 if accept_zero else v > 0) for metric in ("layout", "style")
        ):
            raise ValueError(f"comparison requires valid {name} thresholds for layout and style")
    minimums = value.get("min_pairs_by_category")
    if not isinstance(minimums, dict) or not minimums or any(
        not is_text(category) or type(count) is not int or count < 1 for category, count in minimums.items()
    ):
        raise ValueError("comparison requires positive minimum pair counts by category")


def _summary(rows: list, version: str) -> dict:
    eligible = [row for row in rows if row["eligible"]]
    runs = [row["runs"][version] for row in eligible]
    passed = sum(run["status"] == "verified" for run in runs)
    reasons = Counter(run["status"] for run in runs if run["status"] != "verified")
    reasons.update(row["exclusion_reason"] for row in rows if not row["eligible"])
    phases = {}
    for phase in ("baseline", "final"):
        reviews = [run.get("appearance", {}).get(phase, {}) for run in runs]
        strict = [review.get("strict", {}) for review in reviews if "strict" in review]
        unassessable = Counter(reason for item in strict if item["status"] == "unassessable" for reason in item["reasons"])
        for review in reviews:
            for part in ("layout", "style", "pixels"):
                item = review.get(part, {})
                if item.get("status") in {"unassessable", "incompatible"}:
                    unassessable.update([item.get("reason") or f"{part}_{item['status']}"])
        phases[phase] = {
            "layout_assessable": sum(review.get("layout", {}).get("status") == "measured" for review in reviews),
            "style_assessable": sum(review.get("style", {}).get("status") == "measured" for review in reviews),
            "pixel_comparable": sum(review.get("pixels", {}).get("status") in {"match", "different"} for review in reviews),
            "fixed_conditions_assessable": sum(item["status"] in {"passed", "failed"} for item in strict),
            "fixed_pixel_compared": sum(item.get("different_pixels") is not None for item in strict),
            "fixed_pixel_consistent": sum(item["status"] == "passed" for item in strict),
            "unassessable_reasons": dict(unassessable),
        }
    return {"total": len(rows), "eligible": len(eligible), "verified_identity_and_formats": passed,
            "reported_success": sum(run.get("reported_status") == "success" for run in runs),
            "chemical_correct": sum(bool(run.get("chemical_correct")) for run in runs),
            "coverage": passed / len(eligible) if eligible else None, "reasons": dict(reasons), "appearance": phases}


def _strata(rows: list, fields: tuple) -> dict:
    result = {}
    for row in rows:
        key = tuple(row[field] for field in fields)
        result.setdefault(key, []).append(row)
    return result


def summarize(rows: list, versions: dict) -> dict:
    result = {"overall": {version: _summary(rows, version) for version in versions}}
    for key, fields in (("by_group", ("group",)), ("by_category", ("group", "category")),
                        ("by_difficulty", ("group", "category", "difficulty"))):
        result[key] = [
            {**dict(zip(fields, by)), "versions": {version: _summary(subset, version) for version in versions}}
            for by, subset in sorted(_strata(rows, fields).items())
        ]
    fixed = [row for row in rows if row["eligible"] and row["group"] == "fixed_layout"]
    result["fixed_layout"] = {}
    for version in versions:
        verdicts = Counter(row["runs"][version]["appearance"]["final"]["strict"]["status"] for row in fixed)
        if verdicts["failed"]:
            status = "failed"
        elif not verdicts["passed"]:
            status = "unassessable"
        else:
            status = "incomplete" if verdicts["unassessable"] else "passed"
        result["fixed_layout"][version] = {"status": status, "eligible": len(fixed), **dict(verdicts)}
    return result


def _measured(rows: list, version: str, phase: str, protocol: dict) -> dict:
    measured = {}
    for row in rows:
        run = row["runs"][version]
        if not row["eligible"] or run["status"] != "verified":
            continue
        appearance = run["appearance"][phase]
        scores = {key: appearance[key].get("metrics", {}).get(protocol[f"{key}_metric"]) for key in ("layout", "style")}
        measured[row["sample_id"]] = {key: value for key, value in scores.items() if value is not None}
    return measured


def _paired_scores(rows: list, phase: str, protocol: dict) -> dict:
    baseline, candidate = (_measured(rows, version, phase, protocol) for version in ("baseline", "candidate"))
    full = {"paired_ids": [], "medians": {}, "availability": {}}
    jointly = {version: {sample for sample, metrics in scores.items() if len(metrics) == 2}
               for version, scores in (("baseline", baseline), ("candidate", candidate))}
    full["paired_ids"] = sorted(jointly["baseline"] & jointly["candidate"])
    for key in ("layout", "style"):
        old = {sample for sample, metrics in baseline.items() if key in metrics}
        new = {sample for sample, metrics in candidate.items() if key in metrics}
        full["availability"][key] = {"new": sorted(new - old), "lost": sorted(old - new)}
        deltas = [candidate[sample][key] - baseline[sample][key] for sample in full["paired_ids"]]
        full["medians"][key] = median(deltas) if deltas else None
    return full


def compare_versions(rows: list, protocol: dict | None) -> dict:
    rows = [row for row in rows if row["group"] == "autonomous"]
    eligible = [row for row in rows if row["eligible"]]
    invalid = [row["sample_id"] for row in eligible if row["runs"]["candidate"]["status"] == "invalid_output"]
    if invalid:
        return {"status": "blocked", "reason": "identity_or_four_format_failure", "sample_ids": invalid}
    unresolved = [row["sample_id"] for row in eligible if row["runs"]["candidate"]["status"] == "identity_unassessable"]
    if unresolved:
        return {"status": "unassessable", "reason": "independent_identity_unavailable", "sample_ids": unresolved}
    if not eligible:
        return {"status": "unassessable", "reason": "zero_eligible_autonomous_samples"}

    partitions = [("overall", {}, eligible)]
    for fields in (("category",), ("category", "difficulty")):
        partitions.extend(("/".join(fields), dict(zip(fields, key)), subset)
                          for key, subset in sorted(_strata(eligible, fields).items()))
    coverage = []
    for level, labels, items in partitions:
        old, new = ({row["sample_id"] for row in items if row["runs"][role]["status"] == "verified"}
                    for role in ("baseline", "candidate"))
        coverage.append({"stratum": level, **labels, "eligible": len(items), "baseline": len(old), "candidate": len(new),
                         "new": sorted(new - old), "lost": sorted(old - new), "decreased": len(new) < len(old)})
    if any(group["decreased"] for group in coverage):
        return {"status": "blocked", "reason": "coverage_decreased", "coverage": coverage}
    if protocol is None:
        return {"status": "unassessable", "reason": "missing_comparison_protocol", "coverage": coverage}

    categories = _strata(eligible, ("category",))
    minimums = protocol["min_pairs_by_category"]
    results = {phase: {"overall": _paired_scores(eligible, phase, protocol), "categories": {}}
               for phase in ("baseline", "final")}
    shortages = []
    for category in sorted(set(minimums) | {key[0] for key in categories}):
        subset = categories.get((category,), [])
        required = minimums.get(category)
        for phase, result in results.items():
            scores = _paired_scores(subset, phase, protocol)
            scores["minimum_pairs"] = required
            result["categories"][category] = scores
            if phase == "final" and (required is None or len(scores["paired_ids"]) < required):
                shortages.append(category)
    report = {"coverage": coverage, "appearance": results}
    if shortages:
        return {**report, "status": "unassessable", "reason": "insufficient_eligible_pairs", "categories": shortages}
    medians = results["final"]["overall"]["medians"]
    if any(value > protocol["max_regression"][key] for key, value in medians.items()):
        return {**report, "status": "no_improvement", "reason": "appearance_regressed"}
    if any(value <= -protocol["min_improvement"][key] for key, value in medians.items()):
        return {**report, "status": "improved"}
    return {**report, "status": "no_improvement", "reason": "tie_or_change_below_threshold"}
