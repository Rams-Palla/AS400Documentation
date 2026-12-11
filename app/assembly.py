import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from .agents import SECTIONS, section_template
from .catalog import (DATABASE_KINDS, add_display_positions, declared_layouts, feature_associations, feature_index,
                      language_layouts, related_claims)
from .config import AGENT_RUNTIME, MODE, ROOT
from .completeness import coverage_ledger
from .developer import developer_index
from .discovery import DDS, PROGRAMS
from .maintenance import build_reference, compare_signatures
from .manual import (consolidate_risks, evidence_status, inventory_status, quality_gates, reconcile_edges, redact_lines, redact_record,
                     redact_text, risk_register, source_references, stable_id, verdicts_for)
from .store import digest, encode


def assemble(project, discovery, author, review, sources=None, snapshot=None, *, provenance=None, analysis=None):
    provenance = provenance or {}
    original = snapshot or sources
    files = {row["path"]: dict(row) for row in discovery["inventory"]}
    facts = {fact["id"]: fact for fact in discovery["facts"]}
    issues = redact_record(review["issues"])
    blocked = {issue["claim_id"]: issue["reason"] for issue in issues if issue["severity"].lower() == "blocking"}
    verdicts = verdicts_for(review)
    if review.get("repaired_claims") or review.get("added_claims"):
        repairs = review.get("repaired_claims", {})
        author = {**author, "claims": [*(repairs.get(c["id"], c) for c in author["claims"]),
                                        *review.get("added_claims", [])]}
    checked_lines = {}
    reviewed_sources = defaultdict(set)
    claims = []
    rejected = []
    seen_assertions = set()
    seen_semantics = set()
    gaps = list(dict.fromkeys(map(redact_text, discovery["gaps"] + author["gaps"] + review["gaps"])))
    for entry in author["claims"]:
        ident = entry["id"]
        verdict = verdicts.get(ident)
        for key in entry["evidence"]:
            if key not in facts and sources is not None and (span := sources.resolve(key)):
                facts[key] = span
        refs = [facts.get(key) for key in entry["evidence"]]
        for ref in refs:
            if ref and ref["path"] in files and entry["section"] != "inventory":
                reviewed_sources[ref["path"]].add("authored")
                if verdict:
                    reviewed_sources[ref["path"]].add("reviewed")
                if ident in review.get("repaired_claims", {}) or ident.startswith("recovered-"):
                    reviewed_sources[ref["path"]].add("repair reviewed")
        reason = blocked.get(ident)
        if verdict and verdict["status"] in {"unsupported", "contradictory"}:
            reason = redact_text(verdict["reason"]) or verdict["status"]
        if sources is not None and "verdicts" in review and not verdict and entry["section"] in {
                "overview", "architecture", "programs", "rules", "structures", "database", "dependencies", "interfaces",
                "batch", "security", "screens"}:
            reason = reason or "missing explicit review verdict"
        if verdict and verdict["status"] == "qualified" and entry.get("certainty") == "observed":
            reason = reason or "qualification required before presenting this claim as observed"
        if not refs or any(not f or f["path"] not in files or
                           not 1 <= f["start"] <= f["end"] <= files[f["path"]]["line_count"] for f in refs):
            reason = reason or "invalid source citation"
        valid_refs = []
        for ref in refs:
            if not ref or ref["path"] not in files:
                continue
            path = ref["path"]
            if original is not None and path in original.paths and path not in checked_lines:
                checked_lines[path] = len(original.lines(path))
            if original is not None and (path not in checked_lines or ref["end"] > checked_lines[path]):
                # Inventory metadata may cite a non-source export file.
                if entry["section"] != "inventory":
                    reason = reason or "source lines unavailable in the verified snapshot"
                continue
            valid_refs.append({"path": path, "line": ref["start"], "end": ref["end"], "id": ref["id"]})
        if reason:
            rejected.append({"claim_id": ident, "reason": reason, "evidence": valid_refs, "section": entry["section"]})
            continue
        clean = {**entry, "text": redact_text(entry["text"])}
        for key in ("heading", "feature", "detail"):
            if clean.get(key):
                clean[key] = redact_record(clean[key])
        clean["stable_id"] = stable_id("claim", entry["section"], clean["text"], *sorted(set(entry["evidence"])))
        detail = clean.get("detail") or {}
        # Keep distinct branches with the same prose when their precise locations or outcomes differ.
        normalized = (entry["section"], " ".join(clean["text"].casefold().rstrip(".").split()),
                      tuple(sorted(set(entry["evidence"]))), encode(detail.get("evidence_locations", [])),
                      encode(detail.get("branches", [])), encode(detail.get("transitions", [])))
        direct_places = tuple(sorted({(location["evidence_id"], location["start"], location["end"])
                                      for location in detail.get("evidence_locations", []) if location["role"] == "direct"
                                      and any(location["evidence_id"] == ref["id"] and ref["line"] <= location["start"]
                                              <= location["end"] <= ref["end"] for ref in valid_refs)}))
        structured_content = {key: value for key, value in detail.items() if value and key not in {
            "domain", "capability_type", "evidence_locations", "equivalent_feature_labels", "related_unit_headings"}}
        semantic_decision = (clean["section"], direct_places, encode(structured_content)) if (
            direct_places and structured_content.get("branches") and verdict and verdict["status"] == "supported") else None
        if normalized in seen_assertions or semantic_decision is not None and semantic_decision in seen_semantics:
            rejected.append({"claim_id": ident, "reason": "Duplicate assertion in its owning section.",
                             "evidence": valid_refs, "section": entry["section"]})
            continue
        seen_assertions.add(normalized)
        if semantic_decision is not None:
            seen_semantics.add(semantic_decision)
        clean["semantic_review"] = evidence_status(verdict, ident in blocked)
        clean["review_reason"] = redact_text(verdict["reason"]) if verdict else None
        claims.append(clean)
    traces = [{
        "claim_id": c["id"], "section": c["section"], "evidence": [
            {"id": f["id"], "path": f["path"], "start": f["start"], "end": f["end"],
                "sha256": files[f["path"]]["sha256"], "snapshot_sha256": discovery["archive_sha256"],
                "provenance": "original source span" if f["id"].startswith("S") else "deterministic source fact",
                "verification": ("verified snapshot" if f["path"] in checked_lines else "inventory range"),
                **{k: f[k] for k in ("column", "end_column") if k in f}}
            for f in (facts[key] for key in dict.fromkeys(c["evidence"]))]
    } for c in claims]
    documented = {ref["path"] for row in traces if row["section"] != "inventory" for ref in row["evidence"]}
    analyzed = set()
    for output in (analysis or {}).values():
        for item in [*output.get("claims", []), *output.get("dependencies", [])]:
            for key in item["evidence"]:
                fact = facts.get(key) or (sources.resolve(key) if sources is not None else None)
                if fact:
                    analyzed.add(fact["path"])
    analyst_findings = set(analyzed)
    analyzed.update(documented)
    comparable = {p for p, i in files.items() if i["kind"] in PROGRAMS | DDS | {"Db2 SQL", "Copybook", "Binder"}
                  and i["line_count"]}
    scoped = set(sources.index()) if sources is not None else comparable
    edges = discovery["edges"]
    if sources is not None:
        retained = {c["id"] for c in claims}
        reviewed_edges = [edge for edge in author.get("source_edges", []) if edge["claim_id"] in retained]
        edges = reconcile_edges(discovery, reviewed_edges, sources)
    if sources is not None:
        matched = {ident for edge in edges for ident in [edge.get("claim_id"), *edge.get("supporting_claims", [])] if ident}
        rejected_sql = {edge["claim_id"] for edge in reviewed_edges
                        if edge["category"] in {"SQL read", "SQL insert", "SQL update", "SQL delete"}
                        and edge["claim_id"] not in matched}
        for trace in traces:
            if trace["claim_id"] in rejected_sql:
                rejected.append({"claim_id": trace["claim_id"], "section": trace["section"],
                                 "reason": "SQL operation or target could not be verified at a cited statement.",
                                 "evidence": [{**ref, "line": ref["start"]} for ref in trace["evidence"]]})
        claims = [row for row in claims if row["id"] not in rejected_sql]
        traces = [row for row in traces if row["claim_id"] not in rejected_sql]
        documented = {ref["path"] for row in traces if row["section"] != "inventory" for ref in row["evidence"]}
    inventory_status(files, scoped, analyzed, documented, edges, original)
    layouts = []
    if original is not None:
        data_claims = related_claims(traces, {"structures", "database", "interfaces", "screens"})
        layout_ids = set()
        for path, row in original.paths.items():
            extractor = declared_layouts if row["kind"] in DDS | {"Db2 SQL"} else language_layouts
            for item in extractor(path, original.lines(path), row["kind"], row["member"]):
                item["id"] = "layout-" + digest(f'{path}:{item["line"]}'.encode())[:24]
                if item["id"] in layout_ids:
                    item["id"] = stable_id("layout", path, item["line"], item["name"])
                layout_ids.add(item["id"])
                item["related_claims"] = sorted(data_claims.get(path, ()))
                layouts.append(item)
        for item in layouts:
            add_display_positions(item)
    claim_lookup = {claim["id"]: claim for claim in claims}
    for trace in traces:
        detail = claim_lookup[trace["claim_id"]].get("detail") or {}
        for ref in trace["evidence"]:
            ref["locations"] = [location for location in detail.get("evidence_locations", [])
                                if location["evidence_id"] == ref["id"] and
                                ref["start"] <= location["start"] <= location["end"] <= ref["end"]]
            roles = {location["role"] for location in ref["locations"]}
            ref["evidence_role"] = ", ".join(sorted(roles)) if roles else (
                "declaration" if trace["section"] in {"inventory", "structures"} else "cited range")
    features = feature_index(claims)
    associations = feature_associations(features, traces, files, claims, edges)
    if any(row["name"] == "Functionality unresolved" for row in features):
        gaps.append("Some functional descriptions could not be assigned to a verified business feature.")
    coverage = round(100 * len(documented & scoped) / len(scoped), 1) if scoped else 0
    file_count = len(files)
    score = round(100 * len(claims) / len(author["claims"]), 1) if author["claims"] else 0
    summary = {"source_files": file_count, "scoped_source_members": len(scoped),
               "members_with_analysis": len(analyzed & scoped), "members_documented": len(documented & scoped),
               "coverage_percent": coverage, "coverage_measure": "Eligible members cited by retained non-inventory claims.",
               "sections": len(SECTIONS), "claims": len(claims), "verified_citations_percent": 100 if claims else 0,
               "quality_score": score, "quality_measure": "Percentage of candidate claims retained after citation and reviewer checks",
               "review_issues": len(issues), "blocking_findings": len(blocked),
               "unresolved_dependencies": sum(e["resolution"] != "export candidate" for e in edges),
               "source_kinds": discovery["counts"], "engine": MODE, "agent_runtime": AGENT_RUNTIME,
               "analysis_groups": len(discovery.get("analysis_groups", []))}
    summary.update(candidate_claims=len(author["claims"]), rejected_claims=len(rejected),
                   semantic_dispositions=dict(Counter(c["semantic_review"] for c in claims)),
                   inventory_status=dict(Counter(row["analysis_status"] for row in files.values())),
                   duplicate_exports=sum(bool(row["duplicate_of"]) for row in files.values()),
                   unique_content_hashes=len({row["sha256"] for row in files.values()}))
    verified = sum(all(ref["verification"] == "verified snapshot" or
                       row["section"] == "inventory" and original is not None
                       and digest(original.files[ref["path"]]) == ref["sha256"] for ref in row["evidence"])
                   for row in traces)
    summary["gates"] = quality_gates(len(author["claims"]), len(claims), verified, files, scoped, analyzed, provenance)
    summary["comparable_scope"] = {"eligible": len(comparable), "analyzed": len(comparable & analyzed),
                                    "documented": len(comparable & documented)}
    summary["relationship_provenance"] = dict(Counter(edge.get("provenance", "deterministic discovery") for edge in edges))
    summary["review_repairs"] = review.get("repair_metrics", {})
    summary["omission_recovery"] = review.get("omission_recovery", {})
    summary["rejected_candidate_dispositions"] = dict(Counter(
        "duplicate" if row["reason"].startswith("Duplicate assertion") else "evidence or review"
        for row in rejected))
    summary.update(functional_features=sum(row["name"] != "Functionality unresolved" for row in features),
                   record_layouts=len(layouts), declared_fields=sum(len(record["fields"]) for record in layouts))
    if sources is not None:
        summary["analysis_input"] = "original source"
        summary["analysis_groups"] = len(scoped)
        summary["claims_by_certainty"] = dict(Counter(c["certainty"] for c in claims))
    sections = []
    for section in SECTIONS:
        key = section["id"]
        selected = [c for c in claims if c["section"] == key]
        if key in {"programs", "rules"}:
            incomplete = sum(not (c.get("feature") and c.get("heading")) for c in selected)
            if incomplete:
                gaps.append(f'{incomplete} entries in {section["title"]} lack a verified feature or unit title.')
        derived = (key in {"quality", "traceability", "risks"} or key == "inventory" and file_count > 0
                   or key == "structures" and bool(layouts)
                   or key == "database" and any(row["kind"] in DATABASE_KINDS for row in layouts))
        sections.append({**section, "status": "available" if selected or derived else "insufficient evidence",
                         "evidence_state": "available" if selected or derived else (
                             "not found in supplied source" if key == "screens" and not any(
                                 row["kind"] == "Display file" for row in files.values()) else "insufficient evidence"),
                         "claims": selected, "reason": "" if selected or derived else
                         "The approved export and verified analysis do not establish this subject."})
    doc = {"schema": "1.0", "application": project["name"], "source_sha256": discovery["archive_sha256"],
            "sections": sections, "inventory": list(files.values()), "edges": edges,
            "traceability": traces, "quality": summary, "review_issues": issues, "gaps": gaps,
            "features": features, "feature_associations": associations, "record_layouts": layouts, "provenance": provenance}
    doc["data_access"], doc["field_usage"], doc["screen_formats"] = source_references(doc, original)
    if sources is not None:
        ledger = doc["source_coverage_ledger"] = coverage_ledger(discovery, sources, claims)
        program_status = {row["path"]: row for row in ledger}
        doc["member_coverage"] = [{"path": path, "kind": files[path]["kind"], "discovered": True,
                                  "analysis_scheduled": bool(analysis), "has_analysis_finding": path in analyst_findings,
                                  "authoring_candidate": "authored" in reviewed_sources[path],
                                  "reviewed": "reviewed" in reviewed_sources[path],
                                  "repair_reviewed": "repair reviewed" in reviewed_sources[path],
                                  "retained": path in documented, "completeness": program_status.get(path),
                                  "independent_validation": "not validated"} for path in sorted(scoped)]
        strict = [c for c in claims if c["section"] in {"programs", "rules"} and c["semantic_review"] == "supported"]
        direct = {row["claim_id"] for row in traces if any(loc["role"] == "direct" for ref in row["evidence"]
                  for loc in ref.get("locations", []))}
        len_direct = sum(c["id"] in direct for c in strict)
        summary["gates"]["program_rule_direct_evidence"] = {
            "status": "NOT APPLICABLE" if not strict else "PASS" if len_direct == len(strict) else "FAIL",
            "numerator": len_direct, "denominator": len(strict), "target": 1,
            "method": "Supported program or rule findings with validated direct source coordinates."}
        for key, rows in (("program_responsibilities", ledger), ("critical_candidate_responsibilities",
                            [row for row in ledger if row["critical_candidate"]])):
            covered = sum(row["structurally_complete"] for row in rows)
            summary["gates"][key] = {"status": "NOT APPLICABLE" if not rows else "PASS" if covered == len(rows) else "FAIL",
                                     "numerator": covered, "denominator": len(rows), "target": 1,
                                     "method": "Supported walkthroughs with direct evidence over source-derived responsibilities and locations."}
    doc["risk_register"] = risk_register(doc, rejected, provenance)
    doc["risk_groups"] = consolidate_risks(doc["risk_register"], features)
    summary["risk_groups"] = len(doc["risk_groups"])
    doc["rules"] = {}
    by_claim = {row["claim_id"]: row for row in traces}
    for claim in claims:
        if claim["section"] in {"programs", "rules"}:
            direct = [(ref["path"], loc["start"], loc["end"]) for ref in by_claim[claim["id"]]["evidence"]
                      for loc in ref["locations"] if loc["role"] == "direct"]
            detail = claim.get("detail") or {}
            identity = sorted(set(direct)) + (detail.get("branches") or [claim.get("heading")]) if direct else [claim["text"]]
            prefix = "rule" if claim["section"] == "rules" else "functional-block"
            ident = stable_id(prefix, *identity)
            if claim["section"] == "programs":
                claim["functional_block_id"] = ident
                continue
            claim["rule_id"] = ident
            row = doc["rules"].setdefault(ident, {"id": ident, "heading": claim.get("heading"), "claim_ids": [],
                                                  "implementations": [], "classification": (claim.get("detail") or {}).get("kind")})
            row["claim_ids"].append(claim["id"])
            row["implementations"] = sorted(set(row["implementations"]) |
                                            {ref["path"] for ref in by_claim[claim["id"]]["evidence"]})
    model = doc["developer_maintenance"] = developer_index(doc, original)
    focus = defaultdict(set)
    for site in model["troubleshooting"]:
        for ident in [*site["rules"], *site["programs"]]:
            focus[ident, site["path"]].add(site["result_line"])
    for trace in traces:
        for ref in trace["evidence"]:
            lines = focus[trace["claim_id"], ref["path"]]
            direct = {loc["start"] for loc in ref["locations"] if loc["role"] == "direct"}
            ref["precise_lines"] = sorted(direct | {line for line in lines if ref["start"] <= line <= ref["end"]})
            if not ref["locations"] and ref["precise_lines"]:
                ref["evidence_role"] = "Direct branch evidence"
    summary["gates"]["documentation_coverage"] = {
        "status": "PASS" if coverage >= 95 else "FAIL" if scoped else "NOT APPLICABLE",
        "numerator": len(documented & scoped), "denominator": len(scoped), "target": .95,
        "method": "Eligible members cited by retained non-inventory findings. Critical program coverage also requires review.",
    }
    summary["gates"]["blocking_findings"] = {
        "status": "FAIL" if blocked else "PASS", "numerator": len(blocked), "denominator": None, "target": 0,
        "method": "Candidate assertions blocked by evidence review. Independent release-defect triage is separate.",
    }
    return doc


