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
        "feature_associations": len(doc.get("feature_associations", [])),
        "complete_program_walkthroughs": sum(row["structurally_complete"] for row in doc.get("source_coverage_ledger", [])),
        "critical_candidates": sum(row["critical_candidate"] for row in doc.get("source_coverage_ledger", [])),
        "critical_candidates_complete": sum(row["critical_candidate"] and row["structurally_complete"]
                                             for row in doc.get("source_coverage_ledger", [])),
        "troubleshooting_with_diagnostics": sum(bool(row.get("guidance", {}).get("diagnostics"))
                                                for row in model.get("troubleshooting", [])),
    }
    return {"counts": overview, "gates": quality["gates"], "renderers": quality.get("renderers"),
            "roles": quality.get("model_execution", {}).get("roles", {}), "repairs": quality.get("review_repairs"),
            "omission_recovery": quality.get("omission_recovery")}


def matches_case_claim(claim, case):
    """Only behavioral content can match a required outcome or contradiction."""
    detail = claim.get("detail") or {}
    behavior = " ".join((claim["text"], *detail.get("steps", []), *detail.get("outputs", []),
                         *detail.get("exceptions", []), *(value for row in detail.get("branches", [])
                            for value in (row.get("condition"), row.get("action"), row.get("outcome")) if value))).casefold()
    return (claim["section"] in case.get("required_sections", ["programs", "rules", "interfaces", "batch", "security", "screens"])
            and all(term.casefold() in behavior for term in case.get("narrative_terms", []))
            and all(any(term.casefold() in behavior for term in group) for group in case.get("concepts", []))
            and all(term.casefold() not in behavior for term in case.get("forbidden_terms", [])))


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
        available = set(manual.namelist())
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
            pinpointed = defaultdict(set)
            direct_by_ref = []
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
                directly_supported = set()
                for ident, ref in cite[path]:
                    if ref["start"] <= end and start <= ref["end"]:
                        narratives.add(ident)
                    exact = [loc["start"] for loc in ref.get("locations", [])
                             if loc["role"] == "direct" and start <= loc["start"] <= loc["end"] <= end]
                    if exact:
                        locations.add(ident)
                        directly_supported.add(ident)
                        pinpointed[ident].update((path, line) for line in exact)
                if expected.get("requires_semantics", True):
                    direct_by_ref.append(directly_supported)
            paths = {row["path"] for row in refs}
            if case.get("codes"):
                checks["matching_result_codes"] = set(case["codes"]) <= {
                    site["code"] for site in model.get("troubleshooting", [])
                    if any(site["path"] == ref["path"] and ref["start"] <= site["result_line"] <= ref["end"]
                           for ref in refs)}
            if expected_call := case.get("callee"):
                checks["call_target"] = any(PurePosixPath(edge["resolved"]).name == expected_call
                    and edge["category"] in {"program invocation", "program call"}
                    and any(edge["path"] == ref["path"] and ref["start"] <= edge["start"] <= ref["end"] for ref in refs)
                    for edge in doc["edges"] if edge["resolved"])
            if case.get("reconciliation"):
                checks["reconciliation_links"] = any(path in paths for path, _ in runbook)
            if required_contract := case.get("parameters"):
                checks["parameter_count"] = any(len(contract["parameters"]) == required_contract
                    for member in doc.get("maintenance", {}).get("members", []) if member["path"] in paths
                    for contract in member["contracts"])
            checks["precise_retained_evidence"] = bool(locations)
            relevant = [claims[ident] for ident in sorted(narratives)
                        if ident in locations and claims[ident].get("semantic_review") == "supported"
                        and matches_case_claim(claims[ident], case)]
            relevant_ids = {row["id"] for row in relevant}
            checks["relevant_retained_narrative"] = bool(relevant_ids)
            if direct_by_ref:
                checks["all_material_sources_linked"] = all(bool(relevant_ids & ids) for ids in direct_by_ref)
            supported_rules = [claim["id"] for claim in relevant if claim["section"] == "rules"]
            if case.get("require_rule_navigation"):
                checks["function_rule_block_navigation"] = any(row["rule"] in supported_rules and row.get("source")
                                                                 for row in doc.get("feature_associations", []))
            if case.get("require_diagnostics"):
                checks["scenario_diagnostics"] = any(set(site.get("rules", []) + site.get("programs", [])) & relevant_ids
                    and site.get("guidance", {}).get("diagnostics") and any(site["path"] == ref["path"]
                    and ref["start"] <= site["result_line"] <= ref["end"] for ref in refs)
                    for site in model.get("troubleshooting", []))
            source_views = {path: f"source/{sha256(path.encode()).hexdigest()[:24]}.html" for path in paths}
            checks["source_navigation"] = bool(source_views) and set(source_views.values()) <= available
            proposed_links = {loc for ident in relevant_ids for loc in pinpointed[ident]}
            if proposed_links and checks["source_navigation"]:
                checks["exact_source_anchors"] = all(f'id="L{line}"'.encode() in manual.read(source_views[path])
                                                      for path, line in proposed_links)
            checks["program_navigation"] = (bool(programs) and all(f'maintenance/{sha256(path.encode()).hexdigest()[:24]}.html'
                                                                     in available for path in programs)) or case.get("reconciliation", False)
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
