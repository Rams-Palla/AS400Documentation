import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

from .agents import blueprint, output_contract, recover_omissions, repair_qualified_claims, run_agent
from .assembly import assemble, package
from .completeness import supported_entries
from .config import AGENT_RUNTIME, MODE
from .direct import DirectModelError, direct_settings
from .discovery import discover, unpack
from .evidence_review import related, review_signature
from .review import approval_ready, feedback_item, feedback_text
from .rework import recommend
from .source_evidence import SourceEvidence
from .store import Conflict, digest, encode
from .telemetry import record

PHASES = ["ingestion", "discovery", "analysis", "documentation", "evidence", "assembly", "publication"]
DEFAULT_GATES = ["assembly"]
MAX_ATTEMPTS = 3


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def event(run, action, actor="system", **detail):
    run["history"].append({"time": timestamp(), "action": action, "actor": actor, **detail})


def new_project(name, description, actor):
    return {"id": uuid4().hex, "name": name, "description": description, "created": timestamp(),
            "created_by": actor, "source": None, "runs": [], "releases": []}


def current(project):
    return project["runs"][-1] if project["runs"] else None


def by_run(project, run_id):
    return next(run for run in project["runs"] if run["id"] == run_id)


def add_source(store, project_id, file_name, data, origin, actor):
    project = store.get(project_id)
    if current(project) and current(project)["status"] not in {"published", "cancelled", "failed"}:
        raise Conflict("Finish or cancel the current run before replacing its source.")
    contents = unpack(data)
    sha = digest(data)
    key = f"{project_id}/sources/{sha}.zip"
    store.put(key, data)
    source = {"name": file_name, "key": key, "sha256": sha, "origin": origin, "bytes": len(data),
              "files": len(contents), "uploaded": timestamp(), "uploaded_by": actor}
    def apply(p):
        if current(p) and current(p)["status"] not in {"published", "cancelled", "failed"}:
            raise Conflict("Run state changed. Finish or cancel it before replacing source.")
        p["source"] = source
    return store.edit(project_id, apply)


def add_run(store, project_id, gates, actor, source_sha=None):
    gates = list(dict.fromkeys([*gates, *DEFAULT_GATES]))
    model_config = {"direct_model": direct_settings()} if MODE == "local" and AGENT_RUNTIME == "direct" else {}
    def change(p):
        if not p["source"]:
            raise Conflict("Add an approved source archive first.")
        if source_sha is not None and source_sha != p["source"]["sha256"]:
            raise Conflict("The source snapshot changed before the run was created. Retry using the intended source.")
        if current(p) and current(p)["status"] not in {"published", "cancelled", "failed", "dispatch_failed"}:
            raise Conflict("An execution is already active.")
        run = {"id": uuid4().hex, "created": timestamp(), "finished": None, "status": "queued",
               "phase": 0, "revision": 1, "attempt": 0, "source": p["source"], "gates": gates,
               "artifacts": {}, "versions": [], "approvals": {}, "history": [], "feedback": {},
               "error": None, "quality": {}, "dispatch": "pending", "agent_runtime": AGENT_RUNTIME,
               "analysis_input": "source-v1" if AGENT_RUNTIME == "direct" else "facts-v1", **model_config}
        event(run, "run_started", actor)
        p["runs"].append(run)
    return store.edit(project_id, change)


def set_dispatch(store, project_id, run_id, outcome):
    def change(p):
        run = by_run(p, run_id)
        run["dispatch"] = outcome
        if outcome == "failed" and run["status"] == "queued":
            run["status"] = "dispatch_failed"
        if outcome == "sent" and run["status"] == "dispatch_failed":
            run["status"] = "queued"
    return store.edit(project_id, change)


def run_agent_runtime(run):
    return run.get("agent_runtime", "foundry" if run.get("hosted_release") else "deterministic")


