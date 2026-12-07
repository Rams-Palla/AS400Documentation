"""Operator CLI for a headless documentation run."""
import argparse
import asyncio
import getpass
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import Thread
from uuid import uuid4

import httpx

from .config import AGENT_RUNTIME, MODE
from .agents import TITLES
from .intake import snapshot
from .review import read_packet
from .store import Conflict, get_store
from .workflow import (PHASES, add_run, add_source, command, current, local_tick, new_project, read_json,
                       run_agent_runtime, set_dispatch)


@contextmanager
def local_worker(store):
    lock = store.root / "cli-worker.lock"
    with lock.open("a+b") as handle:
        if os.name == "nt":
            from msvcrt import LK_NBLCK, LK_UNLCK, locking
            handle.seek(0)
            lock_on = lambda: locking(handle.fileno(), LK_NBLCK, 1)
            lock_off = lambda: locking(handle.fileno(), LK_UNLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
            lock_on = lambda: flock(handle, LOCK_EX | LOCK_NB)
            lock_off = lambda: flock(handle, LOCK_UN)
        try:
            lock_on()
        except OSError as exc:
            raise Conflict("A CLI worker is already processing this data directory.") from exc
        try:
            yield
        finally:
            lock_off()


def show(project):
    run = current(project)
    report = {"project": project["id"], "name": project["name"], "source": project["source"],
              "releases": project["releases"], "controller": MODE, "agent_runtime": AGENT_RUNTIME}
    if run:
        report.update(agent_runtime=run_agent_runtime(run), run_id=run["id"], revision=run["revision"],
                      analysis_input=run.get("analysis_input", "facts-v1"),
                      status=run["status"], phase=PHASES[run["phase"]],
                      artifacts=run["artifacts"], review_feedback=run.get("review_feedback", []),
                      error=run["error"], history=run["history"], quality=run["quality"])
        if run.get("hosted_release"):
            report["hosted_release"] = run["hosted_release"]
    print(json.dumps(report, indent=2, ensure_ascii=True))


def wait_run(store, project_id, timeout):
    deadline = time.monotonic() + timeout
    if MODE == "local":
        with local_worker(store):
            while current(store.get(project_id))["status"] in {"queued", "running"}:
                if time.monotonic() >= deadline:
                    break
                local_tick(store, project_id)
    else:
        while current(store.get(project_id))["status"] in {"queued", "running"} and time.monotonic() < deadline:
            time.sleep(2)
    return store.get(project_id)


def dispatch(store, project_id, run_id):
    set_dispatch(store, project_id, run_id, "sent")
    if MODE == "azure":
        from .integrations import workflow_request
        try:
            workflow_request("start", {"project_id": project_id, "run_id": run_id})
        except httpx.HTTPError:
            set_dispatch(store, project_id, run_id, "failed")
            raise


def start(store, args, actor):
    if MODE == "local" and AGENT_RUNTIME == "direct":
        from .direct import direct_settings
        direct_settings()
    name, data, origin = snapshot(args.source)
    if args.project:
        project_id = args.project
    else:
        project = new_project(args.name, "CLI documentation run", actor)
        store.create(project)
        project_id = project["id"]
    staged = add_source(store, project_id, name, data, origin, actor)
    project = add_run(store, project_id, [], actor, source_sha=staged["source"]["sha256"])
    run_id = current(project)["id"]
    print(f"as400: project {project_id}, run {run_id}", file=sys.stderr, flush=True)
    dispatch(store, project_id, run_id)
    return wait_run(store, project_id, args.timeout)


def decision(store, project, args, actor):
    run = current(project)
    if not run:
        raise Conflict("This project has no workflow run.")
    phase, revision = PHASES[run["phase"]], run["revision"]
    payload = {"project_id": project["id"], "run_id": run["id"], "actor": actor, "phase": None,
               "feedback": "", "expected_revision": revision, "expected_phase": phase, "command_id": uuid4().hex}
    if args.command == "feedback":
        draft = run["artifacts"].get("assembly")
        if not draft or phase != "assembly" or run["status"] != "awaiting_review":
            raise Conflict("A draft must be awaiting review to submit structured feedback.")
        review = read_packet(args.file, project["id"], store, read_json(store, draft["key"]))
        if review["draft_revision"] == draft["revision"]:
            payload.update(action="record_feedback", review=review)
        else:
            raise Conflict("Feedback JSON must target the current draft revision.")
    elif args.command == "address":
        if not args.change_ref.strip() or len(args.change_ref) > 500:
            raise Conflict("Enter a change reference of up to 500 characters.")
        payload.update(action="address_feedback", review={"id": args.item, "change_ref": args.change_ref})
    elif args.command == "rerun":
        if args.automatic and not (args.item or args.comment.strip()):
            raise Conflict("Provide a comment or feedback item for automatic rework.")
        payload.update(action="rerun", phase=args.phase, routing="feedback" if args.automatic else "manual",
                       feedback_ids=args.item, feedback=args.comment, section=getattr(args, "section", None))
    else:
        payload.update(action=args.command, expected_revision=getattr(args, "revision", None) or revision)
    return submit_decision(store, project, args.timeout, payload)


def submit_decision(store, project, timeout, payload):
    if MODE == "local":
        command(store, **payload)
    else:
        from .integrations import workflow_request
        workflow_request("command", payload)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            updated = current(store.get(project["id"]))
            event = next((row for row in reversed(updated["history"]) if row.get("command_id") == payload["command_id"]), None)
            if event:
                if event["action"] == "decision_conflict":
                    raise Conflict(event["reason"])
                break
            time.sleep(1)
        else:
            raise Conflict("Decision submitted. Check status before sending it again.")
    return wait_run(store, project["id"], timeout)


@contextmanager
def draft_preview(store, run, port):
    from .viewer import documentation_server

    with documentation_server(store.read(run["artifacts"]["assembly"]["bundle"]), port) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        print(f"Draft revision {run['revision']} at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            yield
        finally:
            server.shutdown()
            worker.join()


def interactive_run(store, project, args, actor):
    while True:
        run = current(project)
        phase = PHASES[run["phase"]]
        status = run["status"]
        if status == "published":
            show(project)
            if args.port:
                from .viewer import serve_bundle
                serve_bundle(store.read(project["releases"][-1]["bundle"]), args.port)
            return 0
        if status in {"queued", "running", "dispatch_failed", "cancelled"}:
            show(project)
            return int(status == "dispatch_failed")
        options = {
            "awaiting_review": "approve / reject / revise SECTION / rerun PHASE / leave",
            "awaiting_publication": "proceed / leave",
            "failed": "retry / leave",
            "rejected": "revise SECTION / rerun PHASE / leave",
        }
        if status not in options:
            show(project)
            return 1
        preview = draft_preview(store, run, args.port) if args.port and status == "awaiting_review" and phase == "assembly" else nullcontext()
        try:
            with preview:
                if status == "failed":
                    print(f"as400: {run['error']['message']}", file=sys.stderr)
                response = input(f"{phase} revision {run['revision']} [{options[status]}]: ").strip()
                action, _, target = response.casefold().partition(" ")
                target = target.strip()
                if action == "leave":
                    show(project)
                    return int(status == "failed")
                allowed = options[status].split(" / ")
                if action not in {option.split()[0] for option in allowed}:
                    print("Choose an action shown in the prompt.", file=sys.stderr)
                    continue
                if action == "revise" and (target not in TITLES or target in {"traceability", "quality"}):
                    print("Choose an authored section: " + ", ".join(key for key in TITLES
                                                                   if key not in {"traceability", "quality"}))
                    continue
                if action == "rerun" and target not in PHASES[:min(run["phase"] + 1, len(PHASES) - 1)]:
                    print("Choose the current or an earlier phase.", file=sys.stderr)
                    continue
                feedback = input("Review feedback: ").strip() if action in {"reject", "revise", "rerun"} else ""
                if action in {"reject", "revise", "rerun"} and not feedback:
                    print("Enter a reason for the requested change.", file=sys.stderr)
                    continue
            if action == "reject":
                # Preserve the reviewed draft so the next command can target a section.
                payload = {"action": "record_rejection", "phase": None}
            elif action == "revise":
                payload = {"action": "rerun", "phase": "documentation", "section": target}
            else:
                payload = {"action": "publish" if action == "proceed" else action,
                           "phase": target if action == "rerun" else None}
            project = submit_decision(store, project, args.timeout, {
                **payload, "project_id": project["id"], "run_id": run["id"], "actor": actor,
                "feedback": feedback, "expected_revision": run["revision"], "expected_phase": phase,
                "command_id": uuid4().hex,
            })
        except EOFError:
            show(project)
            return int(status == "failed")
        except Conflict as exc:
            print(f"as400: {exc}", file=sys.stderr)
            project = store.get(project["id"])


def bundle(project, args):
    if args.draft:
        run = current(project)
        item = next((row for row in reversed(run["versions"] if run else []) if row["phase"] == "assembly"
                     and row["revision"] == args.draft), None)
    else:
        item = next((row for row in reversed(project["releases"]) if not args.release or row["id"] == args.release), None)
    if not item:
        raise Conflict("The requested documentation bundle is unavailable.")
    return item["bundle"]


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("check-model", aliases=["check-foundry"], help="Verify Azure model access with a live call per role")
    run = commands.add_parser("run", help="Snapshot a local or mapped directory or ZIP, and run to the next gate")
    run.add_argument("source", type=Path)
    run.add_argument("--project")
    run.add_argument("--name", default="IBM i Documentation")
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--interactive", action="store_true", help="Review and publish in one session")
    run.add_argument("--port", type=int, help="Serve the draft at review and the final release after publication")
    for name in ("list", "stage"):
        commands.add_parser(name)
    stage = commands.choices["stage"]
    for name in ("host", "user", "remote"):
        stage.add_argument("--" + name, required=True)
    for name in ("destination", "identity", "known-hosts"):
        stage.add_argument("--" + name, type=Path, required=True)
    stage.add_argument("--port", type=int, default=22)
    for name in ("status", "resume", "approve", "publish", "cancel", "retry", "feedback", "address", "rerun",
                 "export", "serve", "attachment"):
        sub = commands.add_parser(name)
        sub.add_argument("project")
        sub.add_argument("--timeout", type=int, default=900)
        if name == "approve":
            sub.add_argument("--revision", required=True, type=int)
        if name == "feedback":
            sub.add_argument("file", type=Path)
        if name == "address":
            sub.add_argument("item")
            sub.add_argument("--change-ref", required=True)
        if name == "rerun":
            method = sub.add_mutually_exclusive_group(required=True)
            method.add_argument("--phase", choices=PHASES[:-1])
            method.add_argument("--automatic", action="store_true")
            sub.add_argument("--comment", default="")
            sub.add_argument("--item", action="append", default=[])
            sub.add_argument("--section", choices=[key for key in TITLES if key not in {"traceability", "quality"}],
                             help="Regenerate one authored section with --phase documentation")
        if name == "resume":
            sub.add_argument("--interactive", action="store_true")
            sub.add_argument("--port", type=int)
        if name in {"export", "serve"}:
            which = sub.add_mutually_exclusive_group()
            which.add_argument("--draft", type=int)
            which.add_argument("--release")
        if name == "serve":
            sub.add_argument("--port", type=int, default=8000)
        if name in {"export", "attachment"}:
            sub.add_argument("output", type=Path)
        if name == "attachment":
            sub.add_argument("item")
            sub.add_argument("--index", type=int, default=1)
    return root


def write_new(path, data):
    with path.open("xb") as stream:
        stream.write(data)
    print(path.resolve())


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    actor = getpass.getuser()
    try:
        if args.command in {"check-model", "check-foundry"}:
            if MODE != "local" or AGENT_RUNTIME != "direct":
                raise Conflict("Use APP_MODE=local and AGENT_RUNTIME=direct for the model check.")
            from .direct import check_model

            print(json.dumps(asyncio.run(check_model()), indent=2))
            return 0
        if args.command == "stage":
            from .stage import stage
            print(stage(args.host, args.user, args.port, args.remote, args.destination, args.identity, args.known_hosts))
            return 0
        store = get_store()
        if args.command == "list":
            print(json.dumps([{"project": p["id"], "name": p["name"],
                               "status": (current(p) or {}).get("status")} for p in store.list()], indent=2))
            return 0
        if args.command == "run":
            if args.port and not args.interactive:
                raise Conflict("--port requires --interactive.")
            project = start(store, args, actor)
        else:
            project = store.get(args.project)
            if args.command in {"export", "serve"}:
                data = store.read(bundle(project, args))
                if args.command == "export":
                    write_new(args.output, data)
                else:
                    from .viewer import serve_bundle
                    serve_bundle(data, args.port)
                return 0
            if args.command == "attachment":
                from .review import feedback_item
                _, item = feedback_item(current(project), args.item)
                if not 1 <= args.index <= len(item["attachments"]):
                    raise Conflict("Attachment index is out of range.")
                write_new(args.output, store.read(item["attachments"][args.index - 1]["key"]))
                return 0
            if args.command == "resume":
                if args.port and not args.interactive:
                    raise Conflict("--port requires --interactive.")
                run = current(project)
                if not run:
                    raise Conflict("This project has no workflow run.")
                if run["status"] == "dispatch_failed":
                    dispatch(store, args.project, run["id"])
                project = wait_run(store, args.project, args.timeout)
            elif args.command != "status":
                project = decision(store, project, args, actor)
        if getattr(args, "interactive", False):
            return interactive_run(store, project, args, actor)
        show(project)
        return 1 if (current(project) or {}).get("status") in {"failed", "dispatch_failed"} else 0
    except (ValueError, OSError, KeyError, httpx.HTTPError, subprocess.SubprocessError, RuntimeError) as exc:
        print(f"as400: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