def esc(value):
    return html.escape(str(value), quote=True)


STYLE = """
:root{font-family:system-ui;color:#19243a;background:#f1f5fa}*{box-sizing:border-box}
body{margin:0;display:grid;grid-template-columns:17rem 1fr;min-height:100vh}nav{background:#10223d;color:white;padding:1.5rem;position:sticky;top:0;height:100vh;overflow:auto}nav a{display:block;color:#dae5f6;text-decoration:none;padding:.4rem 0;font-size:.9rem}nav span{color:#73d8e1}
main{padding:2rem;min-width:0}h1{margin-bottom:.5rem}section{background:white;border:1px solid #dce5ef;border-radius:.75rem;margin:1.1rem 0;padding:1.25rem;overflow:auto}li{margin:.45rem 0}input{padding:.7rem;width:100%;max-width:32rem;border:1px solid #b6c8dc;border-radius:.5rem}table{width:100%;border-collapse:collapse;font-size:.86rem}td,th{padding:.5rem;text-align:left;border-bottom:1px solid #e5edf4}small{color:#4c5d74}code{overflow-wrap:anywhere}img{max-width:100%;max-height:40rem}a{color:#006a7d}.links{display:flex;gap:1rem;flex-wrap:wrap}.citations{display:block;color:#405771}li[hidden],tr[hidden]{display:none}@media(max-width:720px){body{display:block}nav{position:static;height:auto}nav a{display:inline-block;margin-right:.6rem}main{padding:1rem}}
"""
STYLE += """
.contents{border:1px solid #dce5ef;background:white;border-radius:.75rem;padding:1rem 1.25rem;margin:1rem 0}
.contents ul{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));padding-left:1.2rem}
.syntax-token{color:#3245a7}.syntax-comment{color:#4d6861}.maintenance ul{display:flex;gap:1rem;flex-wrap:wrap}
[hidden]{display:none!important}article{margin:1rem 0;padding:1rem;border:1px solid #dce5ef;border-radius:.5rem}
article h3,article h4{margin:0 0 .4rem}details{margin:.75rem 0}summary{cursor:pointer}pre{overflow:auto}
:target{scroll-margin:1rem}li:target,tr:target{background:#e9f5f8}a:focus-visible{outline:2px solid #006a7d}
"""
JS = """
const field = document.querySelector('#query');
field?.addEventListener('input', () => {
  const search = field.value.toLowerCase().trim();
  for (const item of document.querySelectorAll('[data-search]')) {
    const content = item.textContent + ' ' + (item.dataset.keywords ?? '');
    item.hidden = !!search && !content.toLowerCase().includes(search);
  }
  for (const details of document.querySelectorAll('details')) {
    const summary = details.querySelector('summary');
    const visibleField = details.querySelector('tr[data-search]:not([hidden])');
    details.hidden = !!search && summary.hidden && !visibleField;
    summary.hidden = false;
    if (search && visibleField) details.open = true;
  }
});
for (const panel of document.querySelectorAll('[data-limit-check]')) {
  panel.addEventListener('input', () => {
    const inputs = [...panel.querySelectorAll('input')];
    const output = panel.querySelector('output');
    if (inputs.some(input => !input.value.trim() || !Number.isFinite(input.valueAsNumber))) {
      output.textContent = 'Enter all example values.';
      return;
    }
    const values = inputs.map(input => input.valueAsNumber);
    const limit = values.pop();
    const sum = values.reduce((total, value) => total + value, 0);
    const matched = panel.dataset.limitCheck === '>' ? sum > limit : sum >= limit;
    output.textContent = `Sum ${sum}. Condition ${matched ? 'met' : 'not met'}.`;
  });
}
function clearSearch() {
  if (!field?.value) return;
  field.value = '';
  field.dispatchEvent(new Event('input'));
}

window.addEventListener('hashchange', clearSearch);
document.addEventListener('click', event => {
  const link = event.target.closest('a[href^="#"]');
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  clearSearch();
  const target = document.getElementById(link.hash.slice(1));
  const details = target?.closest('details');
  if (details) details.open = true;
});
"""