def check_run_runtime(run):
    expected = run_agent_runtime(run)
    if expected == "foundry":
        raise Conflict("This historical Hosted Agent run is available for inspection and export. Start a new direct run to reprocess it.")
    if expected != AGENT_RUNTIME:
        raise Conflict(f"This run uses AGENT_RUNTIME={expected}. Restore that setting or start a new run.")
    if expected == "direct" and run.get("direct_model") and direct_settings() != run["direct_model"]:
        raise Conflict("Restore the run's Azure model endpoint and deployments or start a new run.")


def start_step(store, project_id, run_id):
    def change(p):
        run = by_run(p, run_id)
        if current(p)["id"] != run_id or run["status"] != "queued":
            return
        check_run_runtime(run)
        if AGENT_RUNTIME == "direct" and "direct_model" not in run:
            run["direct_model"] = direct_settings()
        run["status"] = "running"
        run["error"] = None
        run["attempt"] += 1
        event(run, "phase_started", phase=PHASES[run["phase"]], attempt=run["attempt"],
              revision=run["revision"])
    p = store.edit(project_id, change)
    run = by_run(p, run_id)
    if current(p)["id"] == run_id and run["status"] == "running":
        return {"project_id": project_id, "run_id": run_id, "phase": PHASES[run["phase"]],
                "revision": run["revision"], "attempt": run["attempt"]}
    return None


def read_json(store, key):
    return json.loads(store.read(key))


def phase_key(task):
    return f'{task["project_id"]}/{task["run_id"]}/v{task["revision"]}/{task["phase"]}/{task["attempt"]}'


def get_input(store, run, phase):
    return read_json(store, run["artifacts"][phase]["key"])


