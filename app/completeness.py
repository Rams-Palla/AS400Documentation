"""Deterministic coverage accounting for independently reviewed IBM i documentation."""

from collections import defaultdict

from .discovery import PROGRAMS
from .manual import stable_id, verdicts_for


RESPONSIBILITIES = {
    "purpose": ("purpose",), "processing": ("steps",), "decisions": ("branches",),
    "outcomes": ("outputs", "exceptions", "branches"), "data effects": ("affected_data", "lineage"),
    "interfaces": ("inputs", "outputs"), "transactions": ("transitions", "steps", "branches"),
}
SIGNALS = {"logic": "decisions", "branch rule": "decisions", "interface": "interfaces", "record I/O": "data effects",
           "SQL read": "data effects", "SQL insert": "data effects", "SQL update": "data effects", "SQL delete": "data effects"}


def location_index(claims, references):
    by_path = defaultdict(list)
    for claim in claims:
        if claim["section"] not in {"programs", "rules", "batch", "interfaces"}:
            continue
        detail = claim.get("detail") or {}
        if claim.get("semantic_review") not in {None, "supported"}:
            continue
        for location in detail.get("evidence_locations", []):
            ref = references.get(location["evidence_id"])
            if (ref and location["role"] == "direct" and location["evidence_id"] in claim["evidence"]
                    and ref["start"] <= location["start"] <= location["end"] <= ref["end"]):
                by_path[ref["path"]].append((claim, location["start"], location["end"]))
    return by_path


def supported_entries(draft, review):
    verdicts = verdicts_for(review)
    blocked = {issue["claim_id"] for issue in review["issues"] if issue["severity"].casefold() == "blocking"}
    entries = [review.get("repaired_claims", {}).get(claim["id"], claim) for claim in draft["claims"]]
    entries.extend(review.get("added_claims", []))
    return [claim for claim in entries if claim["id"] not in blocked
            and verdicts.get(claim["id"], {}).get("status") == "supported"]


def coverage_ledger(discovery, sources, claims):
    references = {key: ref for key in {key for claim in claims for key in claim["evidence"]}
                  if (ref := sources.resolve(key))}
    authored = location_index(claims, references)
    signals = defaultdict(dict)
    for fact in discovery["facts"]:
        if fact["category"] not in SIGNALS:
            continue
        area = SIGNALS[fact["category"]]
        if fact["category"] == "logic":
            wording = fact["statement"].upper()
            if any(token in wording for token in ("COMMIT", "ROLLBACK")):
                area = "transactions"
            elif wording.lstrip().startswith("RETURN"):
                area = "outcomes"
        signals[fact["path"]].setdefault((fact["start"], area), fact["end"])
    incoming = defaultdict(set)
    for edge in discovery["edges"]:
        if edge["category"] in {"program call", "program invocation"} and edge.get("resolved"):
            incoming[edge["resolved"]].add(edge["path"])
    result = []
    for path in sources.index():
        if sources.paths[path]["kind"] not in PROGRAMS:
            continue
        located = authored[path]
        program = [row for row, _, _ in located if row["section"] == "programs"]
        required = {"purpose", "processing", *(area for _, area in signals[path])}
        observed = {key for row, _, _ in located for key, fields in RESPONSIBILITIES.items()
                    if any((row.get("detail") or {}).get(field) for field in fields)}
        gaps = [{"line": start, "end": end, "responsibility": area} for (start, area), end in signals[path].items()
                if not any(a <= end and start <= b and (area not in {"decisions", "outcomes"} or b - a <= 3)
                           for _, a, b in located)]
        critical = len(incoming[path]) >= 2 or {"data effects", "transactions"} <= required
        result.append({"path": path, "id": stable_id("coverage", path), "critical_candidate": critical,
                       "walkthrough_claims": list(dict.fromkeys(row["id"] for row in program)),
                       "rule_claims": list(dict.fromkeys(row["id"] for row, _, _ in located if row["section"] == "rules")),
                       "applicable_responsibilities": sorted(required), "covered_responsibilities": sorted(required & observed),
                       "missing_responsibilities": sorted(required - observed), "unresolved_locations": gaps,
                       "structurally_complete": bool(program) and not (required - observed or gaps)})
    return result