@dataclass(frozen=True)
class Link:
    href: str
    label: str

    def html(self):
        return f'<a href="{esc(self.href)}">{esc(self.label)}</a>'


def table(headers, rows, row_ids=None):
    def render_row(index, row):
        anchor = f' id="{esc(row_ids[index])}"' if row_ids is not None else ""
        cells = "".join(f"<td>{value.html() if isinstance(value, Link) else esc(value)}</td>" for value in row)
        return f"<tr data-search{anchor}>{cells}</tr>"

    return ("<table><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) +
            "</tr></thead><tbody>" + "".join(render_row(index, row) for index, row in enumerate(rows)) + "</tbody></table>")


def source_asset(path):
    return "source/" + digest(path.encode())[:24] + ".html"


def source_link(path, line, excerpts):
    if line in excerpts.get(path, {}):
        return Link(f"{source_asset(path)}#L{line}", f"{path}:{line}")
    return None


CODE_TOKEN = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|//.*|--.*|\*>.*|"
                        r"\b(?:DCL-[A-Z]+|END-[A-Z]+|IF|ELSE|ENDIF|CALL|PGM|PARM|MONMSG|"
                        r"SELECT|INSERT|UPDATE|DELETE|CREATE|TABLE|JOIN|CHAIN|READE|WRITE|"
                        r"MOVE|PERFORM|COPY|RETURN|EXEC|SQL|COMMIT|ROLLBACK)\b", re.I)


def highlighted(line):
    parts = []
    offset = 0
    for token in CODE_TOKEN.finditer(line):
        parts.append(esc(line[offset:token.start()]))
        css = "syntax-comment" if token[0].startswith(("//", "--", "*>")) else "syntax-token"
        parts.append(f'<span class="{css}">{esc(token[0])}</span>')
        offset = token.end()
    return "".join([*parts, esc(line[offset:])])


def object_page(member):
    return f'maintenance/{member["id"]}.html'


def render_source(path, lines, member, backlinks):
    symbols = {}
    for entry in member["symbols"]:
        symbols.setdefault(entry["line"], []).append(entry)

    def related(number):
        refs = [Link(f'../{object_page(member)}#{entry["id"]}', entry["name"]) for entry in symbols.get(number, ())]
        refs += [Link(f"../index.html#claim-{claim}", claim) for claim in backlinks.get(number, ())]
        return " · ".join(link.html() for link in refs)

    listing = "".join(f'<tr id="L{number}"><td><a href="#L{number}">{number}</a></td>'
                      f'<td><code style="white-space:pre">{highlighted(line)}</code></td><td>{related(number)}</td></tr>'
                      for number, line in sorted(lines.items()))
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{esc(path)}</title>'
            '<link rel="stylesheet" href="../site.css"><body><main><a href="../index.html#inventory">Inventory</a>'
            f' · {Link("../" + object_page(member), "Object reference and change impact").html()}'
            f'<h1>{esc(path)}</h1><p>Source excerpts from the archived member.</p>'
            f'<table><thead><tr><th>Line</th><th>Source</th><th>Related documentation</th></tr></thead>{listing}</table></main></body></html>')


def reference_page(title, body):
    return (f'<!doctype html><html lang="en"><meta charset="utf-8"><title>{esc(title)}</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="../site.css">'
            '<body><main><p class="links"><a href="../index.html">Documentation</a>'
            '<a href="index.html">Object and symbol reference</a><a href="interfaces.html">Interface contracts</a>'
            '<a href="operations.html">Operations guide</a></p>'
            f'<h1>{esc(title)}</h1>{body}</main></body></html>')


def program_walkthrough(path, model, scenarios, sections, claim_titles, source, member_link):
    program = model["programs"].get(path)
    if not program:
        return ""
    entries = table(["Evidence", "Area", "Behavior"], (
        [source(path, item["line"]), sections[item["section"]],
         Link(f'../index.html#claim-{item["id"]}', claim_titles[item["id"]])] for item in program["entries"]))
    calls = table(["Call", "Target", "Condition at call site", "Evidence"], (
                  [edge["target"], member_link(edge["resolved"]), edge.get("condition") or "See surrounding flow",
                  source(path, edge["start"])] for edge in program["calls"]))
    data = table(["Operation", "Object", "Evidence"], ([row["operation"], row["target"], source(path, row["line"])]
                 for row in program["data"]))
    sites = table(["Operation", "Evidence"], ([row["operation"], source(path, row["line"])]
                  for row in program["transaction_sites"]))
    counters = ""
    if program.get("counter_sites"):
        counters = '<h3>Counter updates</h3>' + table(["Counter", "Increment", "Condition on the same line", "Source"], (
            [row["name"], row["amount"], row["condition"] or "See surrounding control flow", source(path, row["line"])]
            for row in program["counter_sites"]))
    outcomes = [Link(f'troubleshooting.html#{ident}', scenarios[ident]["code"]).html() for ident in program["outcomes"]]
    narrative = entries if program["entries"] else '<p>No authored walkthrough is available for this member.</p>'
    if coverage := program.get("coverage"):
        missing = coverage["missing_responsibilities"]
        state = "Source-derived checks passed" if coverage["structurally_complete"] else "Coverage review has open items"
        unresolved = table(["Responsibility", "Source"], ([row["responsibility"], source(path, row["line"])]
                           for row in coverage["unresolved_locations"]))
        narrative += (f'<details><summary>{esc(state)}</summary><p>{esc(", ".join(missing))}</p>'
                      f'{unresolved}</details>')
    codes = " · ".join(outcomes) or "No literal branch outcomes extracted."
    return (f'<h2>Program walkthrough</h2>{narrative}<h3>Calls and data effects</h3>{calls}{data}'
            f'<h3>Transaction sites</h3>{sites}{counters}<h3>Observed result codes</h3><p>{codes}</p>')


def render_scenarios(model, claim_titles, source, member_link):
    scenarios = []
    for site in model["troubleshooting"]:
        path, line = site["path"], site["line"]
        program = model["programs"][path]
        related = "".join("<li>" + Link(f"../index.html#claim-{ident}", claim_titles[ident]).html() + "</li>"
                          for ident in [*site["rules"], *site["programs"]])
        note_links = " · ".join(Link(f"../index.html#claim-{ident}", claim_titles[ident]).html()
                                for ident in site.get("related_notes", []))
        notes_html = f"<p>Operational notes for this result {note_links}</p>" if note_links else ""
        callers = table(["Caller", "Call site"], ([member_link(row["path"]), source(row["path"], row["start"])]
                        for row in program["callers"]))
        effects = table(["Operation", "Object", "Source"], ([row["operation"], row["target"], source(path, row["line"])]
                        for row in program["data"]))
        site_link = source(path, line)
        site_html = site_link.html() if isinstance(site_link, Link) else esc(site_link)
        guidance = ""
        for key, label in (("diagnostics", "Diagnostic checks"), ("recovery", "Recovery considerations"),
                           ("maintenance_impact", "Maintenance impact")):
            if items := site.get("guidance", {}).get(key):
                listed = "".join(f"<li>{esc(item)}</li>" for item in items)
                guidance += f"<h3>{label}</h3><ul>{listed}</ul>"
        if not guidance:
            guidance = "<p>Case-specific diagnostics or recovery require source or operations confirmation.</p>"
        calculator = ""
        if check := site["calculator"]:
            names = [*check["inputs"], check["limit"]]
            fields = "".join(f'<label>{esc(name)} <input type="number" step="any" inputmode="decimal"></label> '
                             for name in names)
            calculator = (f'<details><summary>Illustrative calculation</summary>'
                          '<p>Use example values to evaluate this one condition.</p>'
                          f'<div data-limit-check="{esc(check["operator"])}">{fields}'
                          '<output aria-live="polite"></output></div></details>')
        scenarios.append(f'<article id="{site["id"]}" data-search><h2>{esc(site["code"])}</h2>'
                         f'<p>{esc(", ".join(site["features"]) or "Business function requires confirmation")}</p>'
                         f'<p>Source behavior {esc(site.get("disposition", "branch"))}</p>'
                         f'<p>Condition <code>{esc(site["condition"])}</code></p>'
                         f'<p>{member_link(path).html()} · {site_html}</p>'
                         f'<h3>Evidence-linked rules and program explanations</h3><ul>{related}</ul>{notes_html}'
                         f'<h3>Source-resolved callers</h3>{callers}<h3>Data access in this member</h3>{effects}'
                         + guidance + calculator + '</article>')
    return "".join(scenarios) or "<p>No literal branch results found in the supplied sources.</p>"


