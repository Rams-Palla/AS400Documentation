import asyncio
import json
import os
import re
import time
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack
from functools import lru_cache
from itertools import chain
from math import ceil
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .config import AGENT_RUNTIME, ROOT
from .direct import ROLES, RUNTIME as DIRECT_RUNTIME, DirectAgent, DirectModelError, StructuredOutputError, direct_settings
from .discovery import DDS, PROGRAMS, analysis_groups
from .evidence_review import review_batches, run_reviews
from .manual import redact_record, verdicts_for
from .store import digest, encode
from .telemetry import record

BLUEPRINT = ROOT / "blueprints"
SECTIONS = json.loads((BLUEPRINT / "golden/sections.json").read_text(encoding="utf-8"))
TITLES = {section["id"]: section["title"] for section in SECTIONS}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Contract):
    section: str
    text: str
    evidence: list[str]


class AnalysisOutput(Contract):
    claims: list[Claim]
    gaps: list[str]


Certainty = Literal["observed", "inferred", "unresolved"]


class DecisionBranch(Contract):
    condition: str
    action: str
    outcome: str | None = None


class EvidenceLocation(Contract):
    evidence_id: str
    start: int = Field(ge=1)
    end: int = Field(ge=1)
    role: Literal["direct", "context", "declaration", "caller", "runtime"]


class ManualDetail(Contract):
    kind: Literal["business policy", "technical processing", "control logic", "interface", "data lineage"]
    subfunction: str | None = None
    purpose: str | None = None
    trigger: str | None = None
    preconditions: list[str] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    branches: list[DecisionBranch] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    exceptions: list[str] = Field(default_factory=list)
    affected_data: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    domain: str | None = None
    capability_type: Literal["business", "technical", "operational"] | None = None
    equivalent_feature_labels: list[str] = Field(default_factory=list)
    related_unit_headings: list[str] = Field(default_factory=list)
    evidence_locations: list[EvidenceLocation] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    recovery: list[str] = Field(default_factory=list)
    maintenance_impact: list[str] = Field(default_factory=list)


class SourceClaim(Claim):
    certainty: Certainty
    feature: str | None = None
    heading: str | None = None
    detail: ManualDetail | None = None


class SourceAuthorOutput(Contract):
    claims: list[SourceClaim]
    gaps: list[str]


class Dependency(Contract):
    target: str
    category: Literal["program call", "copybook", "file declaration", "record I/O", "logical file base",
                      "SQL read", "SQL insert", "SQL update", "SQL delete", "SQL constraint",
                      "batch", "interface", "other"]
    target_path: str | None
    certainty: Certainty
    evidence: list[str]


class SourceAnalysisOutput(SourceAuthorOutput):
    dependencies: list[Dependency]


class ReviewIssue(Contract):
    claim_id: str
    severity: str
    reason: str


class ReviewVerdict(Contract):
    claim_id: str
    status: Literal["supported", "qualified", "unsupported", "contradictory"]
    reason: str


class ReviewOutput(Contract):
    issues: list[ReviewIssue]
    gaps: list[str]
    verdicts: list[ReviewVerdict] = Field(default_factory=list)


class AgentContext(Contract):
    evidence: list[dict]
    claims: list[dict]
    feedback: str
    sections: list[str]
    scope: str = ""
    gaps: list[str] = Field(default_factory=list)
    static_hints: list[dict] = Field(default_factory=list)
    related_members: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)


@lru_cache
def section_template(section):
    return (BLUEPRINT / f"golden/{section}.md").read_text(encoding="utf-8")


def output_contract(role, source_first=False):
    if role == "A4":
        return ReviewOutput
    if source_first:
        return SourceAuthorOutput if role == "A3" else SourceAnalysisOutput
    return AnalysisOutput


@lru_cache
def blueprint(agent_id):
    if agent_id not in ROLES:
        raise ValueError("Agent is outside the approved registry.")
    folder = BLUEPRINT / "agents" / agent_id
    profile = json.loads((folder / "persona.json").read_text(encoding="utf-8"))
    task = (folder / "task.md").read_text(encoding="utf-8")
    rules = (BLUEPRINT / "rules.md").read_text(encoding="utf-8")
    skills = (BLUEPRINT / "ibmi/skills.md").read_text(encoding="utf-8")
    tools = json.loads((BLUEPRINT / "tools.json").read_text(encoding="utf-8"))
    lifecycle = json.loads((BLUEPRINT / "lifecycle.json").read_text(encoding="utf-8"))
    return profile, f'{profile["name"]}\n{rules}\n{skills}\n{task}', tools, lifecycle


