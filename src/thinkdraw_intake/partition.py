"""Group verified evidence and export autonomous drawing inputs for development."""

import argparse
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
import hmac
from itertools import combinations
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


DEVELOPMENT_SPLITS = ("dev_train", "dev_validation")
SPLITS = (*DEVELOPMENT_SPLITS, "holdout")
RELATION_KINDS = ("literature_family", "structure", "original_sha256", "near_duplicate")
_SHA256 = re.compile(r"[a-fA-F0-9]{64}")
_INCHI = re.compile(r"InChI=1S?/[A-Za-z0-9,.;()+*?/\-]+")


@dataclass(frozen=True)
class _Record:
    record_id: str
    literature_families: tuple[str, ...]
    original_sha256s: tuple[str, ...]
    structure_key: str | None
    candidate_structure_key: str | None
    eligible: bool
    inchi: str | None


def _identifier(value, field):
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError(f"{field} requires a nonempty, printable identifier")
    return value


def _identifiers(values, field):
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{field} requires an array of identifiers")
    return tuple(sorted({_identifier(value, field) for value in values}))


def _optional_identifier(value, field):
    return None if value in (None, "") else _identifier(value, field)


def _records_by_id(records):
    if not isinstance(records, Iterable) or isinstance(records, (str, bytes, Mapping)):
        raise ValueError("records requires an iterable of objects")
    indexed = {}
    for row in records:
        if not isinstance(row, Mapping):
            raise ValueError("each record must be an object")
        record_id = _identifier(row.get("record_id"), "record_id")
        if record_id in indexed:
            raise ValueError(f"duplicate record ID {record_id}")
        families = _identifiers(row.get("literature_families", ()), "literature_families")
        originals = _identifiers(row.get("original_sha256s", ()), "original_sha256s")
        if any(not _SHA256.fullmatch(value) for value in originals):
            raise ValueError(f"record {record_id} has an invalid original SHA-256")
        structure = _optional_identifier(row.get("structure_key"), "structure_key")
        provisional = _optional_identifier(row.get("candidate_structure_key"), "candidate_structure_key")
        inchi = _optional_identifier(row.get("inchi"), "inchi")
        eligible = row.get("eligible", False)
        if not isinstance(eligible, bool):
            raise ValueError(f"record {record_id} requires a Boolean eligible flag")
        if eligible and not (families and originals and structure and inchi and _INCHI.fullmatch(inchi)):
            raise ValueError(f"eligible record {record_id} requires verified family, original SHA-256, structure and full InChI")
        indexed[record_id] = _Record(record_id, families, tuple(sorted({s.lower() for s in originals})),
                                     structure, provisional, eligible, inchi)
    return dict(sorted(indexed.items()))


def _checked_assignments(assignments, records, field):
    if assignments is None:
        return {}
    if not isinstance(assignments, Mapping):
        raise ValueError(f"{field} requires an object of record IDs and split names")
    for record_id, split in assignments.items():
        if record_id not in records:
            raise ValueError(f"{field} references unknown record {record_id}")
        if split not in SPLITS:
            raise ValueError(f"{field} specifies an invalid split for {record_id}")
    return dict(assignments)


def _relations(records, near_duplicates, provisional):
    buckets = defaultdict(list)
    for record in records.values():
        for family in record.literature_families:
            buckets["literature_family", family].append(record.record_id)
        for original in record.original_sha256s:
            buckets["original_sha256", original].append(record.record_id)
        if record.structure_key is not None:
            buckets["structure", record.structure_key].append(record.record_id)
        if provisional and (key := record.structure_key or record.candidate_structure_key):
            buckets["candidate_structure", key].append(record.record_id)

    relations = []
    for (kind, key), members in sorted(buckets.items()):
        if len(members) < 2:
            continue
        if kind == "candidate_structure" and members == buckets.get(("structure", key)):
            continue
        relations.append({"kind": kind, "key": key, "record_ids": members})

    if not isinstance(near_duplicates, Iterable) or isinstance(near_duplicates, (str, bytes, Mapping)):
        raise ValueError("near_duplicates requires approved pairs of record IDs")
    pairs = set()
    for pair in near_duplicates:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("near_duplicates requires approved pairs of record IDs")
        left, right = (_identifier(value, "near_duplicates") for value in pair)
        if left == right or left not in records or right not in records:
            raise ValueError("a near-duplicate pair must identify two different indexed records")
        pairs.add(tuple(sorted((left, right))))
    for pair in sorted(pairs):
        relations.append({"kind": "near_duplicate", "key": None, "record_ids": list(pair)})
    return relations


def _connected_groups(records, relations):
    links = {record_id: set() for record_id in records}
    for relation in relations:
        first, *others = relation["record_ids"]
        links[first].update(others)
        for record_id in others:
            links[record_id].add(first)

    unseen = set(records)
    for seed in records:
        if seed not in unseen:
            continue
        pending, members = [seed], []
        unseen.remove(seed)
        while pending:
            record_id = pending.pop()
            members.append(record_id)
            neighbors = links[record_id] & unseen
            unseen.difference_update(neighbors)
            pending.extend(neighbors)
        yield sorted(members)