def render_maintenance(members, runbook, excerpts, sections, interface_findings, provenance, model, claim_titles):
    def source(path, line):
        return Link(f"../{source_asset(path)}#L{line}", f"{path}:{line}") if line in excerpts.get(path, {}) else line

    def member_link(path):
        return Link(f'{members[path]["id"]}.html', path) if path in members else "Unresolved"

    def search(body):
        return ('<label for="query">Find a library, member or symbol</label><br>'
                '<input id="query" type="search">' + body + '<script src="../search.js" defer></script>')

    assets = {}
    scenarios = {site["id"]: site for site in model["troubleshooting"]}
    objects = table(["Library", "Object or member", "Kind", "Source file"],
                    ([row["library"] or "Unspecified", member_link(path), row["kind"], row["source_file"]]
                     for path, row in sorted(members.items())))
    symbols = table(["Symbol", "Kind", "Object or member", "Definition"],
                    ([Link(f'{row["id"]}.html#{symbol["id"]}', symbol["name"]), symbol["kind"], member_link(path),
                      source(path, symbol["line"])]
                     for path, row in sorted(members.items()) for symbol in row["symbols"]))
    assets["maintenance/index.html"] = reference_page("Object and symbol reference", search(
        '<h2>Objects and members</h2>' + objects + '<h2>Source declarations</h2>' + symbols))
    contract_index = []
    data_interfaces = []
    for path, member in members.items():
        declarations = table(["Name", "Kind", "Definition"],
                             ([entry["name"], entry["kind"], source(path, entry["line"])] for entry in member["symbols"]),
                             [entry["id"] for entry in member["symbols"]])
        interfaces = []
        for contract in member["contracts"]:
            anchor = "contract-" + contract["symbol"]
            contract_index.append([Link(f'{member["id"]}.html#{anchor}', contract["name"]), contract["kind"], member_link(path)])
            params = table(["Parameter", "Declared type and length", "Passing", "Direction", "Declaration"],
                           ([p["name"], p["type"] or "Unresolved", p["passing"] or "Unresolved",
                             p["direction"] or p.get("direction_evidence") or "Unresolved", source(p.get("declaration_path", path),
                                                                    p.get("declaration_line", p["line"]))]
                            for p in contract["parameters"]))
            result = esc(contract["returns"] or "Unspecified")
            interfaces.append(f'<h3 id="{anchor}">{esc(contract["name"])} · {esc(contract["kind"])}</h3>'
                              f'<p>Return declaration: {result}. Consult linked analysis for status and error behavior.</p>{params}')
        for edge in member["outgoing"]:
            if edge["type"] in {"file declaration", "record I/O", "SQL read", "SQL insert", "SQL update",
                                "SQL delete", "interface"}:
                data_interfaces.append([member_link(path), edge["type"], edge["target"],
                                        member_link(edge["to"]), source(path, edge["line"])])
        incoming = table(["Dependent member", "Relationship", "Source", "Resolution"],
                         ([member_link(edge["from"]), edge["type"], source(edge["from"], edge["line"]), edge["resolution"]]
                          for edge in member["incoming"]))
        outgoing = table(["Target", "Relationship", "Target as written", "Source", "Resolution"],
                         ([member_link(edge["to"]), edge["type"], edge["target"], source(path, edge["line"]), edge["resolution"]]
                          for edge in member["outgoing"]))
        impact = "".join(f'<li>{member_link(affected).html()}</li>' for affected in member["impact"])
        jobs = "".join(f'<li>{member_link(job).html()}</li>' for job in member["jobs"])
        features = " · ".join(Link(f'../index.html#{feature["section"]}-{feature["id"]}', feature["name"]).html()
                              for feature in member["features"]) or "Unresolved"
        related_sections = dict.fromkeys(row["section"] for row in member["claims"] if row["section"] != "inventory")
        analysis = " · ".join(Link(f"../index.html#{key}", sections[key]).html() for key in related_sections)
        claims = "".join(f'<li>{Link(f"../index.html#claim-{row["id"]}", row["id"]).html()} '
                         f'{esc(sections[row["section"]])}</li>' for row in member["claims"] if row["section"] != "inventory")
        layouts = " · ".join(Link(f"../index.html#structures-{ident}", "Record layout").html() for ident in member["layouts"])
        source_page = Link(f"../{source_asset(path)}", "Source excerpts").html() if excerpts.get(path) else ""
        imported = " · ".join(Link(f'{members[row["path"]]["id"]}.html#contract-{row["symbol"]}', row["name"]).html()
                              for row in member.get("included_contracts", []))
        walkthrough = program_walkthrough(path, model, scenarios, sections, claim_titles, source, member_link)
        body = (f'<p>{esc(member["kind"])} · {esc(member["library"] or "Library unspecified")}</p>'
                f'<p class="links">{source_page} {layouts} {analysis}</p>{walkthrough}'
                f'<h2>Declarations</h2>{declarations}<h2>Interface contracts</h2>{"".join(interfaces) or "<p>No signature identified.</p>"}'
                f'<p>Included interface declarations {imported}</p>'
                f'<h2>Change impact</h2><p>Export-resolved relationships. The lists show potential consumers. Confirm runtime bindings before changing production.</p>'
                f'<h3>Who uses this</h3>{incoming}<h3>What it uses</h3>{outgoing}'
                f'<h3>Transitive dependents</h3><ul>{impact}</ul><h3>Job and batch candidates</h3><ul>{jobs}</ul>'
                f'<p>Related business functionality: {features}.</p><h3>Related documentation</h3><ul>{claims}</ul>')
        assets[object_page(member)] = reference_page(path, body)
    assets["maintenance/troubleshooting.html"] = reference_page("Troubleshoot by symptom or result code",
        search(render_scenarios(model, claim_titles, source, member_link)))
    assets["maintenance/interfaces.html"] = reference_page("Interface contracts", search(
        '<p>Source-declared RPG, CL, and COBOL signatures. File, message, and integration relationships appear on each object page.</p>'
        + table(["Entry point", "Contract type", "Object or member"], contract_index)
        + '<h2>File and data access</h2>'
        + table(["Using member", "Access", "Declared target", "Export match", "Source"], data_interfaces)
        + '<h2>Message handling</h2>'
        + table(["Member", "Directive", "Message IDs", "Source"],
                ([member_link(row["path"]), row["operation"], ", ".join(row["messages"]), source(row["path"], row["line"])]
                 for row in runbook if row["area"] == "Messages and error handling"))
        + '<h2>Signature findings</h2><p>Recognized CL and RPG calls compared by argument count. Native compatibility requires runtime verification.</p>'
        + table(["Caller", "Call site", "Callee declaration", "Arguments supplied", "Parameters declared", "Status"],
                ([member_link(row["caller"]), source(row["caller"], row["line"]),
                  source(row["callee"], row["declaration_line"]), row["supplied"], row["declared"], row["status"]]
                 for row in interface_findings))
        + '<p><a href="../index.html#interfaces">Integration findings and evidence</a></p>'))
    operations = table(["Area", "Directive", "Message IDs", "Source"],
                       ([row["area"], row["operation"], ", ".join(row["messages"]), source(row["path"], row["line"])]
                        for row in runbook))
    assets["maintenance/operations.html"] = reference_page("IBM i build, run, and troubleshooting guide",
        '<h2>Build and deployment</h2><p>Check the build statements and member dependencies below. Confirm library lists, '
        'compile order and target configuration before execution.</p>'
        '<h2>Batch and recovery</h2><p>Review job submission, overrides, message handlers and commit statements. '
        'Confirm job log locations and restart procedures with the operator when the export is silent.</p>'
        '<h2>Error and exception catalogue</h2>' + table(["Message IDs", "Handler", "Source"],
            ([", ".join(row["messages"]) or "Unspecified", row["operation"], source(row["path"], row["line"])]
             for row in runbook if row["area"] == "Messages and error handling")) +
        '<h2>Maintenance walkthroughs</h2><ol>'
        '<li>For a parameter change, compare the declaration and call sites in Interface contracts, then inspect callers.</li>'
        '<li>For a failed job, look up its message ID and inspect ordered directives for commitment control, then check the approved runbook.</li>'
        '<li>For a shared field or copybook change, identify qualified uses and review transitive dependents before selecting regression tests.</li></ol>'
        '<h2>Glossary</h2><dl><dt>DDS</dt><dd>Data Description Specifications</dd>'
        '<dt>PF / LF</dt><dd>Physical file / logical file</dd><dt>CCSID</dt><dd>Coded character set identifier</dd>'
        '<dt>SME</dt><dd>Subject matter expert</dd></dl>'
        '<h2>Revision</h2>' + table(["Run", "Revision", "Source", "SME status at assembly"],
            [[provenance.get("run_id"), provenance.get("revision"), provenance.get("source_name"), provenance.get("sme_status")]]) +
        '<h2>Source-backed operational reference</h2>' + operations
        + '<h2>Procedures from supplied operational notes</h2>'
        + table(["Source", "Instruction"], ([source(row["path"], row["line"]), row["instruction"]]
                                          for row in model["operations_notes"]))
        + '<h2>Supplied reconciliation queries</h2>'
        + table(["Export member", "SELECT source"], ([member_link(row["path"]), source(row["path"], row["line"])]
                                                   for row in model["reconciliation_queries"]))
        + '<h2>Recovery decision guide</h2>' + table(["Situation", "Checks before recovery"], [
            ("Rejected input or duplicate request", "Inspect recorded status and any receipt. Check the supplied procedure for corrections and identifier reuse."),
            ("Business validation or version conflict", "Trace the result code, verify current state and resolve the failed precondition before resubmission."),
            ("Fatal SQL failure or interruption", "Check the IBM i job log, exception path, last committed checkpoint, and outstanding work before restarting."),
            ("Missing output or inconsistent totals", "Compare source and target records using the approved reconciliation procedure. Check job and spool output."),
        ]) + '<p><a href="troubleshooting.html">Browse application result codes</a></p>')
    return {name: data.encode() for name, data in assets.items()}