A1_SECTIONS = {"program": "programs", "logic": "rules", "branch rule": "rules",
               "batch": "batch", "configuration": "security"}
A2_SECTIONS = {
    "structure": "structures", "database": "database", "logical file base": "database",
    "interface": "interfaces", "record layout": "structures", "screen": "screens", "program invocation": "dependencies",
    "program call": "dependencies", "copybook": "structures", "file declaration": "dependencies",
    "record I/O": "dependencies", "SQL read": "database", "SQL insert": "database",
    "SQL update": "database", "SQL delete": "database", "SQL definition": "database",
    "SQL constraint": "database", "build member": "dependencies",
}


def claim(section, text, *facts):
    return Claim(section=section, text=text, evidence=[fact["id"] for fact in facts]).model_dump()


def local_analysis(agent_id, discovery, feedback):
    candidates = discovery["facts"]
    claims = []
    index = {i["path"]: i for i in discovery["inventory"]}
    gaps = []
    for evidence in candidates:
        category = evidence["category"]
        item = index[evidence["path"]]
        member = item["member"]
        statement = evidence["statement"]
        target = evidence["target"]
        if agent_id == "A1":
            section = A1_SECTIONS.get(category)
            if section:
                prefix = {"logic": "Decision or transaction statement", "branch rule": "Conditional behavior",
                          "batch": "CL job or file operation",
                          "configuration": "Source configuration or authority marker", "program": "Program identity"}[category]
                claims.append(claim(section, f"{member} · {prefix} · {statement}", evidence))
            if category in {"program call", "configuration"} and item["kind"] == "CL":
                claims.append(claim("batch", f"{member} · CL step at line {evidence['start']} · {statement}", evidence))
            if category == "operations" and statement.startswith("# "):
                claims.append(claim("overview", f"Export heading · {statement[2:]}", evidence))
        else:
            section = A2_SECTIONS.get(category)
            if section:
                if target:
                    description = f"{member} → {target} · {category} · {evidence.get('resolution', 'definition')}"
                    if evidence.get("resolved"):
                        description += f" · {evidence['resolved']}"
                    if category in {"SQL read", "SQL insert", "SQL update", "SQL delete"}:
                        description += f" · {statement}"
                else:
                    description = f"{member} · {statement}"
                claims.append(claim(section, description, evidence))
            if target and category in {"program invocation", "program call", "logical file base", "file declaration"}:
                if evidence.get("resolved"):
                    claims.append(claim("architecture", f"{member} → {target} · export-level {category} candidate", evidence))
            if category == "structure" and item["kind"] == "Copybook":
                claims.append(claim("interfaces", f"{member} is a shared copybook. See layout references in the data structures section.", evidence))
    if feedback:
        words = set(feedback.upper().replace("/", " ").replace(".", " ").split())
        members = {item["member"] for item in index.values() if item["member"] in words}
        focus = {"batch"} if words.intersection({"BATCH", "NIGHTLY", "SCHEDULER"}) else set()
        if words.intersection({"DEPENDENCIES", "CALLS", "LINKS"}):
            focus.add("dependencies")
        if words.intersection({"CCSID", "ENCODING", "COPYBOOK"}):
            focus.update({"structures", "interfaces"})
        lookup = {f["id"]: f["path"] for f in candidates}
        claims.sort(key=lambda c: not (c["section"] in focus or
                    any(index[lookup[key]]["member"] in members for key in c["evidence"])))
        gaps.append("The local runner prioritizes recognized members and topics from SME feedback. Semantic corrections require SME interpretation or direct model execution.")
    if agent_id == "A1":
        gaps.append("Program outcomes and schedules require runtime confirmation on IBM i.")
    else:
        gaps.append("Library lists, overrides, object binding and external interface runtime settings are outside the approved export.")
    return {"claims": claims, "gaps": gaps}