def _crossings(relations, assignments):
    counts = dict.fromkeys(RELATION_KINDS, 0)
    details = []
    for relation in relations:
        partitions = defaultdict(list)
        for record_id in relation["record_ids"]:
            if record_id in assignments:
                partitions[assignments[record_id]].append(record_id)
        split_sizes = [len(members) for members in partitions.values()]
        if len(split_sizes) > 1:
            pair_count = sum(left * right for left, right in combinations(split_sizes, 2))
            counts[relation["kind"]] += pair_count
            details.append({**relation, "splits": dict(sorted(partitions.items())), "pairs": pair_count})
    return {"pairs_by_kind": counts, "relations": details}


def build_partition(records, *, near_duplicates=(), assignments=None, frozen_assignments=None, provisional=False):
    """Build a private, deterministic grouping and partition report.

    Record IDs identify evidence records. Family IDs, original file SHA-256s,
    structure graph keys, and explicit near-duplicate pairs require review
    upstream. Eligibility likewise comes from upstream evidence review.
    Assignment maps use record IDs. A single explicit split propagates over a
    whole group. Inconsistent splits quarantine the entire group. To record a
    freeze, retain the full effective_assignments map for the next audit.

    Provisional mode includes candidate graph matches for planning and leaves
    every group unassigned. The report and all identifiers in it are private.
    """
    if not isinstance(provisional, bool):
        raise ValueError("provisional requires a Boolean value")
    indexed = _records_by_id(records)
    requested = _checked_assignments(assignments, indexed, "assignments")
    frozen = _checked_assignments(frozen_assignments, indexed, "frozen_assignments")
    if provisional and (requested or frozen):
        raise ValueError("provisional groups require empty assignment maps")

    relations = _relations(indexed, near_duplicates, provisional)
    groups, frozen_conflicts = [], []
    effective, development_rows = {}, []
    for members in _connected_groups(indexed, relations):
        group_id = sha256("\0".join(members).encode("utf-8")).hexdigest()
        requested_here = {record_id: requested[record_id] for record_id in members if record_id in requested}
        frozen_here = {record_id: frozen[record_id] for record_id in members if record_id in frozen}
        splits = set(requested_here.values()) | set(frozen_here.values())
        split = next(iter(splits)) if len(splits) == 1 else None
        status = "assigned" if split else "unassigned"
        if len(splits) > 1:
            status = "quarantined"
            if frozen_here:
                frozen_conflicts.append({"group_id": group_id, "frozen": frozen_here, "requested": requested_here})
        eligible_rows = [indexed[record_id] for record_id in members if indexed[record_id].eligible]
        groups.append({"group_id": group_id, "record_ids": members, "split": split, "status": status,
                       "eligible_count": len(eligible_rows)})
        if split:
            effective.update(dict.fromkeys(members, split))
        if split in DEVELOPMENT_SPLITS:
            development_rows.extend({"record_id": row.record_id, "split": split, "inchi": row.inchi}
                                    for row in eligible_rows)

    report = {
        "schema_version": 1,
        "mode": "provisional" if provisional else "reviewed",
        "record_count": len(indexed),
        "group_count": len(groups),
        "eligible_count": sum(group["eligible_count"] for group in groups),
        "groups": groups,
        "relations": relations,
        "assignments": requested,
        "frozen_assignments": frozen,
        "effective_assignments": effective,
        "crossings": {
            "proposed": _crossings(relations, {**frozen, **requested}),
            "frozen": _crossings(relations, frozen),
            "effective": _crossings(relations, effective),
        },
        "frozen_conflicts": frozen_conflicts,
        "development_inputs": development_rows,
    }
    report["report_sha256"] = sha256(json.dumps(report, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return report


def export_development(partition, *, split, key):
    """Return drawing inputs ordered by opaque ID using a private random key."""
    if partition["mode"] != "reviewed" or split not in DEVELOPMENT_SPLITS:
        raise ValueError("drawing input export requires a reviewed development split")
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("drawing input export requires a private key of at least 32 bytes")
    rows = []
    for row in partition["development_inputs"]:
        if row["split"] == split:
            message = b"ThinkDraw drawing ID v1\0" + row["record_id"].encode("utf-8")
            sample_id = "td-" + hmac.digest(key, message, "sha256").hex()
            rows.append({"sample_id": sample_id, "inchi": row["inchi"]})
    return sorted(rows, key=lambda row: row["sample_id"])


def _write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content.encode("utf-8"))
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("the partition manifest contains a duplicate object key")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit", help="write the private partition report as JSON")
    export = commands.add_parser("export-development", help="write opaque drawing inputs as JSONL")
    for command in (audit, export):
        command.add_argument("manifest", type=Path, help="private JSON object with records and partition options")
        command.add_argument("output", type=Path)
    export.add_argument("--split", choices=DEVELOPMENT_SPLITS, required=True)
    export.add_argument("--key-file", type=Path, required=True, help="private file with at least 32 random bytes")
    args = parser.parse_args()
    try:
        paths = [args.manifest, args.output]
        if args.command == "export-development":
            paths.append(args.key_file)
        if len(set(path.resolve() for path in paths)) != len(paths):
            raise ValueError("the manifest, output, and key file require distinct paths")
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"), object_pairs_hook=_json_object)
        if not isinstance(manifest, dict):
            raise ValueError("the partition manifest must be a JSON object")
        report = build_partition(**manifest)
        if args.command == "audit":
            content = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        else:
            drawing = export_development(report, split=args.split, key=args.key_file.read_bytes())
            content = "".join(json.dumps(row) + "\n" for row in drawing)
        _write_atomic(args.output, content)
    except (OSError, TypeError, ValueError) as error:
        parser.exit(1, f"partition: {error}\n")


if __name__ == "__main__":
    main()