def render_page(doc, doxygen, graph_names):
    traces = {row["claim_id"]: row["evidence"] for row in doc["traceability"]}
    links = [Link(f'#{s["id"]}', s["title"]).html() for s in doc["sections"]]
    contents = "".join(f"<li>{link}</li>" for link in links)
    members = {row["path"]: "member-" + digest(row["path"].encode())[:24] for row in doc["inventory"]}
    related = {}
    for trace in doc["traceability"]:
        if trace["section"] == "inventory":
            continue
        for ref in trace["evidence"]:
            linked = related.setdefault(ref["path"], {})
            if trace["section"] not in linked:
                linked[trace["section"]] = trace["claim_id"]
    titles = {s["id"]: s["title"] for s in doc["sections"]}
    claim_title = {row["id"]: row.get("heading") or titles[row["section"]]
                   for section in doc["sections"] for row in section["claims"]}
    excerpts = doc.get("_excerpts", {})
    associations = doc.get("feature_associations", [])
    model = doc.get("developer_maintenance", {})
    by_claim = {}
    feature_names = {ident: row["name"] for row in doc["features"] for ident in row["units"] + row["rules"]}
    for association in associations:
        program, rule = association["program"], association["rule"]
        by_claim.setdefault(program, []).append((rule, association["source"]))
        by_claim.setdefault(rule, []).append((program, association["source"]))

    def shared_source(ref):
        start, end = ref["start"], ref["end"]
        label = f'{ref["path"]}:{start}–{end}' if start != end else f'{ref["path"]}:{start}'
        link = source_link(ref["path"], start, excerpts)
        return Link(link.href, label) if link else label

    def member_link(path):
        return Link("#" + members[path], path) if path in members else path

    def related_link(path):
        match = next(iter(related.get(path, {}).items()), None)
        return Link(f"#claim-{match[1]}", titles[match[0]]) if match else ""

    rendered_rules = set()

    def claim_html(claim, paragraph=False):
        claim_id = claim["id"]
        refs = traces[claim_id]
        evidence = " · ".join(Link(f'#trace-{claim_id}-{ref["id"]}',
                                   f'{ref["path"]}:{ref["start"]}–{ref["end"]} ({ref["id"]})').html()
                               for ref in refs)
        source = [source_link(path, line, excerpts) for path, line in dict.fromkeys(
            (ref["path"], line) for ref in refs for line in ref.get("precise_lines") or [ref["start"]])]
        implementations = " · ".join(link.html() for link in source if link)
        certainty = claim.get("certainty")
        qualifier = f'<small>{esc(certainty.capitalize())}.</small> ' if certainty in {"inferred", "unresolved"} else ""
        citation = f'<small class="citations">{implementations}</small><small class="citations">{evidence}</small>'
        if paragraph:
            title = f'<h4>{esc(claim["heading"])}</h4>' if claim.get("heading") else ""
            detail = claim.get("detail") or {}
            context = []
            for label, key in (("Classification", "kind"), ("Sub-function", "subfunction"), ("Purpose", "purpose"),
                               ("Trigger", "trigger"), ("Preconditions", "preconditions"), ("Inputs", "inputs"),
                               ("Steps", "steps"), ("Outputs", "outputs"), ("Exceptions", "exceptions"),
                               ("Affected data", "affected_data"), ("Limitations", "limitations")):
                value = detail.get(key)
                if value:
                    context.append((label, " → ".join(value) if isinstance(value, list) else value))
            branches = detail.get("branches", [])
            decision = table(["Condition", "Action", "Outcome"],
                             ([row["condition"], row["action"], row.get("outcome") or "Unresolved"] for row in branches)) if branches else ""
            details = f'<details><summary data-search>Implementation details</summary>{table(["Item", "Description"], context)}{decision}</details>' if context else ""
            rule_id = claim.get("rule_id")
            if rule_id and rule_id not in rendered_rules:
                rendered_rules.add(rule_id)
                title += f'<small id="{esc(rule_id)}">{esc(rule_id)}</small>'
            verdict = claim.get("semantic_review", "not validated")
            reason = f' {esc(claim.get("review_reason") or "")}' if verdict == "qualified" else ""
            status = f'<small>Source review: {esc(verdict)}.{reason}</small>'
            cross_refs = ""
            if claim_id in by_claim:
                rows = []
                for counterpart, shared in by_claim[claim_id]:
                    entry = Link(f"#claim-{counterpart}", claim_title[counterpart]).html()
                    evidence_links = [shared_source(ref) for ref in shared]
                    evidence_html = " · ".join(link.html() if isinstance(link, Link) else esc(link)
                                               for link in evidence_links)
                    rows.append(f'<li>{entry} <small>{evidence_html}</small></li>')
                label = "Related programs" if claim["section"] == "rules" else "Related business rules"
                cross_refs = f'<h5>{label}</h5><ul>{"".join(rows)}</ul>'
            return (f'<article id="claim-{esc(claim_id)}" data-search data-keywords="{esc(claim.get("feature") or "")}">{title}'
                    f'<p>{qualifier}{esc(claim["text"])}</p>{details}{status}{citation}{cross_refs}</article>')
        return f'<li id="claim-{esc(claim_id)}" data-search>{qualifier}{esc(claim["text"])}{citation}</li>'

    def feature_groups(key, claims):
        opposite = "programs" if key == "rules" else "rules"
        current = "rules" if key == "rules" else "units"
        related = "units" if key == "rules" else "rules"
        features = [row for row in doc["features"] if row[current]]
        index = "".join(f'<li data-search>{Link("#" + key + "-" + feature["id"], feature["name"]).html()}</li>'
                        for feature in features)
        groups = []
        for feature in features:
            cross = (Link(f'#{opposite}-{feature["id"]}', titles[opposite]).html() if feature[related] else "")
            by_function = {}
            for claim_id in feature[current]:
                claim = claims[claim_id]
                subfunction = (claim.get("detail") or {}).get("subfunction") or "Sub-function unclassified"
                by_function.setdefault(subfunction, []).append(claim)
            cards = "".join(f'<h4>{esc(name)}</h4>' + "".join(claim_html(claim, paragraph=True) for claim in group)
                            for name, group in by_function.items())
            groups.append(f'<div id="{key}-{feature["id"]}"><h3>{esc(feature["name"])}</h3>{cross}{cards}</div>')
        return (f'<h3>Business functionality index</h3><ul>{index}</ul>' + "".join(groups)) if features else ""

    def layout_details(key):
        layouts = [row for row in doc["record_layouts"] if key == "structures" or row["kind"] in DATABASE_KINDS]
        result = []
        for item in layouts:
            linked = source_link(item["path"], item["line"], excerpts) or member_link(item["path"])
            location = linked.html() if isinstance(linked, Link) else esc(linked)
            fields = table(["Field", "Native type", "Declared size", "Scale", "Position", "Attributes or inheritance", "Source"],
                           ([col["name"], col["type"] or "Unresolved", col["size"] or "—", col["scale"] or "—",
                             "–".join(map(str, col.get("character_positions") or col.get("position") or [])) or "—",
                             col.get("attributes") or col.get("inherited_from") or col.get("direction") or "Unspecified",
                             source_link(item["path"], col["line"], excerpts) or col["line"]]
                            for col in item["fields"])) if item["fields"] else (
                                "<p>No local field declarations. Check the base file or external record definition.</p>")
            keys = ", ".join(esc(f'{row["name"]} ({row.get("kind", "declared")})') for row in item["keys"])
            references = ", ".join(esc(row["target"]) for row in item["references"])
            context = " · ".join(Link("#claim-" + ident, claim_title[ident]).html() for ident in item["related_claims"])
            anchor = f'{key}-{item["id"]}'
            result.append(f'<details id="{anchor}"><summary data-search>{esc(item["name"])} · {esc(item.get("object_kind", item["kind"]))} · '
                          f'{esc(item["path"])}</summary><p>{location} {esc(item.get("definition") or "")}</p>{fields}'
                          f'<p>Declared keys and access paths {keys or "—"}</p>'
                          f'<p>Declared references {references or "—"}</p><p>{context}</p></details>')
        return ("<h3>Declared record layouts</h3>" + "".join(result)) if result else ""

    def relationship_table(key):
        graph = doc.get("relationship_views", {}).get(key, {})
        nodes = {row["id"]: row for row in graph.get("nodes", [])}
        connections = graph.get("connections", [])
        if not connections:
            return ""
        def node_link(node):
            if node.get("layout"):
                return Link('#structures-' + node["layout"], node["member"])
            return member_link(node["path"])

        unresolved = graph["unresolved"]
        unresolved_rows = (table(["Declaration", "Target", "Export matches"],
                                 ([source_link(row["path"], row["line"], excerpts) or member_link(row["path"]),
                                   row["target"], row["matches"]] for row in unresolved)) if unresolved else "")
        return ("<h3>Directed relationships</h3>" + table(["From", "Relationship", "To", "Supporting references"],
                ([node_link(nodes[edge["source"]]), edge["type"], node_link(nodes[edge["target"]]),
                  source_link(edge["evidence"][0]["path"], edge["evidence"][0]["line"], excerpts)
                  or len(edge["evidence"])] for edge in connections)) + unresolved_rows)

    sections = []
    for section in doc["sections"]:
        key = section["id"]
        claims = [claim_html(claim) for claim in section["claims"]]
        body = "<ul>" + "".join(claims) + "</ul>" if claims else ""
        if key == "overview":
            capabilities = [feature for feature in doc["features"] if feature["name"] != "Functionality unresolved"
                            and feature.get("kind", "business") == "business"]
            body += '<h3>Business capabilities</h3>' + table(["Capability", "Programs", "Rules"], (
                [feature["name"], Link(f'#programs-{feature["id"]}', len(feature["units"])) if feature["units"] else "Unresolved",
                 Link(f'#rules-{feature["id"]}', len(feature["rules"])) if feature["rules"] else "Unresolved"]
                for feature in capabilities))
            body += ('<h3 id="business-function-source">Troubleshoot by business function</h3>'
                     '<p><a href="maintenance/troubleshooting.html">Troubleshoot by symptom or result code</a></p>')
            lifecycles = []
            for lifecycle in model.get("lifecycle_views", []):
                blocks = [block for block in lifecycle["blocks"] if block["steps"] or block["branches"] or block.get("transitions")]
                if not blocks:
                    continue
                lifecycles.append(f'<details><summary data-search>{esc(lifecycle["name"])}</summary>'
                                  + table(["Functional block", "Processing", "Decisions and state transitions"], (
                                      [Link(f'#claim-{block["claim_id"]}', claim_title[block["claim_id"]]),
                                       " → ".join(block["steps"]),
                                       " · ".join(f'{branch["condition"]}: {branch["action"]}'
                                                  + (f' → {branch["outcome"]}' if branch.get("outcome") else "")
                                                  for branch in [*block["branches"], *block.get("transitions", [])])]
                                      for block in blocks)) + '</details>')
            if lifecycles:
                body += '<h3>Business lifecycle and processing blocks</h3>' + "".join(lifecycles)
            if "_maintenance" in doc:
                capability_details = []
                for row in model.get("capabilities", []):
                    if not row["programs"] or row["name"] == "Functionality unresolved":
                        continue
                    linked_programs = " · ".join(Link(object_page(doc["_maintenance"][path]), path).html()
                                                 for path in row["programs"])
                    linked_data = " · ".join(member_link(path).html() for path in row["data"] if path in members)
                    capability_details.append(f'<details><summary data-search>{esc(row["name"])}</summary>'
                                              f'<p>Programs {linked_programs}</p>'
                                              f'<p>Data accessed by these programs {linked_data or "No resolved object"}</p></details>')
                if capability_details:
                    body += '<h3>Capability maintenance reference</h3>' + "".join(capability_details)
            if associations:
                body += ('<p>These relationships have reviewed functional context and matching direct evidence.</p>'
                         + table(["Business function", "Rule", "Program", "Shared source"], (
                             [feature_names[row["rule"]], Link(f'#claim-{row["rule"]}', claim_title[row["rule"]]),
                              Link(f'#claim-{row["program"]}', claim_title[row["program"]]), shared_source(row["source"][0])]
                             for row in associations)))
            body += '<p>Production scope, deployment topology, and runtime capabilities require SME confirmation.</p>'
        if key in {"programs", "rules"}:
            body = feature_groups(key, {claim["id"]: claim for claim in section["claims"]})
        if key == "programs" and "_maintenance" in doc:
            body = "<h3>Program walkthroughs</h3>" + table(["Program", "Documented processing entries"], (
                [Link(object_page(doc["_maintenance"][path]), path), len(program["entries"])]
                for path, program in model.get("programs", {}).items())) + body
        if key == "structures":
            body = layout_details(key) + body
        if key == "structures":
            body += '<h3>Field usage and lineage</h3>' + table(["Field", "Declaration", "Source operation", "Flow", "Inputs", "Destination"],
                ([row["field"], source_link(row["origin"], row["declaration_line"], excerpts) or row["origin"],
                  source_link(row["program"], row["line"], excerpts) or row["program"],
                  row["flow"], ", ".join(row.get("input_variables", [])), row["destination"] or "Unresolved"]
                 for row in doc.get("field_usage", [])))
            chains = [row for row in section["claims"] if (row.get("detail") or {}).get("lineage")]
            if chains:
                body += '<h3>Reviewed transformation chains</h3>' + table(["Finding", "Observed flow"], (
                    [Link(f'#claim-{row["id"]}', claim_title[row["id"]]), " → ".join(row["detail"]["lineage"])] for row in chains))
        if key == "database":
            er = model.get("database", {"entities": [], "relationships": []})
            entities = {row["id"]: row for row in er["entities"]}
            body = ('<h3>Logical entities and keys</h3>'
                    + table(["Entity", "Record format", "Keys", "Declared DDS unique access path"], (
                        [Link(f'#structures-{row["id"]}', row["label"]), row["format"],
                         ", ".join(key["name"] for key in row["keys"]),
                         source_link(row["path"], row["unique_access_path_line"], excerpts)
                         if row["unique_access_path_line"] else "Unspecified"] for row in entities.values()))
                    + '<h3>Logical relationships</h3>'
                    + ('<p><a href="logical-data.svg">Open logical data model</a></p>' if "logical-data" in graph_names else "")
                    + table(["Entity", "Fields", "Related entity", "Fields", "Basis", "Cardinality", "Source"], (
                        [entities[row["source"]]["label"], row["fields"] or "Unresolved", entities[row["target"]]["label"],
                         row["target_fields"] or "Unresolved", row["type"], row["cardinality"],
                         source_link(row["evidence"][0]["path"], row["evidence"][0]["line"], excerpts)
                         or row["evidence"][0]["line"]] for row in er["relationships"])) + body)
            if predicates := er.get("composite_predicates", []):
                body += '<h3>Composite predicates</h3>' + table(["Participants", "Conjunctive evidence", "Basis"], (
                    [", ".join(entities[ident]["label"] for ident in item["entities"]),
                     " AND ".join(f'{entities[row["source"]]["label"]}.{row["field"]} = '
                                  f'{entities[row["target"]]["label"]}.{row["target_field"]}'
                                  for row in item["comparisons"]), item["basis"]] for item in predicates))
            body += '<h3>Program-to-data access (CRUD)</h3><p>Operations and targets are source observations. Unresolved targets and runtime bindings require confirmation.</p>'
            body += table(["Member", "Named target", "Export match", "Operation", "Source", "Basis"], (
                [member_link(row["program"]), row["target"], member_link(row["target_path"]) if row["target_path"] else "Unresolved",
                 row["operation"], source_link(row["program"], row["line"], excerpts) or row["line"], row["certainty"]]
                for row in doc.get("data_access", []) if row["operation"] not in {"display", "position"}))
        if key in {"database", "batch"}:
            body += relationship_table(key)
        if key == "architecture":
            body += '<h3>Component and workflow views</h3>'
            if "component-boundaries" in graph_names:
                body += '<figure><img src="component-boundaries.svg" alt="Source-observed component relationships by type"></figure>'
            body += table(["View", "Purpose"], [
                [Link("#programs", "Program processing"), "Executable components and call paths"],
                [Link("#screens", "Interactive processing"), "5250 records and display operations"],
                [Link("#batch", "Batch processing"), "Job submission, call order and recovery"],
                [Link("#database", "Data"), "Logical entities, access paths and CRUD"],
                [Link("#interfaces", "Integration"), "Inbound, outbound and callable contracts"],
                [Link("#dependencies", "Change impact"), "Detailed directed dependency views"],
            ])
        if key == "inventory":
            builds = defaultdict(set)
            for row in model.get("runtime_settings", []):
                if row["source_path"]:
                    builds[row["source_path"]].add("/".join(filter(None, [row["library"], row["object"]])))
            body = table(["Member", "Kind", "Source path", "Related behavior", "Intended build target", "In / out", "Analysis"],
                         ([Link(object_page(doc["_maintenance"][i["path"]]), i["member"]) if "_maintenance" in doc else i["member"],
                           i["kind"], i["path"], related_link(i["path"]),
                           ", ".join(sorted(builds[i["path"]])) or "Unspecified or ambiguous",
                           f'{i.get("incoming_dependencies", 0)} / {i.get("outgoing_dependencies", 0)}',
                           i.get("analysis_status", "Unknown")] for i in doc["inventory"]), list(members.values())) + body
            body += '<details><summary>Export metadata</summary>' + table(
                ["Source path", "Library / source file", "Encoding", "CCSID", "Lines", "Duplicate of", "Checksum"],
                ([i["path"], f'{i["library"] or "Unspecified"} / {i["source_file"] or "Unspecified"}',
                  i["encoding"], i["ccsid"], i["line_count"], member_link(i["duplicate_of"] or ""), i["sha256"]]
                 for i in doc["inventory"])) + '</details>'
        if key in graph_names and key != "architecture":
            body = f'<figure><a href="{key}.svg"><img src="{key}.svg" alt="{esc(section["title"])} diagram"></a></figure>' + body
        if key == "dependencies":
            for layer in ("architecture", "processing", "integration"):
                if layer in graph_names:
                    body += f'<p><a href="{layer}.svg">Open {layer} dependency diagram</a></p>'
            body += table(["Source", "Line", "Type", "Target", "Resolution", "Export match"],
                          ([member_link(e["path"]), e["start"], e["category"], e["target"], e["resolution"], member_link(e["resolved"])]
                           for e in doc["edges"]))
        if key in {"batch", "security"}:
            if key == "batch":
                body = ('<h3>Source-ordered job and CL call sequences</h3><p>Confirm native escape-message propagation and restart behavior before recovering a job.</p>'
                        + table(["Wrapper", "Step", "Scope", "Command", "Target", "Source"], (
                            [member_link(flow["path"]), order, step["scope"], step["source"], member_link(step["target"]) if step["target"] else "Unverified target",
                             source_link(flow["path"], step["line"], excerpts) or step["line"]]
                            for flow in model.get("batch_flows", []) for order, step in enumerate(flow["steps"], 1))) + body)
                child_steps = [(step, child) for flow in model.get("batch_flows", []) for step in flow["steps"]
                               for child in step.get("observed_child_calls", [])]
                if child_steps:
                    body += '<h3>Calls within driver targets</h3>' + table(["Called member", "Nested target", "Guard at call site", "Source"], (
                        [member_link(step["target"]), member_link(child["resolved"]), child["condition"] or "Inspect surrounding control flow",
                         source_link(child["path"], child["line"], excerpts) or child["line"]] for step, child in child_steps))
            operations = doc.get("maintenance", {}).get("runbook", [])
            if key == "security":
                body = '<h3>Application authorization and configuration findings</h3>' + body
                operations = [row for row in operations if row["area"] in {
                    "Library lists and overrides", "Configuration and authorities", "Commit and recovery"}]
            body += "<h3>Source directives in member order</h3>" + table(["Member", "Directive", "Source"],
                ([member_link(row["path"]), row["operation"], source_link(row["path"], row["line"], excerpts) or row["line"]]
                 for row in sorted(operations, key=lambda row: (row["path"], row["line"]))))
            body += '<p>Effective runtime configuration and approved recovery steps require operational evidence.</p>'
        if key == "interfaces":
            body += '<h3>Exported interface samples</h3>' + table(["Source", "Encoding", "CCSID", "Records", "Decoded record lengths"], (
                [member_link(row["path"]), row["encoding"], row["ccsid"], row["record_count"],
                 ", ".join(map(str, row["decoded_lengths"]))]
                for row in model.get("interface_samples", [])))
        if key == "screens":
            screens = doc.get("screen_formats", [])
            body += table(["5250 record", "Display member", "Function keys", "Subfile"], (
                [Link(f'#structures-{row["layout"]}', row["format"]), member_link(row["path"]),
                 ", ".join(item["command"] for item in row["keys"]) or "Unspecified", "Declared" if row["subfile"] else "Unspecified"]
                for row in screens))
            body += relationship_table("screens")
            body += '<h3>Display operations and program behavior</h3>' + table(
                ["Program", "Display member", "Format", "Operation", "Behavior"],
                ([member_link(row["program"]), member_link(row["display"]) if row["display"] else "Runtime binding unverified",
                  row["format"], source_link(row["program"], row["line"], excerpts) or row["line"],
                  Link("#claim-" + row["behavior"][0], claim_title[row["behavior"][0]]) if row["behavior"] else "Evidence gap"]
                 for row in model.get("interactive_flows", [])))
            body += ('<p>Screen transitions require explicit program control-flow evidence.</p>' if screens else
                     '<p>No display records could be extracted. Supply DDS display members and their calling programs.</p>')
        if key == "risks":
            risks = doc.get("risk_register", [])
            body += table(["Category", "Root cause", "Severity", "Affected components", "Maintenance impact",
                           "Next action", "Owner", "Findings"], (
                [group["category"], group["cause"], group["severity"], len(group["components"]), group["impact"],
                 group["action"], ", ".join(group["owner_roles"]), Link("#" + group["details"][0], len(group["details"]))]
                for group in doc.get("risk_groups", [])))
            body += '<details><summary>Detailed evidence and findings</summary>' + table(
                          ["ID", "Category", "Severity", "Component", "Reason", "Impact", "Next action", "Owner", "Status", "Evidence"],
                          ([row["id"], row["category"], row["severity"], member_link(row["component"]) if row["component"] else "",
                            row["reason"], row["impact"], row["action"], row["owner_role"], row["status"],
                            source_link(row["evidence"][0]["path"], row["evidence"][0]["line"], excerpts)
                            if row["evidence"] else ""]
                           for row in risks), [row["id"] for row in risks]) + "</details>"
        if key == "traceability":
            rows = [(t["claim_id"], e) for t in doc["traceability"] for e in t["evidence"]]
            body = table(["Claim", "Evidence", "Path", "Cited range", "Evidence role", "Verification"],
                         ([Link(f"#claim-{claim_id}", claim_id), e["id"],
                           source_link(e["path"], next(iter(e.get("precise_lines", [])), e["start"]), excerpts)
                           or member_link(e["path"]),
                           f'{e["start"]}–{e["end"]}', e.get("evidence_role", "Cited source range"), e.get("verification")]
                          for claim_id, e in rows), [f'trace-{claim_id}-{e["id"]}' for claim_id, e in rows])
            body += '<details><summary>Evidence provenance and digests</summary>' + table(
                ["Claim", "Evidence", "Provenance", "SHA-256"],
                ([claim_id, e["id"], e.get("provenance"), e["sha256"]] for claim_id, e in rows)) + '</details>'
        if key == "quality":
            body = '<p>Maintenance readiness requires independent scenario and semantic validation.</p>' + table(
                         ["Gate", "Status", "Numerator", "Denominator", "Measurement"],
                         ([key.replace("_", " "), row["status"], row["numerator"], row["denominator"], row["method"]]
                          for key, row in doc["quality"].get("gates", {}).items()))
            if "member_coverage" in doc:
                body += ('<p><a href="member-coverage-ledger.json">Member coverage ledger</a> · '
                         '<a href="source-coverage-ledger.json">Program responsibility ledger</a></p>')
            body += table(["Section", "Retained assertions", "Evidence status"], (
                [row["title"], len(row["claims"]), row["status"]] for row in doc["sections"]))
            if model.get("maintenance_priority"):
                body += '<h3>Source-ranked programs for maintenance review</h3>' + table(
                    ["Program", "Direct callers", "Written objects", "Transaction sites", "Authored walkthrough"],
                    ([member_link(row["path"]), row["direct_callers"], row["written_objects"],
                      "Observed" if row["transaction_sites"] else "Unspecified",
                      "Available" if row["authored_walkthrough"] else "Missing"]
                     for row in model["maintenance_priority"]))
            body += '<details><summary>Metrics, execution and review findings</summary>' + table(
                         ["Metric", "Value"], ((k.replace("_", " ").title(), v) for k, v in doc["quality"].items()
                                               if not isinstance(v, dict) and k != "quality_score"))
            body += table(["Agent", "Model", "Requests", "Cache hits"], (
                [role, entry.get("model"), entry.get("requests"), entry.get("cache_hits")]
                for role, entry in doc["quality"].get("model_execution", {}).get("roles", {}).items()))
            body += table(["Claim", "Severity", "Finding"], ((i["claim_id"], i["severity"], i["reason"])
                                                           for i in doc["review_issues"])) + "</details>"
        if "_maintenance" in doc:
            maintenance_links = {"programs": ("maintenance/index.html", "Object and symbol reference"),
                                 "dependencies": ("maintenance/index.html", "Per-object change impact"),
                                 "batch": ("maintenance/operations.html", "Build, run and troubleshooting guide"),
                                 "interfaces": ("maintenance/interfaces.html", "Interface contracts")}
            if key in maintenance_links:
                body = f'<p>{Link(*maintenance_links[key]).html()}</p>' + body
        template = section_template(key)
        template_body = template.split("\n\n", 1)[1]
        scope, _ = template_body.split("{{claims}}", 1)
        reason = f'<p>{esc(section["reason"])}</p>' if section["reason"] else ""
        sections.append(f'<section id="{key}"><h2>{esc(section["title"])}</h2><p>{esc(scope.strip())}</p>'
                        f'<p class="links"><a href="#contents">Contents</a><a href="sections/{key}.json">Section JSON</a></p>'
                        f'{body}{reason}</section>')
    doxy_link = '<a href="doxygen/index.html">Doxygen reference</a>' if doxygen else ""
    maintenance = ('<div class="contents maintenance"><h2>Developer maintenance</h2><ul>'
                   '<li><a href="maintenance/index.html">Objects, symbols and change impact</a></li>'
                   '<li><a href="maintenance/interfaces.html">Interface contracts</a></li>'
                   '<li><a href="maintenance/operations.html">Build, run and troubleshooting</a></li>'
                   '<li><a href="maintenance/troubleshooting.html">Troubleshoot by symptom or result code</a></li></ul></div>'
                   if "_maintenance" in doc else "")
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(doc["application"])} · AS400 documentation</title><link rel="stylesheet" href="site.css"><body>
<nav><b>ValueMomentum</b><p><span>AS400 Documentation</span></p>{''.join(links)}</nav>
<main><header><h1>{esc(doc["application"])}</h1><p>Technical documentation · {doc["quality"]["sections"]} deliverables</p>
<p class="links"><a href="documentation.json">Structured JSON</a><a href="bundle-manifest.json">Bundle manifest</a>{doxy_link}</p>
<label for="query">Find text in this documentation</label><br><input id="query" type="search" placeholder="Feature, program, field or source file…"></header>
{maintenance}
<div class="contents" id="contents"><h2>Contents</h2><ul>{contents}</ul></div>
{''.join(sections)}</main><script src="search.js" defer></script></body></html>"""


def consolidated_graph(edges, section, inventory, layouts=()):
    rows = {row["path"]: row for row in inventory}
    nodes = {}
    connections = {}

    def register(path, layout=None):
        row = rows.get(path, {})
        label = layout["name"] if layout else row.get("member") or Path(path).stem
        library = row.get("library")
        kind = row.get("kind", "")
        if layout:
            identity = "SQL:" + (label if "." in label else path + "/" + label).upper()
        else:
            identity = "/".join((library.upper(), label.upper(), kind)) if library else path
        node = nodes.setdefault(identity, {"path": path, "paths": [], "id": "n" + digest(identity.encode())[:32],
                                           "member": label, "library": library, "kind": kind})
        if path not in node["paths"]:
            node["paths"].append(path)
        if layout:
            node["layout"] = layout["id"]
        return node

    def connect(source_id, target_id, category, ref):
        connection = connections.setdefault((source_id, target_id, category),
                                            {"source": source_id, "target": target_id, "type": category, "evidence": []})
        if ref not in connection["evidence"]:
            connection["evidence"].append(ref)

    for edge in edges:
        category = edge["category"]
        source, target = edge["path"], edge["resolved"]
        if not target or category == "build member":
            continue
        if section == "database" and not (category in {"logical file base", "SQL constraint"}
                                           or rows.get(target, {}).get("kind") in DATABASE_KINDS):
            continue
        if section == "batch" and not (rows.get(source, {}).get("kind") == "CL"
                                       and category in {"program call", "program invocation"}):
            continue
        if section == "architecture" and category not in {
                "program invocation", "program call", "logical file base", "batch", "interface", "copybook"}:
            continue
        if section == "processing" and category not in {"program invocation", "program call", "batch"}:
            continue
        if section == "integration" and category not in {"interface", "logical file base", "SQL read", "SQL insert",
                                                          "SQL update", "SQL delete", "record I/O"}:
            continue
        if section == "screens" and category != "display operation":
            continue
        source_id, target_id = register(source)["id"], register(target)["id"]
        ref = {"path": source, "line": edge["start"], "id": edge.get("claim_id") or edge["id"],
               "certainty": edge.get("certainty"), "resolution": edge["resolution"],
               "source_evidence": edge.get("evidence", [])}
        connect(source_id, target_id, category, ref)
    unresolved = []
    if section == "database":
        known = {}
        for layout in layouts:
            if layout["kind"] == "Db2 SQL":
                node = register(layout["path"], layout)
                names = (layout["name"], layout["name"].split(".")[-1])
            elif layout["kind"] in DATABASE_KINDS:
                node = register(layout["path"])
                names = (node["member"],)
                if node["library"]:
                    names += (node["library"] + "/" + node["member"], node["library"] + "." + node["member"])
            else:
                continue
            for name in names:
                known.setdefault(name.upper(), {})[node["id"]] = node
        for layout in layouts:
            if layout["kind"] not in DATABASE_KINDS:
                continue
            source = register(layout["path"], layout if layout["kind"] == "Db2 SQL" else None)
            for reference in layout["references"]:
                matches = known.get(reference["target"].upper(), {})
                ref = {"path": layout["path"], "line": reference["line"], "id": layout["id"],
                       "certainty": "observed", "resolution": "declared reference"}
                if len(matches) == 1:
                    category = {"SQL view": "view source", "SQL index": "index base"}.get(
                        layout.get("object_kind"), "SQL constraint" if layout["kind"] == "Db2 SQL" else "logical file base")
                    connect(source["id"], next(iter(matches)), category, ref)
                else:
                    unresolved.append({**ref, "target": reference["target"], "matches": len(matches)})
    return {"nodes": list(nodes.values()), "connections": list(connections.values()), "unresolved": unresolved}


def dot_source(graph):
    lines = ['digraph IBM_i {', 'rankdir=LR; graph [bgcolor="transparent",nodesep=.35,ranksep=.65];',
             'node [shape=box,style="rounded,filled",fillcolor="#e8f5fb",color="#4c7894",fontname="Helvetica"];']
    for node in graph["nodes"]:
        label = "/".join(filter(None, (node["library"], node["member"])))
        label += "\n" + node["kind"] if node["kind"] else ""
        lines.append(f'{node["id"]} [label={json.dumps(label, ensure_ascii=False)}, '
                     f'tooltip={json.dumps(node["path"], ensure_ascii=False)}];')
    for edge in graph["connections"]:
        lines.append(f'{edge["source"]} -> {edge["target"]} [label={json.dumps(edge["type"])}];')
    return "\n".join([*lines, "}"])


def component_view(edges, inventory, display_edges):
    groups = {
        "CL": "CL orchestration", "RPG": "RPG processing", "RPGLE": "RPG processing",
        "SQLRPGLE": "RPG processing", "COBOL": "COBOL processing", "Display file": "5250 screens",
        "Printer file": "Reports and spool output", "Physical file": "Db2 data",
        "Logical file": "Db2 data", "Db2 SQL": "Db2 data", "DDS": "Db2 data",
        "Copybook": "Shared definitions", "Binder": "Shared definitions",
    }
    kinds = {row["path"]: groups.get(row["kind"]) for row in inventory}
    categories = {"program call": "Calls", "program invocation": "Calls", "copybook": "Includes",
                  "SQL read": "Reads", "SQL insert": "Writes", "SQL update": "Writes", "SQL delete": "Writes",
                  "display operation": "Displays", "logical file base": "Uses base", "record I/O": "Accesses"}
    connections = set()
    for row in [*edges, *display_edges]:
        source, target = kinds.get(row["path"]), kinds.get(row["resolved"])
        if source and target and source != target and row["category"] in categories:
            connections.add((source, target, categories[row["category"]]))
    nodes = {name: "n" + digest(name.encode())[:16] for name in sorted({k for row in connections for k in row[:2]})}
    return {"nodes": [{"id": ident, "member": name, "path": name, "library": "", "kind": ""}
                      for name, ident in nodes.items()],
            "connections": [{"source": nodes[left], "target": nodes[right], "type": label}
                            for left, right, label in sorted(connections)]}


class AssetLinks(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.ids = set()
        self.references = []
        self.feed(data.decode())

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name == "id":
                if value in self.ids:
                    raise ValueError("A documentation page contains a duplicate anchor.")
                self.ids.add(value)
            if name in {"href", "src"} and value:
                self.references.append(value)


def validate_links(assets):
    from posixpath import dirname, join, normpath

    pages = {name: AssetLinks(data) for name, data in assets.items()
             if name == "index.html" or name.startswith(("source/", "maintenance/")) and name.endswith(".html")}
    for name, page in pages.items():
        for reference in page.references:
            url = urlsplit(reference)
            target = normpath(join(dirname(name), url.path)) if url.path else name
            if (url.scheme or url.netloc or target not in assets
                    or url.fragment and (target not in pages or url.fragment not in pages[target].ids)):
                raise ValueError(f"Broken documentation link in {name}: {reference}")
    return sum(len(page.references) for page in pages.values())


def run_renderer(command, cwd):
    result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"Documentation renderer {Path(command[0]).name} failed (exit {result.returncode}).")


def package(doc, snapshot=None):
    assets = {"site.css": STYLE.encode(), "search.js": JS.encode()}
    members, runbook, anchors = build_reference(doc, snapshot)
    titles = {row["id"]: row["title"] for row in doc["sections"]}
    claim_titles = {entry["id"]: entry.get("heading") or entry["text"][:140]
                    for section in doc["sections"] for entry in section["claims"]}
    model = doc.get("developer_maintenance") or developer_index(doc, snapshot)
    excerpts = {}
    if snapshot is not None:
        wanted = {path: set(lines) for path, lines in anchors.items() if lines}
        backlinks = {}
        for trace in doc["traceability"]:
            for ref in trace["evidence"]:
                if ref["path"] in snapshot.paths and trace["section"] != "inventory":
                    for line in range(ref["start"], ref["end"] + 1):
                        wanted.setdefault(ref["path"], set()).add(line)
                        backlinks.setdefault(ref["path"], {}).setdefault(line, set()).add(trace["claim_id"])
        for layout in doc["record_layouts"]:
            wanted.setdefault(layout["path"], set()).update(
                [layout["line"], *(row["line"] for row in [*layout["fields"], *layout["keys"], *layout["references"]])])
            if layout.get("unique_access_path_line"):
                wanted[layout["path"]].add(layout["unique_access_path_line"])
        for row in [*model["troubleshooting"], *model["operations_notes"], *model["runtime_settings"],
                    *model["reconciliation_queries"],
                    *(ref for relation in model["database"]["relationships"] for ref in relation["evidence"])]:
            wanted.setdefault(row["path"], set()).add(row["line"])
        for row in doc.get("source_coverage_ledger", []):
            wanted.setdefault(row["path"], set()).update(loc["line"] for loc in row["unresolved_locations"])
        for row in model["troubleshooting"]:
            wanted[row["path"]].add(row["result_line"])
        for flow in model["batch_flows"]:
            wanted.setdefault(flow["path"], set()).update(step["line"] for step in flow["steps"])
        for path, program in model["programs"].items():
            wanted.setdefault(path, set()).update(site["line"] for site in
                                                  [*program["transaction_sites"], *program.get("counter_sites", [])])
        for row in doc.get("data_access", []) + doc.get("field_usage", []):
            wanted.setdefault(row["program"], set()).add(row["line"])
        for screen in doc.get("screen_formats", []):
            wanted.setdefault(screen["path"], set()).update(key["line"] for key in screen["keys"])
        for risk in doc.get("risk_register", []):
            for ref in risk["evidence"]:
                if ref["path"] in snapshot.paths:
                    wanted.setdefault(ref["path"], set()).add(ref["line"])
        for path, requested in wanted.items():
            if path not in snapshot.paths:
                continue
            lines = tuple(redact_lines(snapshot.lines(path), structural=snapshot.paths[path]["kind"] in PROGRAMS))
            excerpts[path] = {number: lines[number - 1] for number in requested if 1 <= number <= len(lines)}
            page_links = {number: sorted(claims) for number, claims in backlinks.get(path, {}).items()}
            if excerpts[path]:
                assets[source_asset(path)] = render_source(path, excerpts[path], members[path], page_links).encode()
        for trace in doc["traceability"]:
            for ref in trace["evidence"]:
                lines = excerpts.get(ref["path"], {})
                ref["excerpt"] = "\n".join(lines[number] for number in range(ref["start"], ref["end"] + 1)
                                          if number in lines)[:1200] or None
    interface_findings = compare_signatures(members, snapshot)
    assets.update(render_maintenance(members, runbook, excerpts, titles, interface_findings, doc.get("provenance", {}),
                                     model, claim_titles))
    doc["maintenance"] = {"index": "maintenance/index.html", "interfaces": "maintenance/interfaces.html",
                          "operations": "maintenance/operations.html", "members": list(members.values()), "runbook": runbook,
                          "interface_findings": interface_findings, "troubleshooting": "maintenance/troubleshooting.html"}
    doc["quality"]["maintenance"] = {"objects": len(members), "symbols": sum(len(row["symbols"]) for row in members.values()),
                                     "contracts": sum(len(row["contracts"]) for row in members.values()),
                                     "operations": len(runbook)}
    doc["relationship_views"] = {}
    page_context = {**doc, "_excerpts": excerpts, "_maintenance": members}
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        dot = shutil.which(os.getenv("GRAPHVIZ_DOT", "dot"))
        doxygen = shutil.which(os.getenv("DOXYGEN_PATH", "doxygen"))
        if MODE == "azure" and not (dot and doxygen):
            raise RuntimeError("Graphviz and Doxygen are required in the Azure processing image.")
        graph_names = set()
        er = model["database"]
        if er["entities"]:
            logical = {"nodes": [{"id": row["id"].replace("-", "_"), "member": row["label"], "library": None,
                                  "path": row["path"], "kind": row["format"]} for row in er["entities"]],
                       "connections": [{**row, "source": row["source"].replace("-", "_"),
                                        "target": row["target"].replace("-", "_")} for row in er["relationships"]]}
            assets["logical-data.dot"] = dot_source(logical).encode()
            if dot:
                (temp / "logical-data.dot").write_bytes(assets["logical-data.dot"])
                run_renderer([dot, "-Tsvg", "logical-data.dot", "-o", "logical-data.svg"], temp)
                assets["logical-data.svg"] = (temp / "logical-data.svg").read_bytes()
                graph_names.add("logical-data")
        screen_edges = [{"path": row["program"], "resolved": row["target_path"], "target": row["target"],
                         "start": row["line"], "category": "display operation", "resolution": "export candidate",
                         "id": f'{row["program"]}:{row["line"]}'}
                        for row in doc.get("data_access", []) if row["operation"] == "display" and row["target_path"]]
        boundaries = component_view(doc["edges"], doc["inventory"], screen_edges)
        if boundaries["connections"]:
            assets["component-boundaries.dot"] = dot_source(boundaries).encode()
            if dot:
                (temp / "component-boundaries.dot").write_bytes(assets["component-boundaries.dot"])
                run_renderer([dot, "-Tsvg", "component-boundaries.dot", "-o", "component-boundaries.svg"], temp)
                assets["component-boundaries.svg"] = (temp / "component-boundaries.svg").read_bytes()
                graph_names.add("component-boundaries")
        for section in ("architecture", "processing", "database", "integration", "batch", "screens"):
            graph = consolidated_graph(screen_edges if section == "screens" else doc["edges"],
                                       section, doc["inventory"], doc["record_layouts"])
            node_ids = {node["id"] for node in graph["nodes"]}
            if len(node_ids) != len(graph["nodes"]) or any(
                    edge["source"] not in node_ids or edge["target"] not in node_ids or not edge["evidence"]
                    for edge in graph["connections"]):
                raise ValueError("Relationship graph does not reconcile with its supporting references.")
            doc["relationship_views"][section] = graph
            if not graph["connections"]:
                continue
            name = f"{section}.dot"
            assets[name] = dot_source(graph).encode()
            if dot:
                (temp / name).write_bytes(assets[name])
                run_renderer([dot, "-Tsvg", name, "-o", f"{section}.svg"], temp)
                assets[f"{section}.svg"] = (temp / f"{section}.svg").read_bytes()
                graph_names.add(section)
        if doxygen:
            pages = temp / "pages"
            pages.mkdir()
            for section in doc["sections"]:
                key = section["id"]
                scope = section_template(key)
                lines = [f'# {section["title"]} {{#{key}}}', "", scope.split("\n\n")[1], ""]
                lines += [f'<p><a href="../index.html#{key}">Open the evidence-linked manual section</a></p>']
                for claim in section["claims"]:
                    statement = esc(claim["text"]).replace("@", "&#64;").replace("\\", "&#92;")
                    lines.append(f'<p>{statement} [{", ".join(claim["evidence"])}]</p>')
                if key in graph_names:
                    lines.extend(["", f'![{section["title"]}]({key}.svg)'])
                (pages / f"{key}.md").write_text("\n".join(lines), encoding="utf-8")
            config = """PROJECT_NAME = "ValueMomentum AS400 Reference"
