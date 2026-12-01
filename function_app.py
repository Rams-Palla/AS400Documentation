import json
import logging
from datetime import timedelta

import azure.durable_functions as df
import azure.functions as func

from app.config import MODE, instrument, required
from app.foundry import hosted_settings
from app.job import ALLOWED, launch, probe
from app.security import workflow_principal
from app.store import Conflict, get_store
from app.workflow import by_run, command, commit, current, error_code, event, execute, start_step

app = df.DFApp(http_auth_level=func.AuthLevel.ANONYMOUS)
instrument()
log = logging.getLogger(__name__)


@app.route(route="control/{operation}", methods=["POST"])
@app.durable_client_input(client_name="client")
async def control(req: func.HttpRequest, client: df.DurableOrchestrationClient):
    principal = workflow_principal(req.headers) if MODE == "azure" else None
    if not principal:
        return func.HttpResponse(status_code=403)
    payload = req.get_json()
    operation = req.route_params["operation"]
    run_id = payload["run_id"]
    existing = await client.get_status(run_id)
    if operation == "start":
        required("ARTIFACT_ACCOUNT", "PROCESSING_JOB_ID")
        hosted_settings()
        if existing is None:
            await client.start_new("documentation_orchestrator", run_id, payload)
    elif operation == "command":
        if existing is None:
            return func.HttpResponse(status_code=404)
        payload["actor"] = principal
        await client.raise_event(run_id, "portal_decision", payload)
    else:
        return func.HttpResponse(status_code=404)
    return func.HttpResponse(json.dumps({"run_id": run_id}), status_code=202, mimetype="application/json")


@app.orchestration_trigger(context_name="context")
def documentation_orchestrator(context: df.DurableOrchestrationContext):
    seed = context.get_input()
    retry = df.RetryOptions(2000, 3)
    signal = context.wait_for_external_event("portal_decision")

    def activity(name, payload):
        return context.call_activity_with_retry(name, retry, payload)

    def accept_signal(value):
        return activity("apply_decision", value)

    while True:
        if signal.is_completed:
            yield accept_signal(signal.result)
            signal = context.wait_for_external_event("portal_decision")
        target = yield activity("next_task", seed)
        if target.get("closed"):
            return "superseded"
        task = target.get("task")
        if not task:
            delay = timedelta(seconds=6) if target.get("dispatch_failed") else timedelta(hours=12)
            timer = context.create_timer(context.current_utc_datetime + delay)
            winner = yield context.task_any([signal, timer])
            if winner == signal:
                timer.cancel()
                yield accept_signal(signal.result)
                signal = context.wait_for_external_event("portal_decision")
            continue
        result = None
        if task["phase"] in ALLOWED:
            job = yield activity("launch_processor", task)
            result = job if job.get("error") else None
            deadline = context.current_utc_datetime + timedelta(minutes=23)
            while result is None:
                if context.current_utc_datetime >= deadline:
                    result = {"error": {"type": "ProcessingJobTimeout", "message": "The processing job exceeded its execution budget."}}
                    break
                result = yield activity("probe_processor", {"task": task, "job": job})
                if result is not None:
                    break
                timer = context.create_timer(context.current_utc_datetime + timedelta(seconds=10))
                winner = yield context.task_any([signal, timer])
                if winner == signal:
                    timer.cancel()
                    live = yield accept_signal(signal.result)
                    signal = context.wait_for_external_event("portal_decision")
                    if not live:
                        break
        else:
            if task["phase"] == "analysis":
                workers = [activity("perform_phase", {"task": task, "agent": name}) for name in ("A1", "A2")]
                pending = context.task_all(workers)
                while True:
                    winner = yield context.task_any([signal, pending])
                    if winner == pending:
                        results = yield pending
                        result = next((value for value in results if value.get("error")), None)
                        break
                    yield accept_signal(signal.result)
                    signal = context.wait_for_external_event("portal_decision")
            if result is None:
                pending = activity("perform_phase", {"task": task})
                while True:
                    winner = yield context.task_any([signal, pending])
                    if winner == pending:
                        result = yield pending
                        break
                    yield accept_signal(signal.result)
                    signal = context.wait_for_external_event("portal_decision")
        if result is not None:
            status = yield activity("record_phase", {"task": task, **result})
            if status == "queued" and result.get("error"):
                yield context.create_timer(context.current_utc_datetime + timedelta(seconds=2 ** task["attempt"]))


@app.activity_trigger(input_name="seed")
def next_task(seed):
    store = get_store()
    project = store.get(seed["project_id"])
    if current(project)["id"] != seed["run_id"]:
        return {"closed": True}
    if current(project)["status"] == "dispatch_failed":
        return {"dispatch_failed": True}
    return {"task": start_step(store, **seed)}


@app.activity_trigger(input_name="payload")
def apply_decision(payload):
    store = get_store()
    try:
        project = command(store, **payload)
    except Conflict as exc:
        reason = str(exc)
        def audit(project):
            run = by_run(project, payload["run_id"])
            if not any(h.get("command_id") == payload["command_id"] for h in run["history"]):
                event(run, "decision_conflict", actor=payload["actor"], reason=reason, command_id=payload["command_id"])
        project = store.edit(payload["project_id"], audit)
    return by_run(project, payload["run_id"])["status"] == "running"


@app.activity_trigger(input_name="request")
def perform_phase(request):
    try:
        return {"output": execute(get_store(), request["task"], request.get("agent"))}
    except Exception as exc:
        log.exception("Phase failed (%s)", type(exc).__name__, exc_info=False)
        return {"error": error_code(exc)}


@app.activity_trigger(input_name="task")
def launch_processor(task):
    try:
        return launch(task)
    except Exception as exc:
        log.error("Processing job dispatch failed (%s)", type(exc).__name__)
        return {"error": error_code(exc)}


@app.activity_trigger(input_name="request")
def probe_processor(request):
    try:
        return probe(request["task"], request["job"])
    except Exception as exc:
        log.error("Processing job poll failed (%s)", type(exc).__name__)
        return None


@app.activity_trigger(input_name="request")
def record_phase(request):
    return commit(get_store(), request["task"], request.get("output"), request.get("error"))