def local_author(discovery, analyses, feedback, *, include_static=True):
    claims = []
    seen = set()
    for output in analyses:
        for entry in output["claims"]:
            key = (entry["section"], entry["text"], tuple(entry["evidence"]))
            if key not in seen:
                seen.add(key)
                claims.append({k: entry[k] for k in ("section", "text", "evidence", "certainty", "feature", "heading", "detail")
                               if k in entry})
    facts = {fact["path"]: fact for fact in discovery["facts"] if fact["category"] == "inventory"}
    for item in discovery["inventory"]:
        path = item["path"]
        if path in facts:
            claims.append(claim("inventory",
                                f'{item["member"]} · {item["kind"]} · {item["source_area"] or "export root"} · {item["encoding"]}',
                                facts[path]))
    for edge in discovery["edges"] if include_static else ():
        if edge["resolution"] == "unresolved":
            claims.append({"section": "risks", "text": f'{edge["target"]} · {edge["category"]} has no member match in the export.',
                           "evidence": [edge["id"]]})
    return {"claims": claims, "gaps": list(dict.fromkeys(gap for out in analyses for gap in out["gaps"]))}


def local_review(discovery, draft, sources=None):
    evidence = {row["id"]: row for row in discovery["facts"]}
    claims = draft["claims"]
    issues = []
    for entry in claims:
        refs = [evidence.get(key) or (sources.resolve(key) if sources is not None else None)
                for key in entry["evidence"]]
        if not refs or any(ref is None for ref in refs):
            issues.append({"claim_id": entry["id"], "severity": "blocking", "reason": "Missing or unknown evidence identifier."})
        elif entry["section"] in {"rules", "batch", "screens"} and not any(
                ref["category"] in {"original source", "logic", "branch rule", "batch", "screen", "configuration",
                                    "program call"} for ref in refs):
            issues.append({"claim_id": entry["id"], "severity": "review", "reason": "Evidence type may not establish this claim."})
    counts = Counter(entry["section"] for entry in claims)
    gaps = [f"No source-backed finding for {TITLES[s]}." for s in TITLES if s not in {"traceability", "quality"} and not counts[s]]
    return {"issues": issues, "gaps": gaps}


def batches(items, limit):
    group = []
    size = 0
    for item in items:
        length = len(json.dumps(item, ensure_ascii=False))
        if group and length + size > limit:
            yield group
            group, size = [], 0
        group.append(item)
        size += length
    if group:
        yield group


