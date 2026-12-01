import json
import logging
import os
import re

import httpx

from .config import instrument, required
from .integrations import bearer
from .store import encode, get_store
from .workflow import error_code, execute, phase_key, read_json

ARM = "https://management.azure.com"
VERSION = "2025-01-01"
ALLOWED = {"discovery", "assembly", "publication"}


def validate(task):
    if (set(task) != {"project_id", "run_id", "phase", "revision", "attempt"}
            or task["phase"] not in ALLOWED
            or any(not re.fullmatch(r"[a-f0-9]{32}", task[key]) for key in ("project_id", "run_id"))
            or any(type(task[key]) is not int or task[key] < 1 for key in ("revision", "attempt"))):
        raise ValueError("Invalid processing job context.")


def receipt(task):
    return phase_key(task) + "/job-receipt.json"


def launch(task):
    validate(task)
    store = get_store()
    job_id, = required("PROCESSING_JOB_ID")
    marker = phase_key(task) + "/job-execution.json"
    if store.exists(marker):
        return read_json(store, marker)
    with httpx.Client(base_url=ARM, params={"api-version": VERSION}, headers=bearer(ARM + "/.default"),
                      timeout=45) as client:
        response = client.get(job_id)
        response.raise_for_status()
        template = response.json()["properties"]["template"]
        for container in template["containers"]:
            if container["name"] == "processor":
                container["env"] = [*container.get("env", []), {"name": "PROCESSING_TASK", "value": json.dumps(task)}]
                break
        else:
            raise RuntimeError("Processing job template has no processor container.")
        response = client.post(job_id + "/start", json=template)
        response.raise_for_status()
        body = response.json() if response.content else {}
        execution = body.get("name", "")
        status = {"execution": execution}
        store.put(marker, encode(status))
        return status


def probe(task, job):
    store = get_store()
    if store.exists(receipt(task)):
        return read_json(store, receipt(task))
    if not job["execution"]:
        return None
    job_id, = required("PROCESSING_JOB_ID")
    response = httpx.get(f'{ARM}{job_id}/executions/{job["execution"]}',
                         params={"api-version": VERSION}, headers=bearer(ARM + "/.default"), timeout=20)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    status = response.json().get("properties", {}).get("status")
    if status in {"Failed", "Stopped", "Degraded"}:
        return {"error": {"type": "ProcessingJobFailed", "message": "The Container Apps job stopped before producing a result."}}
    return None


def main():
    instrument()
    raw, = required("PROCESSING_TASK")
    task = json.loads(raw)
    validate(task)
    store = get_store()
    try:
        result = {"output": execute(store, task)}
    except Exception as exc:
        logging.error("Processing job failed (%s)", type(exc).__name__)
        result = {"error": error_code(exc)}
    store.put(receipt(task), encode(result))


if __name__ == "__main__":
    main()