def execute(store, task, agent=None):
    phase = task["phase"]
    base = phase_key(task)
    output_key = base + (f"/{agent}.json" if agent else "/result.json")
    if store.exists(output_key):
        stored = read_json(store, output_key)
        stored.pop("result", None)
        return stored
    project = store.get(task["project_id"])
    run = by_run(project, task["run_id"])
    if phase in {"analysis", "documentation", "evidence"}:
        check_run_runtime(run)
    discovery = None
    sources = None
    if phase in {"documentation", "evidence", "assembly"} or phase == "analysis" and agent:
        discovery = get_input(store, run, "discovery")
        if run.get("analysis_input") == "source-v1":
            sources = SourceEvidence(store.read(run["source"]["key"]), discovery)
    started = time.monotonic()
    cache = (store, f'{task["project_id"]}/analysis-cache')
    feedback = "\n".join(text for phase_name, text in run["feedback"].items()
                         if PHASES.index(phase_name) <= PHASES.index(phase))
    runtime = {}
    quality = {}
    bundle = None
    if phase == "ingestion":
        contents = unpack(store.read(run["source"]["key"]))
        result = {"source": run["source"], "validated_files": len(contents)}
    elif phase == "discovery":
        result = discover(store.read(run["source"]["key"]))
        record("discovery.files", len(result["inventory"]))
    elif phase == "analysis" and agent:
        result = run_agent(agent, discovery, [], feedback, cache, sources)
        runtime = result["metrics"]
    elif phase == "analysis":
        result = {name: read_json(store, base + f"/{name}-data.json")
                  for name in ("A1", "A2")}
        runtime = {name: result[name]["metrics"] for name in result}
    elif phase in {"documentation", "evidence"}:
        if phase == "documentation":
            prior = get_input(store, run, "analysis")
            selected = run.get("documentation_rework")
            preceding = read_json(store, selected["key"]) if selected else None
            inputs = [prior["A1"], prior["A2"]]
            if (sources is not None and selected and selected["section"] in {"overview", "architecture"}
                    and selected.get("review_key")):
                reviewed = read_json(store, selected["review_key"])
                inputs.insert(0, {"claims": supported_entries(preceding, reviewed), "gaps": []})
            result = run_agent("A3", discovery, inputs, feedback, cache, sources,
                               section=selected["section"] if selected else None)
            if selected:
                fresh_claims = result["claims"]
                ids = {entry["id"]: f'R{run["revision"]}-{entry["id"]}' for entry in fresh_claims}
                result["claims"] = [
                    *(entry for entry in preceding["claims"] if entry["section"] != selected["section"]),
                    *({**entry, "id": ids[entry["id"]]} for entry in fresh_claims),
                ]
                result["gaps"] = list(dict.fromkeys([*preceding["gaps"], *result["gaps"]]))
                if selected["section"] == "dependencies":
                    result["source_edges"] = [{**edge, "claim_id": ids[edge["claim_id"]]}
                                              for edge in result.get("source_edges", [])]
                elif "source_edges" in preceding:
                    result["source_edges"] = preceding["source_edges"]
        else:
            draft = get_input(store, run, "documentation")
            selected = run.get("documentation_rework")
            preceding = read_json(store, selected["review_key"]) if selected and selected.get("review_key") else None
            direct_review = run_agent_runtime(run) == "direct"
            if preceding and direct_review:
                signature = review_signature(direct_settings(), blueprint("A4"),
                                             output_contract("A4", sources is not None), sources)
                if preceding["metrics"].get("review_signature") != signature:
                    preceding = None
            if preceding:
                target = selected["section"]
                earlier_additions = [entry for entry in preceding.get("added_claims", []) if entry["section"] != target]
                combined_claims = [*draft["claims"], *earlier_additions]
                changed = [entry for entry in draft["claims"] if entry["section"] == target]
                review_scope = changed
                if direct_review:
                    previous_draft = read_json(store, selected["key"])
                    replaced = [entry for entry in previous_draft["claims"] if entry["section"] == target]
                    prior_repairs = preceding.get("repaired_claims", {})
                    revised_context = [*changed, *replaced, *(prior_repairs[entry["id"]] for entry in replaced
                                                               if entry["id"] in prior_repairs)]
                    review_scope = [entry for entry in combined_claims if entry["section"] == target or
                                    any(related(prior_repairs.get(entry["id"], entry), other) or related(entry, other)
                                        for other in revised_context)]
                result = run_agent("A4", discovery, [{**draft, "claims": review_scope}], feedback, cache, sources)
                kept = {entry["id"] for entry in combined_claims} - {entry["id"] for entry in review_scope}
                result["added_claims"] = earlier_additions
                result["issues"] = [*(item for item in preceding["issues"] if item["claim_id"] in kept),
                                    *result["issues"]]
                result["verdicts"] = [*(item for item in preceding.get("verdicts", []) if item["claim_id"] in kept),
                                      *result.get("verdicts", [])]
                if direct_review:
                    result["repaired_claims"] = {ident: value for ident, value in prior_repairs.items() if ident in kept}
                    result["metrics"]["retained_verdicts"] = sum(
                        item["claim_id"] in kept for item in preceding.get("verdicts", []))
                result["gaps"] = list(dict.fromkeys([*preceding["gaps"], *result["gaps"]]))
            else:
                result = run_agent("A4", discovery, [draft], feedback, cache, sources)
                if sources is not None and direct_review:
                    result = repair_qualified_claims(discovery, draft, result, cache, sources)
                    analysis = get_input(store, run, "analysis")
                    result = recover_omissions(discovery, draft, result, cache, sources, analysis.values())
        runtime = result["metrics"]
    elif phase == "assembly":
        snapshot = sources or SourceEvidence(store.read(run["source"]["key"]), discovery)
        analysis = get_input(store, run, "analysis")
        provenance = {"run_id": run["id"], "revision": run["revision"], "source_name": run["source"]["name"],
                      "snapshot_files": run["source"]["files"], "runtime": run_agent_runtime(run),
                      "source_uploaded": run["source"]["uploaded"], "sme_status": "pending"}
        result = assemble(project, discovery, get_input(store, run, "documentation"),
                          get_input(store, run, "evidence"), sources, snapshot,
                          provenance=provenance, analysis=analysis)
        if run_agent_runtime(run) == "direct":
            provenance = {**run["artifacts"]["analysis"]["runtime"],
                          "A3": run["artifacts"]["documentation"]["runtime"],
                          "A4": run["artifacts"]["evidence"]["runtime"]}
            result["quality"]["model_execution"] = {"runtime": "direct", "roles": provenance}
        rendered = package(result, snapshot)
        bundle = base + "/documentation.zip"
        store.put(bundle, rendered)
        quality = result["quality"]
        record("documentation.coverage", quality["coverage_percent"], unit="%")
        record("documentation.traceability", quality["verified_citations_percent"], unit="%")
        record("documentation.retention", quality["quality_score"], unit="%")
    elif phase == "publication":
        draft = run["artifacts"]["assembly"]
        approval = run["approvals"].get("assembly")
        if not approval or approval["key"] != draft["key"]:
            raise Conflict("Current documentation version requires SME approval.")
        archive = store.read(draft["bundle"])
        key = f'{task["project_id"]}/releases/{task["run_id"]}-v{draft["revision"]}.zip'
        store.put(key, archive)
        result = {"id": f'{task["run_id"]}-v{draft["revision"]}', "label": f'Version {draft["revision"]}',
                  "bundle": key, "sha256": digest(archive), "approved_by": approval["actor"],
                  "approved_at": approval["time"], "published_at": timestamp(), "quality": run["quality"]}
    else:
        raise ValueError("Unknown workflow phase.")
    data_key = base + (f"/{agent}-data.json" if agent else "/artifact.json")
    store.put(data_key, encode(result))
    output = {"key": data_key, "bundle": bundle, "runtime": runtime, "quality": quality,
              "duration_ms": round((time.monotonic() - started) * 1000)}
    if phase == "publication":
        output["release"] = result
    store.put(output_key, encode(output))
    return read_json(store, output_key)