async def remote_analysis(agent_id, contexts, cache=None, sources=None):
    settings = direct_settings()
    assets = blueprint(agent_id)
    lifecycle = assets[3]
    schema = output_contract(agent_id, sources is not None)
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None,
              "model": settings["review" if agent_id == "A4" else "primary"], "cache_hits": 0}
    if agent_id == "A4":
        outputs = await run_reviews(contexts, settings, assets, schema, totals, cache, sources)
        apply_cost(agent_id, totals)
        return outputs, totals, lifecycle["schema_version"]
    rate = int(os.getenv("FOUNDRY_TPM_PER_LANE", "18000"))
    remaining = 0.0
    outputs = []
    pending = deque()
    work = enumerate(contexts, 1)
    async with AsyncExitStack() as resources:
        agent = None
        while (item := pending.popleft() if pending else next(work, None)) is not None:
            batch_number, context = item
            payload = context.model_dump(mode="json")
            if sources is None:
                for name in ("static_hints", "related_members"):
                    payload.pop(name)
            for name in ("claims", "static_hints", "gaps", "feedback"):
                if name in payload:
                    payload[name] = redact_record(payload[name])
            payload_bytes = encode(payload)
            if cache:
                store, folder = cache
                inputs = [agent_id, "direct", "provider-token-limits", settings, schema.model_json_schema(), payload]
                if sources is not None:
                    inputs += ["source-v1", sources.archive_sha256, assets]
                    if agent_id == "A3":
                        inputs.extend(section_template(section) for section in context.sections)
                fingerprint = digest(encode(inputs))
                key = f"{folder}/{agent_id}/{fingerprint}.json"
                if store.exists(key):
                    outputs.append(schema.model_validate_json(store.read(key)).model_dump())
                    totals["cache_hits"] += 1
                    continue
            if agent is None:
                agent = await resources.enter_async_context(DirectAgent(agent_id, settings))
            estimate = ceil(len(payload_bytes) / 3)
            await asyncio.sleep(max(0, remaining - time.monotonic()))
            request_started = time.monotonic()
            remaining = request_started + 60 * estimate / rate
            record("agent.model_runs", 1, {"agent": agent_id}, kind="counter")
            try:
                result = await agent.invoke(payload, sources=sources)
            except DirectModelError as exc:
                if (isinstance(exc, StructuredOutputError) and sources is not None
                        and agent_id in {"A1", "A2"} and len(context.evidence) > 1):
                    midpoint = len(context.evidence) // 2
                    for suffix, spans in (("b", context.evidence[midpoint:]), ("a", context.evidence[:midpoint])):
                        hints = [hint for hint in context.static_hints
                                 if spans[0]["start"] <= hint["start"] <= spans[-1]["end"]]
                        child = context.model_copy(update={"evidence": spans, "static_hints": hints})
                        pending.appendleft((f"{batch_number}{suffix}", child))
                    totals["split_batches"] = totals.get("split_batches", 0) + 1
                    record("agent.split_batches", 1, {"agent": agent_id}, kind="counter")
                    continue
                if isinstance(exc, StructuredOutputError) and agent_id == "A3" and len(context.claims) > 1:
                    midpoint = len(context.claims) // 2
                    for suffix, claims in (("b", context.claims[midpoint:]), ("a", context.claims[:midpoint])):
                        ids = {key for entry in claims for key in entry["evidence"]}
                        child = context.model_copy(update={"claims": claims, "evidence": [
                            ref for ref in context.evidence if ref["id"] in ids]})
                        pending.appendleft((f"{batch_number}{suffix}", child))
                    totals["split_batches"] = totals.get("split_batches", 0) + 1
                    record("agent.split_batches", 1, {"agent": agent_id}, kind="counter")
                    continue
                raise DirectModelError(f"Batch {batch_number}: {exc}") from exc
            remaining = request_started + 60 * (result.input_tokens + result.output_tokens) / rate
            value = schema.model_validate(result.data).model_dump()
            for name in ("claims", "gaps", "issues", "verdicts"):
                if name in value:
                    value[name] = redact_record(value[name])
            if agent_id != "A4":
                current = {item["id"] for item in context.evidence} | set(result.source_reads)
                accepted = [entry for entry in value["claims"] if entry["section"] in context.sections
                            and entry["evidence"] and set(entry["evidence"]) <= current]
                if sources is not None and agent_id in {"A1", "A2"}:
                    primary = {item["id"] for item in context.evidence if item["path"] == context.scope}
                    accepted = [entry for entry in accepted if primary.intersection(entry["evidence"])]
                    valid_dependencies = [edge for edge in value["dependencies"]
                                          if primary.intersection(edge["evidence"])
                                          and set(edge["evidence"]) <= current and edge["target"].strip()]
                    for edge in valid_dependencies:
                        edge["evidence"].sort(key=lambda key: key not in primary)
                    if len(valid_dependencies) != len(value["dependencies"]):
                        value["gaps"].append("Excluded dependencies without an in-scope original source citation.")
                    value["dependencies"] = valid_dependencies
                if len(accepted) != len(value["claims"]):
                    value["gaps"].append("Excluded model output outside this invocation's assigned sections or evidence.")
                value["claims"] = accepted
            if cache:
                store.put(key, encode(value))
            outputs.append(value)
            totals["requests"] += 1
            totals["model"] = result.model
            totals["input_tokens"] += result.input_tokens
            totals["output_tokens"] += result.output_tokens
    apply_cost(agent_id, totals)
    return outputs, totals, lifecycle["schema_version"]


def apply_cost(agent_id, totals):
    prefix = "FOUNDRY_REVIEW" if agent_id == "A4" and os.getenv("FOUNDRY_REVIEW_INPUT_USD_PER_M") else "FOUNDRY"
    input_rate = os.getenv(f"{prefix}_INPUT_USD_PER_M")
    output_rate = os.getenv(f"{prefix}_OUTPUT_USD_PER_M")
    if input_rate and output_rate:
        totals["estimated_cost"] = round((totals["input_tokens"] * float(input_rate) +
                                           totals["output_tokens"] * float(output_rate)) / 1e6, 6)


def dependency_claim(edge):
    target = f'{edge["target"]} · {edge["resolution"]}'
    if edge["resolved"]:
        target += f' · {edge["resolved"]}'
    return {"section": "dependencies", "text": f'{edge["category"]} · {target}',
            "evidence": edge["evidence"], "certainty": edge["certainty"]}


