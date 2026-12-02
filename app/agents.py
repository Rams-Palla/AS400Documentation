import asyncio
import json
import os
import time
from collections import Counter, defaultdict
from contextlib import AsyncExitStack
from functools import lru_cache
from itertools import chain
from math import ceil

from pydantic import BaseModel, ConfigDict, Field

from .config import AGENT_RUNTIME, ROOT
from .direct import ROLES, RUNTIME as DIRECT_RUNTIME, DirectAgent, DirectModelError, direct_settings
from .discovery import analysis_groups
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


class ReviewIssue(Contract):
    claim_id: str
    severity: str
    reason: str


class ReviewOutput(Contract):
    issues: list[ReviewIssue]
    gaps: list[str]


class AgentContext(Contract):
    evidence: list[dict]
    claims: list[dict]
    feedback: str
    sections: list[str]
    scope: str = ""
    gaps: list[str] = Field(default_factory=list)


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


def local_author(discovery, analyses, feedback):
    claims = []
    seen = set()
    for output in analyses:
        for entry in output["claims"]:
            key = (entry["section"], entry["text"], tuple(entry["evidence"]))
            if key not in seen:
                seen.add(key)
                claims.append({k: entry[k] for k in ("section", "text", "evidence")})
    facts = {fact["path"]: fact for fact in discovery["facts"] if fact["category"] == "inventory"}
    for item in discovery["inventory"]:
        path = item["path"]
        if path in facts:
            claims.append(claim("inventory",
                                f'{item["member"]} · {item["kind"]} · {item["source_area"] or "export root"} · {item["encoding"]}',
                                facts[path]))
    for edge in discovery["edges"]:
        if edge["resolution"] == "unresolved":
            claims.append({"section": "risks", "text": f'{edge["target"]} · {edge["category"]} has no member match in the export.',
                           "evidence": [edge["id"]]})
    return {"claims": claims, "gaps": list(dict.fromkeys(gap for out in analyses for gap in out["gaps"]))}


def local_review(discovery, draft):
    evidence = {row["id"]: row for row in discovery["facts"]}
    claims = draft["claims"]
    issues = []
    for entry in claims:
        refs = [evidence.get(key) for key in entry["evidence"]]
        if not refs or any(ref is None for ref in refs):
            issues.append({"claim_id": entry["id"], "severity": "blocking", "reason": "Missing or unknown evidence identifier."})
        elif entry["section"] in {"rules", "batch", "screens"} and not any(
                ref["category"] in {"logic", "branch rule", "batch", "screen", "configuration", "program call"} for ref in refs):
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


async def remote_analysis(agent_id, contexts, cache=None):
    settings = direct_settings()
    lifecycle = blueprint(agent_id)[3]
    schema = ReviewOutput if agent_id == "A4" else AnalysisOutput
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None,
              "model": settings["review" if agent_id == "A4" else "primary"], "cache_hits": 0}
    rate = int(os.getenv("FOUNDRY_TPM_PER_LANE", "18000"))
    remaining = 0.0
    outputs = []
    async with AsyncExitStack() as resources:
        agent = None
        for batch_number, context in enumerate(contexts, 1):
            payload = context.model_dump(mode="json")
            payload_bytes = encode(payload)
            if cache:
                store, folder = cache
                fingerprint = digest(encode([agent_id, "direct", settings, schema.model_json_schema(), payload]))
                key = f"{folder}/{agent_id}/{fingerprint}.json"
                if store.exists(key):
                    outputs.append(schema.model_validate_json(store.read(key)).model_dump())
                    totals["cache_hits"] += 1
                    continue
            if agent is None:
                agent = await resources.enter_async_context(DirectAgent(agent_id, settings))
            estimate = ceil(len(payload_bytes) / 3) + 3000
            await asyncio.sleep(max(0, remaining - time.monotonic()))
            remaining = time.monotonic() + 60 * estimate / rate
            record("agent.model_runs", 1, {"agent": agent_id}, kind="counter")
            try:
                result = await agent.invoke(payload)
            except DirectModelError as exc:
                raise DirectModelError(f"Batch {batch_number}: {exc}") from exc
            value = schema.model_validate(result.data).model_dump()
            if agent_id != "A4":
                current = {item["id"] for item in context.evidence}
                accepted = [entry for entry in value["claims"] if entry["section"] in context.sections
                            and entry["evidence"] and set(entry["evidence"]) <= current]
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
    prefix = "FOUNDRY_REVIEW" if agent_id == "A4" and os.getenv("FOUNDRY_REVIEW_INPUT_USD_PER_M") else "FOUNDRY"
    input_rate = os.getenv(f"{prefix}_INPUT_USD_PER_M")
    output_rate = os.getenv(f"{prefix}_OUTPUT_USD_PER_M")
    if input_rate and output_rate:
        totals["estimated_cost"] = round((totals["input_tokens"] * float(input_rate) +
                                           totals["output_tokens"] * float(output_rate)) / 1e6, 6)
    return outputs, totals, lifecycle["schema_version"]


def consolidated_context(discovery, prior, feedback, sections, facts):
    authored = local_author(discovery, prior, feedback)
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
            if size + cost > per_section:
                break
            claims.append(entry)
            references.update(new)
            size += cost
    gaps = list(dict.fromkeys([*authored["gaps"], *discovery["gaps"]]))
    return AgentContext(evidence=list(references.values()), claims=claims, feedback=feedback,
                        sections=sections, scope="Consolidated application data points",
                        gaps=[gap[:300] for gap in gaps[:30]])