def commit(store, task, output=None, error=None):
    project_id = task["project_id"]
    phase = task["phase"]
    def change(p):
        run = by_run(p, task["run_id"])
        active = (run["status"], PHASES[run["phase"]], run["revision"], run["attempt"])
        expected = ("running", phase, task["revision"], task["attempt"])
        if active != expected:
            return
        if error:
            run["error"] = error
            run["status"] = "queued" if run["attempt"] < MAX_ATTEMPTS else "failed"
            if run["status"] == "failed":
                run["finished"] = timestamp()
            event(run, "phase_failed", phase=phase, attempt=run["attempt"], error=error)
            return
        version = {k: v for k, v in output.items() if k not in {"release"}}
        version.update({"phase": phase, "revision": task["revision"], "created": timestamp()})
        run["artifacts"][phase] = version
        run["versions"].append(version)
        event(run, "phase_completed", phase=phase, revision=task["revision"], duration_ms=output["duration_ms"])
        run["attempt"] = 0
        run["error"] = None
        if phase == "publication":
            if all(item["id"] != output["release"]["id"] for item in p["releases"]):
                p["releases"].append(output["release"])
            run["status"] = "published"
            run["finished"] = timestamp()
        elif phase == "assembly":
            run["quality"] = output["quality"]
            run["status"] = "awaiting_review"
        elif phase in run["gates"]:
            run["status"] = "awaiting_review"
        else:
            run["phase"] += 1
            run["status"] = "queued"
    run = by_run(store.edit(project_id, change), task["run_id"])
    if error:
        record("workflow.failures", 1, {"phase": phase}, kind="counter")
    else:
        record("workflow.phase_duration", output["duration_ms"], {"phase": phase}, unit="ms")
        if phase == "publication" and run["status"] == "published":
            elapsed = datetime.fromisoformat(run["finished"]) - datetime.fromisoformat(run["created"])
            record("workflow.duration", elapsed.total_seconds(), unit="s")
    return run["status"]