def consolidated_context(discovery, prior, feedback, sections, facts, source_first=False, batched=False):
    authored = local_author(discovery, prior, feedback, include_static=not source_first)
    if source_first:
        authored["claims"].extend(dependency_claim(edge) for output in prior for edge in output.get("dependencies", []))
        note_sections = {"overview": r"purpose|boundary|scope|support|application|limitation",
                         "batch": r"night|batch|restart|recover|reconcil|initializ|schedul",
                         "security": r"authoriz|permission|configuration|profile|authority",
                         "interfaces": r"inbound|outbound|encoding|ccsid|interface"}
        for section, pattern in note_sections.items():
            notes = [fact for fact in facts.values() if fact["category"] == "operations"
                     and re.search(pattern, fact["statement"], re.I)]
            authored["claims"].extend({"section": section, "text": redact_record(fact["statement"]),
                                       "evidence": [fact["id"]]} for fact in notes[:12])
        for entry in authored["claims"]:
            entry.setdefault("certainty", "observed")
    by_section = defaultdict(list)
    for entry in authored["claims"]:
        by_section[entry["section"]].append(entry)
    limit = 65000
    claims, references = [], {}
    per_section = max(1, limit // max(1, len(by_section)))
    for section in sections:
        size = 0
        for entry in by_section[section]:
            new = {key: facts[key] for key in entry["evidence"] if key in facts and key not in references}
            cost = len(encode(entry)) + sum(len(encode(row)) for row in new.values())
            if not (source_first or batched) and size + cost > per_section:
                break
            claims.append(entry)
            references.update(new)
            size += cost
    gaps = list(dict.fromkeys([*authored["gaps"], *discovery["gaps"]]))
    return AgentContext(evidence=list(references.values()), claims=claims, feedback=feedback,
                        sections=sections, scope="Consolidated application data points",
                        gaps=[gap[:300] for gap in gaps[:30]])


def documentation_batches(snapshot, sections, budget=13000, *, program_paths=(), sources=None, related=None):
    by_section = defaultdict(list)
    for claim in snapshot.claims:
        by_section[claim["section"]].append(claim)
    evidence = {row["id"]: row for row in snapshot.evidence}
    capabilities = list(dict.fromkeys(claim["feature"] for section in ("programs", "rules")
                                      for claim in by_section[section] if claim.get("feature")))[:35]
    overview_sections = ("programs", "inventory", "rules", "database", "batch", "interfaces", "screens", "risks")
    architecture_sections = ("programs", "structures", "database", "dependencies", "batch", "interfaces", "screens")
    supporting = {
        "overview": [claim for section in overview_sections for claim in by_section[section][:4]],
        "architecture": [claim for section in architecture_sections for claim in by_section[section][:4]],
    }
    for section in sections:
        claims = [*by_section[section], *supporting.get(section, [])]
        rows = [{"claim": claim, "evidence": [evidence[key] for key in claim["evidence"] if key in evidence]}
                for claim in claims]
        if section in {"programs", "rules"}:
            rows.sort(key=lambda row: (row["claim"].get("feature") or "").casefold())
        clusters = defaultdict(list)
        if program_paths and section == "programs":
            for row in rows:
                path = next((ref["path"] for ref in row["evidence"] if ref["path"] in program_paths), "")
                clusters[path].append(row)
        else:
            clusters[""] = rows
        if sources and section == "programs":
            for path in sorted(program_paths):
                clusters.setdefault(path, [])
        for path, cluster in (list(clusters.items()) or [("", [])]):
            support = []
            if sources and path:
                own = sources.spans(path)
                if own and len(encode(own)) <= 11000:
                    support = list(own)
                if path in (related or {}):
                    for member in related[path][:4]:
                        if member in sources.paths:
                            support.extend(sources.spans(member)[:1])
            for group in (list(batches(cluster, budget)) or [[]]):
                references = {entry["id"]: entry for row in group for entry in row["evidence"]}
                references.update((row["id"], row) for row in support)
                if sources and path and not group and not support and path in sources.paths:
                    for portion in batches(sources.spans(path), budget):
                        yield AgentContext(evidence=portion, claims=[], feedback=snapshot.feedback, sections=[section],
                                           scope=f"Application-level documentation for {TITLES[section]}. Primary member {path}.")
                    continue
                yield AgentContext(evidence=list(references.values()), claims=[row["claim"] for row in group],
                               feedback=snapshot.feedback, sections=[section], gaps=snapshot.gaps[:5],
                               capabilities=capabilities if section in {"overview", "architecture", "programs", "rules"} else [],
                               scope=f"Application-level documentation for {TITLES[section]}. "
                                     + (f"Primary member {path}. " if path else "")
                                     + "Write cohesive technical paragraphs. Group related findings by purpose.")


def source_contexts(discovery, sources, feedback, sections, agent_id):
    linked = {row["primary"]: row["related"] for row in discovery.get("analysis_groups", [])}
    hints = defaultdict(list)
    for fact in discovery["facts"]:
        if fact["category"] != "inventory":
            hints[fact["path"]].append(fact)
    for path in sources.index():
        if agent_id == "A1" and sources.paths[path]["kind"] in DDS:
            continue
        for group in batches(sources.spans(path), 6400):
            optional = [hint for hint in hints[path] if group[0]["start"] <= hint["start"] <= group[-1]["end"]][:6]
            yield AgentContext(evidence=group, claims=[], feedback=feedback, sections=sections, scope=path,
                               static_hints=optional, related_members=linked.get(path, [])[:8])


def contexts_for(agent_id, discovery, prior, feedback, sections, runtime=None, sources=None):
    facts = {fact["id"]: fact for fact in discovery["facts"]}
    if agent_id in {"A1", "A2"}:
        if sources is not None:
            yield from source_contexts(discovery, sources, feedback, sections, agent_id)
            return
        categories = (set(A1_SECTIONS) | {"operations", "program call"} if agent_id == "A1"
                      else set(A2_SECTIONS))
        by_path = defaultdict(list)
        for fact in facts.values():
            by_path[fact["path"]].append(fact)
        units = discovery.get("analysis_groups") or analysis_groups(discovery["inventory"], discovery["edges"])
        for unit in units:
            primary = [fact for fact in by_path[unit["primary"]] if fact["category"] in categories]
            related = []
            for path in unit["related"][:8]:
                context = [fact for fact in by_path[path]
                           if fact["category"] in categories or fact["category"] == "inventory"]
                related.extend(context[:2])
            for group in batches(primary, 7000):
                yield AgentContext(evidence=[*group, *related], claims=[], feedback=feedback,
                                   sections=sections, scope=unit["primary"])
        return
    if agent_id == "A3":
        if sources is not None:
            for output in prior:
                for item in [*output["claims"], *output.get("dependencies", [])]:
                    for key in item["evidence"]:
                        if key not in facts and (record := sources.resolve(key)):
                            facts[key] = {k: v for k, v in record.items() if k != "source"}
        snapshot = consolidated_context(discovery, prior, feedback, sections, facts, sources is not None,
                                        batched=runtime == "direct")
        if runtime == "direct":
            programs = {row["path"] for row in discovery["inventory"] if row["kind"] in PROGRAMS} if sources else ()
            yield from documentation_batches(snapshot, sections, 13000 if sources is not None else 8000,
                                             program_paths=programs, sources=sources,
                                             related={item["primary"]: item["related"] for item in discovery.get("analysis_groups", [])})
        else:
            yield snapshot
        return
    all_claims = [claim for result in prior for claim in result["claims"]]
    if sources is not None:
        for entry in all_claims:
            for key in entry["evidence"]:
                if key not in facts and (record := sources.resolve(key)):
                    facts[key] = record
        for group, refs in review_batches(all_claims, facts):
            yield AgentContext(evidence=refs, claims=group, feedback=feedback,
                               sections=list(dict.fromkeys(c["section"] for c in group)))
    else:
        for group in batches(all_claims, 3400):
            ids = dict.fromkeys(key for entry in group for key in entry["evidence"])
            yield AgentContext(evidence=[facts[key] for key in ids if key in facts],
                               claims=group, feedback=feedback, sections=list(dict.fromkeys(c["section"] for c in group)))


def collect_dependencies(outputs, sources):
    edges = {}
    for output in outputs:
        for candidate in output["dependencies"]:
            target = " ".join(candidate["target"].split())[:200]
            key = candidate["evidence"][0]
            span = sources.resolve(key)
            if not span or not target:
                continue
            resolved = candidate["target_path"]
            resolved = resolved if resolved in sources.paths and candidate["certainty"] == "observed" else ""
            edge = {"id": key, "path": span["path"], "start": span["start"], "target": target,
                    "resolved": resolved, "resolution": "export candidate" if resolved else "unresolved",
                    "category": candidate["category"], "certainty": candidate["certainty"] if resolved else "unresolved",
                    "evidence": list(dict.fromkeys(candidate["evidence"]))}
            edges[(key, edge["category"], target, resolved)] = edge
    return list(edges.values())


def run_agent(agent_id, discovery, prior, feedback, cache=None, sources=None, section=None):
    started = time.monotonic()
    profile, _, _, lifecycle = blueprint(agent_id)
    sections = [section] if section else profile["sections"]
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None, "model": None,
              "cache_hits": 0}
    schema_version = lifecycle["schema_version"]
    contract = output_contract(agent_id, sources is not None)
    if AGENT_RUNTIME == "direct":
        groups = contexts_for(agent_id, discovery, prior, feedback, sections, AGENT_RUNTIME, sources)
        first = next(groups, None)
        if first is None:
            first = AgentContext(evidence=[], claims=[], feedback=feedback, sections=sections,
                                 scope="No applicable source evidence or claims were discovered")
        groups = chain((first,), groups)
        outputs, totals, schema_version = asyncio.run(remote_analysis(agent_id, groups, cache, sources))
        key = "issues" if agent_id == "A4" else "claims"
        result = {k: [item for output in outputs for item in output[k]] for k in (key, "gaps")}
        if agent_id == "A3":
            fallback = local_author(discovery, prior, feedback, include_static=sources is None)
            if sources is not None:
                for entry in fallback["claims"]:
                    entry.setdefault("certainty", "observed")
            covered = {(entry["section"], evidence) for entry in result["claims"] for evidence in entry["evidence"]
                       if entry["section"] in sections}
            result["claims"].extend(entry for entry in fallback["claims"]
                                    if entry["section"] in sections
                                    and (sources is None or entry["section"] not in {"inventory", "programs", "rules"})
                                    and any((entry["section"], evidence) not in covered for evidence in entry["evidence"]))
            result["gaps"].extend(fallback["gaps"])
        if agent_id == "A4":
            result["verdicts"] = [verdict for output in outputs for verdict in output["verdicts"]]
            order = {claim["id"]: index for index, claim in enumerate(prior[0]["claims"])}
            for key in ("verdicts", "issues"):
                result[key].sort(key=lambda item: order[item["claim_id"]])
            baseline = local_review(discovery, prior[0], sources)
            result["issues"].extend(baseline["issues"])
            result["gaps"].extend(baseline["gaps"])
    elif agent_id in {"A1", "A2"}:
        result = local_analysis(agent_id, discovery, feedback)
    elif agent_id == "A3":
        result = local_author(discovery, prior, feedback)
    else:
        result = local_review(discovery, prior[0])
    if agent_id != "A4":
        result["claims"] = [entry for entry in result["claims"] if entry["section"] in sections]
    if sources is not None and agent_id in {"A1", "A2"}:
        result["dependencies"] = [edge for output in outputs for edge in output["dependencies"]]
    result = contract.model_validate(result).model_dump()
    if agent_id != "A4":
        known = {f["id"] for f in discovery["facts"]
                 if sources is None or agent_id == "A3" and f["category"] == "inventory"}
        if sources is not None:
            known.update(key for entry in result["claims"] for key in entry["evidence"] if sources.resolve(key))
        elif agent_id == "A3":
            known &= {key for option in [*prior, local_author(discovery, [], "")]
                      for entry in option["claims"] for key in entry["evidence"]}
        filtered = []
        for entry in result["claims"]:
            if entry["section"] not in sections or not entry["evidence"] or not set(entry["evidence"]) <= known:
                result["gaps"].append(f"Excluded one {agent_id} claim with invalid section or evidence.")
                continue
            filtered.append(entry)
        result["claims"] = [{**entry, "id": f"{agent_id}-{n:05}"} for n, entry in enumerate(filtered, 1)]
        if sources is not None and agent_id in {"A1", "A2"}:
            result["dependencies"] = collect_dependencies([result], sources)
            if agent_id == "A2":
                result["gaps"].append("Runtime library lists, overrides, and external object bindings require confirmation.")
        if sources is not None and agent_id == "A3" and "dependencies" in sections:
            by_claim = {(entry["text"], tuple(entry["evidence"])): entry["id"] for entry in result["claims"]}
            edges = {}
            for output in prior:
                for edge in output.get("dependencies", []):
                    entry = dependency_claim(edge)
                    key = (entry["text"], tuple(entry["evidence"]))
                    if key not in by_claim:
                        by_claim[key] = f"A3-{len(result['claims']) + 1:05}"
                        result["claims"].append({**entry, "id": by_claim[key]})
                    edges[key] = {**edge, "claim_id": by_claim[key]}
            result["source_edges"] = list(edges.values())
    result["gaps"] = list(dict.fromkeys(result["gaps"]))
    result["metrics"] = {**totals, "agent": agent_id, "blueprint": profile["version"], "schema": schema_version,
                         "runtime": DIRECT_RUNTIME if AGENT_RUNTIME == "direct" else "Deterministic local runner",
                         "duration_ms": round((time.monotonic() - started) * 1000)}
    record("agent.duration", result["metrics"]["duration_ms"], {"agent": agent_id}, unit="ms")
    record("agent.input_tokens", totals["input_tokens"], {"agent": agent_id}, kind="counter")
    record("agent.output_tokens", totals["output_tokens"], {"agent": agent_id}, kind="counter")
    record("agent.estimated_cost", totals["estimated_cost"], {"agent": agent_id}, unit="USD", kind="counter")
    return result