def documentation_batches(snapshot, sections):
    by_section = defaultdict(list)
    for claim in snapshot.claims:
        by_section[claim["section"]].append(claim)
    evidence = {row["id"]: row for row in snapshot.evidence}
    overview_sections = ("programs", "inventory", "rules", "database", "batch", "interfaces", "screens", "risks")
    architecture_sections = ("programs", "structures", "database", "dependencies", "batch", "interfaces", "screens")
    supporting = {
        "overview": [claim for section in overview_sections for claim in by_section[section][:1]],
        "architecture": [claim for section in architecture_sections for claim in by_section[section][:1]],
    }
    for section in sections:
        claims = [*by_section[section], *supporting.get(section, [])]
        rows = [{"claim": claim, "evidence": [evidence[key] for key in claim["evidence"] if key in evidence]}
                for claim in claims]
        for group in list(batches(rows, 5400)) or [[]]:
            references = {entry["id"]: entry for row in group for entry in row["evidence"]}
            yield AgentContext(evidence=list(references.values()), claims=[row["claim"] for row in group],
                               feedback=snapshot.feedback, sections=[section], gaps=snapshot.gaps[:5],
                               scope=f"Application-level documentation for {TITLES[section]}. "
                                     "Return at most eight concise, complete data points for this section.")


def contexts_for(agent_id, discovery, prior, feedback, sections, runtime=None):
    facts = {fact["id"]: fact for fact in discovery["facts"]}
    if agent_id in {"A1", "A2"}:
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
        snapshot = consolidated_context(discovery, prior, feedback, sections, facts)
        if runtime == "direct":
            yield from documentation_batches(snapshot, sections)
        else:
            yield snapshot
        return
    all_claims = [claim for result in prior for claim in result["claims"]]
    for group in batches(all_claims, 3400):
        ids = dict.fromkeys(key for entry in group for key in entry["evidence"])
        yield AgentContext(evidence=[facts[key] for key in ids if key in facts],
                           claims=group, feedback=feedback, sections=list(dict.fromkeys(c["section"] for c in group)))


def run_agent(agent_id, discovery, prior, feedback, cache=None):
    started = time.monotonic()
    profile, _, _, lifecycle = blueprint(agent_id)
    sections = profile["sections"]
    totals = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost": None, "model": None,
              "cache_hits": 0}
    schema_version = lifecycle["schema_version"]
    contract = ReviewOutput if agent_id == "A4" else AnalysisOutput
    if AGENT_RUNTIME == "direct":
        groups = contexts_for(agent_id, discovery, prior, feedback, sections, AGENT_RUNTIME)
        first = next(groups, None)
        if first is None:
            first = AgentContext(evidence=[], claims=[], feedback=feedback, sections=sections,
                                 scope="No applicable source evidence or claims were discovered")
        groups = chain((first,), groups)
        outputs, totals, schema_version = asyncio.run(remote_analysis(agent_id, groups, cache))
        key = "issues" if agent_id == "A4" else "claims"
        result = {k: [item for output in outputs for item in output[k]] for k in (key, "gaps")}
        if agent_id == "A3":
            fallback = local_author(discovery, prior, feedback)
            covered = {(entry["section"], evidence) for entry in result["claims"] for evidence in entry["evidence"]
                       if entry["section"] in sections}
            result["claims"].extend(entry for entry in fallback["claims"]
                                    if any((entry["section"], evidence) not in covered for evidence in entry["evidence"]))
            result["gaps"].extend(fallback["gaps"])
        if agent_id == "A4":
            baseline = local_review(discovery, prior[0])
            result["issues"].extend(baseline["issues"])
            result["gaps"].extend(baseline["gaps"])
    elif agent_id in {"A1", "A2"}:
        result = local_analysis(agent_id, discovery, feedback)
    elif agent_id == "A3":
        result = local_author(discovery, prior, feedback)
    else:
        result = local_review(discovery, prior[0])
    result = contract.model_validate(result).model_dump()
    if agent_id != "A4":
        known = {f["id"] for f in discovery["facts"]}
        if agent_id == "A3":
            known &= {key for option in [*prior, local_author(discovery, [], "")]
                      for entry in option["claims"] for key in entry["evidence"]}
        filtered = []
        for entry in result["claims"]:
            if entry["section"] not in sections or not entry["evidence"] or not set(entry["evidence"]) <= known:
                result["gaps"].append(f"Excluded one {agent_id} claim with invalid section or evidence.")
                continue
            filtered.append(entry)
        result["claims"] = [{**entry, "id": f"{agent_id}-{n:05}"} for n, entry in enumerate(filtered, 1)]
    result["gaps"] = list(dict.fromkeys(result["gaps"]))
    result["metrics"] = {**totals, "agent": agent_id, "blueprint": profile["version"], "schema": schema_version,
                         "runtime": DIRECT_RUNTIME if AGENT_RUNTIME == "direct" else "Deterministic local runner",
                         "duration_ms": round((time.monotonic() - started) * 1000)}
    record("agent.duration", result["metrics"]["duration_ms"], {"agent": agent_id}, unit="ms")
    record("agent.input_tokens", totals["input_tokens"], {"agent": agent_id}, kind="counter")
    record("agent.output_tokens", totals["output_tokens"], {"agent": agent_id}, kind="counter")
    record("agent.estimated_cost", totals["estimated_cost"], {"agent": agent_id}, unit="USD", kind="counter")
    return result