INPUT = pages
FILE_PATTERNS = *.md
GENERATE_HTML = YES
HTML_OUTPUT = doxygen
GENERATE_LATEX = NO
GENERATE_TREEVIEW = YES
SEARCHENGINE = YES
QUIET = YES
IMAGE_PATH = .
"""
            (temp / "Doxyfile").write_text(config, encoding="utf-8")
            run_renderer([doxygen, "Doxyfile"], temp)
            assets.update({p.relative_to(temp).as_posix(): p.read_bytes() for p in (temp / "doxygen").rglob("*") if p.is_file()})
        doc["quality"]["renderers"] = {"html": "Golden Templates", "doxygen": bool(doxygen),
                                        "graphviz": bool(dot), "diagrams": sorted(graph_names)}
        if [section["id"] for section in doc["sections"]] != [section["id"] for section in SECTIONS]:
            raise ValueError("The documentation bundle must contain all 15 sections in order.")
        ids = {claim["id"] for section in doc["sections"] for claim in section["claims"]}
        if ids != {trace["claim_id"] for trace in doc["traceability"]}:
            raise ValueError("Documentation claims and traceability records do not reconcile.")
        doc["quality"]["section_validation"] = {
            section["id"]: {"status": section["status"], "claims": len(section["claims"]),
                            "explicit_gap": bool(section["reason"]),
                            "entries_missing_feature_or_title": sum(
                                section["id"] in {"programs", "rules"} and not (row.get("feature") and row.get("heading"))
                                for row in section["claims"])}
            for section in doc["sections"]}
        doc["quality"]["validated_links"] = 0
        assets["index.html"] = render_page(page_context, bool(doxygen), graph_names).encode()
        # JSON assets are referenced by the HTML and serialized after the link count is known.
        assets.update({"documentation.json": b"", "bundle-manifest.json": b"",
                       **{f'sections/{section["id"]}.json': b"" for section in SECTIONS}})
        if "source_coverage_ledger" in doc:
            assets["source-coverage-ledger.json"] = encode(doc["source_coverage_ledger"])
            assets["member-coverage-ledger.json"] = encode(doc["member_coverage"])
        doc["quality"]["validated_links"] = validate_links(assets)
        doc["quality"].setdefault("gates", {})["internal_links"] = {
            "status": "PASS", "numerator": doc["quality"]["validated_links"],
            "denominator": doc["quality"]["validated_links"], "target": 1,
            "method": "Validated internal link instances in the manual, source views and maintenance pages."}
        traces_by_section = {}
        for ref in doc["traceability"]:
            traces_by_section.setdefault(ref["section"], []).append(ref)
        report_data = {"inventory": doc["inventory"], "dependencies": doc["edges"],
                       "rules": doc["features"], "programs": doc["features"], "structures": doc["record_layouts"],
                       "database": {"layouts": [row for row in doc["record_layouts"] if row["kind"] in DATABASE_KINDS],
                                    "relationships": doc["relationship_views"]["database"], "data_access": doc.get("data_access", [])},
                       "screens": doc.get("screen_formats", []), "risks": doc["gaps"],
                       "batch": runbook, "security": runbook, "interfaces": [row for row in members.values() if row["contracts"]],
                       "architecture": doc["relationship_views"], "overview": doc["features"], "traceability": doc["traceability"],
                       "quality": {"metrics": doc["quality"], "review": doc["review_issues"]}}
        for section in doc["sections"]:
            key = section["id"]
            detail_data = {"rules": doc.get("rules", {}), "structures": doc.get("field_usage", []),
                           "risks": doc.get("risk_register", [])}
            assets[f"sections/{key}.json"] = encode({**section, "data": report_data.get(key),
                                                    "details": detail_data.get(key),
                                                    "traceability": traces_by_section.get(key, [])})
        assets["documentation.schema.json"] = (ROOT / "blueprints/golden/schema.json").read_bytes()
        assets["documentation.json"] = encode(doc)
        assets["index.html"] = render_page(page_context, bool(doxygen), graph_names).encode()
        assets["bundle-manifest.json"] = encode({"source_sha256": doc["source_sha256"], **doc.get("provenance", {}),
            "files": [{"path": name, "bytes": len(data), "sha256": digest(data)}
                      for name, data in sorted(assets.items()) if name != "bundle-manifest.json"]})
    memory = io.BytesIO()
    with ZipFile(memory, "w", ZIP_DEFLATED) as archive:
        for name, data in assets.items():
            archive.writestr(name, data)
    return memory.getvalue()