def repair_qualified_claims(discovery, draft, review, cache, sources):
    """Give one bounded pass to material qualified observations, then independently review revisions."""
    verdicts = verdicts_for(review)
    by_section = defaultdict(list)
    for claim in draft["claims"]:
        verdict = verdicts.get(claim["id"])
        if (verdict and (verdict["status"] in {"unsupported", "contradictory"} or
                         verdict["status"] == "qualified" and claim.get("certainty") == "observed")
                and claim["section"] in {
                    "overview", "architecture", "programs", "rules", "batch", "interfaces", "security"}):
            by_section[claim["section"]].append((claim, verdict["reason"]))
    paths = set()
    items = []
    for section in ("programs", "rules", "batch", "interfaces", "security", "overview", "architecture"):
        selected = 0
        for item in by_section[section]:
            claim = item[0]
            primary = next((ref["path"] for key in claim["evidence"] if (ref := sources.resolve(key))), None)
            if not primary or (section, primary) in paths:
                continue
            paths.add((section, primary))
            items.append(item)
            selected += 1
            if selected >= (3 if section in {"programs", "rules"} else 1):
                break
    contexts, originals = [], []
    for claim, reason in items:
        evidence = [ref for key in claim["evidence"] if (ref := sources.resolve(key))]
        if not evidence:
            continue
        primary = evidence[0]
        neighbors = sources.spans(primary["path"])
        evidence = list({ref["id"]: ref for ref in [*evidence, *(ref for ref in neighbors
                         if primary["start"] - 12 <= ref["end"] and ref["start"] <= primary["end"] + 12)]}.values())
        originals.append(claim)
        contexts.append(AgentContext(evidence=evidence, claims=[claim], feedback=reason,
                                     sections=[claim["section"]], scope="Revise one qualified claim"))
    if not contexts:
        return review
    try:
        responses, rewrite_metrics, _ = asyncio.run(remote_analysis("A3", contexts, cache, sources))
    except DirectModelError:
        return {**review, "repair_metrics": {"attempted": len(contexts), "accepted": 0, "status": "rewrite failed"}}
    revisions = {}
    for previous, response in zip(originals, responses, strict=True):
        candidates = response["claims"]
        if len(candidates) == 1 and candidates[0]["text"].strip() != previous["text"].strip():
            candidate = candidates[0]
            revisions[previous["id"]] = {**candidate, "id": previous["id"]}
    if not revisions:
        return {**review, "repair_metrics": {"attempted": len(contexts), "accepted": 0, "A3": rewrite_metrics}}
    try:
        followup = run_agent("A4", discovery, [{"claims": list(revisions.values())}], "", cache, sources)
    except DirectModelError:
        return {**review, "repair_metrics": {"attempted": len(contexts), "accepted": 0,
                                              "status": "re-review failed", "A3": rewrite_metrics}}
    followup_verdicts = verdicts_for(followup)
    followup_blocked = {issue["claim_id"] for issue in followup["issues"] if issue["severity"].casefold() == "blocking"}
    accepted = {ident: claim for ident, claim in revisions.items() if ident not in followup_blocked
                and (verdict := followup_verdicts.get(ident)) and
                (verdict["status"] == "supported" or verdict["status"] == "qualified" and claim["certainty"] != "observed")}
    return {**review, "repaired_claims": accepted,
            "issues": [item for item in review["issues"] if item["claim_id"] not in accepted]
                      + [item for item in followup["issues"] if item["claim_id"] in accepted],
            "verdicts": [row for row in review.get("verdicts", []) if row["claim_id"] not in accepted]
                        + [followup_verdicts[ident] for ident in accepted],
            "repair_metrics": {"attempted": len(contexts), "accepted": len(accepted),
                               "A3": rewrite_metrics, "A4": followup["metrics"]}}
