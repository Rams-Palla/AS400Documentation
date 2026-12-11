"""Compare a documentation bundle with independent source-anchored maintenance scenarios."""

import argparse
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


def document_metrics(doc):
    quality = doc["quality"]
    model = doc.get("developer_maintenance", {})
    authored = sum(any(row["section"] == "programs" for row in member["entries"])
                   for member in model.get("programs", {}).values())
    overview = {
        "sections": len(doc["sections"]),
        "eligible_members": quality["scoped_source_members"],
        "analyzed_members": quality["members_with_analysis"],
        "documented_members": quality["members_documented"],
        "documentation_coverage": quality["coverage_percent"],
        "authored_program_walkthroughs": authored,
        "executable_members": len(model.get("programs", {})),
        "business_capabilities": sum(feature.get("kind", "business") == "business" for feature in doc["features"]),
        "rules": len(doc.get("rules", {})),
        "candidate_assertions": quality["candidate_claims"],
        "retained_assertions": quality["claims"],
        "rejected_assertions": quality["rejected_claims"],
        "blocked_candidates": quality["blocking_findings"],
        "dependency_relationships": len(doc["edges"]),
        "unresolved_dependencies": quality["unresolved_dependencies"],
        "logical_relationships": len(model.get("database", {}).get("relationships", [])),
        "field_lineage_mappings": len(doc.get("field_usage", [])),
        "troubleshooting_entries": len(model.get("troubleshooting", [])),
        "individually_recorded_risks": len(doc.get("risk_register", [])),
        "risk_groups": doc.get("quality", {}).get("risk_groups"),
        "citation_percentage": quality["verified_citations_percent"],
        "validated_links": quality["validated_links"],
    }
    return {"counts": overview, "gates": quality["gates"], "renderers": quality.get("renderers"),
            "roles": quality.get("model_execution", {}).get("roles", {}), "repairs": quality.get("review_repairs")}


def evaluate(bundle, source, reference):
    with ZipFile(bundle) as manual, ZipFile(source) as original:
        doc = json.loads(manual.read("documentation.json"))
        source_matches = sha256(Path(source).read_bytes()).hexdigest() == doc["source_sha256"]
        if not source_matches:
            raise ValueError("Source export does not match the published evidence snapshot.")
        model = doc.get("developer_maintenance", {})
        names = defaultdict(list)
        for path in original.namelist():
            names[PurePosixPath(path).name.casefold()].append(path)
        runbook = {(row["path"], row["line"]) for row in model.get("reconciliation_queries", [])}
        cite = defaultdict(list)
        claims = {claim["id"]: claim for section in doc["sections"] for claim in section["claims"]}
        for row in doc["traceability"]:
            for ref in row["evidence"]:
                if ref["verification"] == "verified snapshot":
                    cite[ref["path"]].append((row["claim_id"], ref))
        results = []
        for case in reference["scenarios"]:
            checks = {}
            refs, programs, narratives, locations = [], set(), set(), set()
            for position, expected in enumerate(case["source"], 1):
                file = expected["member"]
                candidates = names.get(file.casefold(), [])
                key = f"evidence_{position}"
                checks[key] = len(candidates) == 1
                if not checks[key]:
                    continue
                path = candidates[0]
                start, end = expected["start"], expected["end"]
                lines = original.read(path).decode(expected.get("encoding", "utf-8-sig")).splitlines()
                text = "\n".join(lines[start-1:end]).casefold()
                checks[key] = 1 <= start <= end <= len(lines) and all(
                    part.casefold() in text for part in expected.get("tokens", []))
                refs.append({"path": path, "start": start, "end": end})
                program = model.get("programs", {}).get(path)
                if program:
                    programs.add(path)
                for ident, ref in cite[path]:
                    if ref["start"] <= end and start <= ref["end"]:
                        narratives.add(ident)
                    if any(loc["role"] == "direct" and loc["start"] <= end and start <= loc["end"]
                           for loc in ref.get("locations", [])):
                        locations.add(ident)
            paths = {row["path"] for row in refs}
            if case.get("codes"):
                checks["matching_result_codes"] = set(case["codes"]) <= {
                    site["code"] for site in model.get("troubleshooting", [])
                    if any(site["path"] == ref["path"] and ref["start"] <= site["result_line"] <= ref["end"]
                           for ref in refs)}
            if expected_call := case.get("callee"):
                checks["call_target"] = any(PurePosixPath(edge["resolved"]).name == expected_call
                    and edge["path"] in paths and edge["category"] in {"program invocation", "program call"}
                    for edge in doc["edges"] if edge["resolved"])
            if case.get("reconciliation"):
                checks["reconciliation_links"] = any(path in paths for path, _ in runbook)
            if required_contract := case.get("parameters"):
                checks["parameter_count"] = any(len(contract["parameters"]) == required_contract
                    for member in doc.get("maintenance", {}).get("members", []) if member["path"] in paths
                    for contract in member["contracts"])
            checks["precise_retained_evidence"] = bool(locations)
            terms = [term.casefold() for term in case.get("narrative_terms", [])]
            relevant = [claims[ident] for ident in sorted(narratives)
                        if all(term in json.dumps(claims[ident]).casefold() for term in terms)]
            checks["relevant_retained_narrative"] = bool(relevant)
            supported_rules = [claim["id"] for claim in relevant if claim["section"] == "rules"]
            source_views = {f"source/{sha256(path.encode()).hexdigest()[:24]}.html" for path in paths}
            available = set(manual.namelist())
            checks["source_navigation"] = source_views <= available if source_views else False
            checks["program_navigation"] = bool(programs) or case.get("reconciliation", False)
            checks["independent_semantic_signoff"] = None
            checks["native_runtime_validation"] = None
            passed = all(status for status in checks.values() if status is not None)
            results.append({"id": case["id"], "objective": case["objective"], "checks": checks,
                            "status": "PASS" if passed else "PARTIAL" if any(checks.values()) else "FAIL",
                            "source": refs, "matched_rules": supported_rules})
    return {"source_matches": source_matches, "application": doc["application"], "provenance": doc["provenance"],
            "method": "Targeted source and documentation checks. Independent semantic and runtime validation are separate.",
            "scenario_count": len(results), "passed": sum(row["status"] == "PASS" for row in results),
            "semantic_accuracy": "NOT VALIDATED", "native_runtime": "NOT VALIDATED", "scenarios": results,
            "documentation_metrics": document_metrics(doc)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    reference = json.loads(args.reference.read_text(encoding="utf-8"))
    result = evaluate(args.bundle, args.source, reference)
    if args.baseline:
        result["baseline"] = evaluate(args.baseline, args.source, reference)
    report = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