def command(store, project_id, run_id, action, phase, feedback, actor, expected_revision, expected_phase, command_id,
            routing="manual", review=None, feedback_ids=None, section=None):
    route = {}
    if feedback_ids:
        if action not in {"rerun", "request_changes"}:
            raise Conflict("Feedback references are valid only for rework.")
        project = store.get(project_id)
        run = by_run(project, run_id)
        if any(h.get("command_id") == command_id for h in run["history"]):
            return project
        selected = [feedback_item(run, key)[1] for key in feedback_ids]
        feedback = feedback_text(selected)
        engineering = [item for item in selected if item["lane"] == "engineering"]
        if engineering and (routing != "manual" or phase is None):
            raise Conflict("Select a phase manually for engineering feedback.")
        if any(not item.get("addressed") or PHASES.index(phase) > PHASES.index(item["phase"])
               for item in engineering):
            raise Conflict("Record the engineering change and rerun from its required phase or earlier.")
        route["feedback_ids"] = feedback_ids
    if routing == "feedback":
        if phase is not None or action not in {"rerun", "request_changes"}:
            raise Conflict("Feedback routing requires a rework action without a manually selected phase.")
        project = store.get(project_id)
        run = by_run(project, run_id)
        if any(h.get("command_id") == command_id for h in run["history"]):
            return project
        if (current(project)["id"] != run_id or run["revision"] != expected_revision
                or PHASES[run["phase"]] != expected_phase):
            raise Conflict("Run changed. Reload and review the current version.")
        if run["status"] in {"running", "dispatch_failed"}:
            raise Conflict("Wait for the current phase or cancel the run before rework.")
        check_run_runtime(run)
        phase, automatic = recommend(feedback, PHASES[:min(run["phase"] + 1, len(PHASES) - 1)])
        route.update(automatic)

    def change(p):
        run = by_run(p, run_id)
        if current(p)["id"] != run_id:
            raise Conflict("Only the current run can be changed.")
        if any(h.get("command_id") == command_id for h in run["history"]):
            return
        if action in {"approve", "publish", "retry", "rerun", "reject", "request_changes", "restart"}:
            check_run_runtime(run)
        index = run["phase"]
        active = PHASES[index]
        if run["revision"] != expected_revision or active != expected_phase:
            raise Conflict("Run changed. Reload and review the current version.")
        status = run["status"]
        if action == "record_feedback":
            if not isinstance(review, dict) or not review.get("draft_revision") or not review.get("items"):
                raise Conflict("A draft revision and structured feedback items are required.")
            draft = run["artifacts"].get("assembly")
            if status != "awaiting_review" or not draft or active != "assembly" or draft["revision"] != review["draft_revision"]:
                raise Conflict("Submit feedback against the draft currently awaiting review.")
            run.setdefault("review_feedback", []).append({**review, "actor": actor, "time": timestamp(),
                                                          "draft_key": draft["key"]})
        elif action == "address_feedback":
            if not isinstance(review, dict) or not review.get("id") or not review.get("change_ref"):
                raise Conflict("An engineering item ID and change reference are required.")
            packet, item = feedback_item(run, review["id"])
            critical_agent = item["lane"] == "agent" and item.get("severity") == "critical"
            if status != "awaiting_review" or not (item["lane"] == "engineering" or critical_agent) or item.get("addressed"):
                raise Conflict("Only open engineering or critical agent feedback on a draft awaiting review can be addressed.")
            if critical_agent and not any(item["id"] in row.get("feedback_ids", [])
                                          and packet["draft_revision"] < row["revision"] <= run["revision"]
                                          for row in run["history"]):
                raise Conflict("Re-execute the critical agent finding before recording its disposition.")
            item["addressed"] = {"revision": run["revision"], "actor": actor,
                                 "change_ref": review["change_ref"], "time": timestamp()}
            item["disposition"] = "addressed"
        elif action == "cancel":
            if status in {"published", "cancelled"}:
                raise Conflict("Run is already closed.")
            run["status"] = "cancelled"
            run["finished"] = timestamp()
        elif action == "approve":
            if status != "awaiting_review":
                raise Conflict("No phase is awaiting review.")
            draft = run["artifacts"][active]
            if active == "assembly":
                approval_ready(run, draft)
            run["approvals"][active] = {"key": draft["key"], "actor": actor, "time": timestamp()}
            run["phase"] += 1
            run["status"] = "awaiting_publication" if active == "assembly" else "queued"
        elif action == "record_rejection":
            if status != "awaiting_review" or not feedback.strip():
                raise Conflict("Only a draft awaiting review can be rejected with feedback.")
            run["status"] = "rejected"
        elif action == "publish":
            if status != "awaiting_publication":
                raise Conflict("Publication requires the current draft's SME approval.")
            run["status"] = "queued"
        elif action == "retry":
            if status != "failed":
                raise Conflict("Retry requires a failed phase.")
            run["revision"] += 1
            run["attempt"] = 0
            run["finished"] = None
            run["error"] = None
            run["status"] = "queued"
        elif action in {"rerun", "reject", "request_changes", "restart"}:
            if status == "running" and action != "restart" or status == "dispatch_failed":
                raise Conflict("Wait for the current phase or cancel the run before rework.")
            target = "ingestion" if action == "restart" else phase or active
            if target not in PHASES[:-1] or PHASES.index(target) > index:
                raise Conflict("Select the current or a preceding phase before publication.")
            if action in {"request_changes", "reject"} and not feedback.strip():
                raise Conflict("Enter review feedback.")
            start = PHASES.index(target)
            affected = PHASES[start:]
            if section:
                from .agents import TITLES
                previous = run["artifacts"].get("documentation")
                if target != "documentation" or not previous or section not in TITLES or section in {"traceability", "quality"}:
                    raise Conflict("Select an authored section and rerun from documentation after a draft exists.")
                run["documentation_rework"] = {"section": section, "key": previous["key"],
                                               "review_key": run["artifacts"].get("evidence", {}).get("key")}
                route["section"] = section
            elif "documentation" in affected:
                run.pop("documentation_rework", None)
            for name in affected:
                run["artifacts"].pop(name, None)
                run["approvals"].pop(name, None)
                run["feedback"].pop(name, None)
            if feedback:
                run["feedback"][target] = feedback
            run.update({"phase": start, "revision": run["revision"] + 1, "attempt": 0, "finished": None,
                        "status": "rejected" if action == "reject" else "queued", "quality": {}, "error": None})
        else:
            raise Conflict("Unsupported workflow action.")
        event(run, action, actor, phase=phase or ("ingestion" if action == "restart" else active),
              revision=run["revision"], feedback=feedback, command_id=command_id, **route)
    updated = store.edit(project_id, change)
    record("workflow.decisions", 1, {"action": action}, kind="counter")
    return updated


def error_code(exc):
    if isinstance(exc, DirectModelError):
        return {"type": type(exc).__name__, "message": str(exc)}
    return {"type": type(exc).__name__, "message": "Phase execution failed. Check service diagnostics and retry configuration."}


def local_tick(store, project_id=None):
    for project in [store.get(project_id)] if project_id else store.list():
        run = current(project)
        if not run or run["status"] not in {"queued", "running"}:
            continue
        task = start_step(store, project["id"], run["id"])
        if not task:
            continue
        try:
            if task["phase"] == "analysis":
                with ThreadPoolExecutor(max_workers=2) as agents:
                    for future in [agents.submit(execute, store, task, agent) for agent in ("A1", "A2")]:
                        future.result()
            output = execute(store, task)
            commit(store, task, output=output)
        except Exception as exc:
            status = commit(store, task, error=error_code(exc))
            if status == "queued":
                time.sleep(min(2 ** task["attempt"] / 4, 2))
