import asyncio
import json
import io
import os
import time
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import agents, cli, direct, rework, workflow
from app.discovery import discover
from app.evidence_review import ReviewRateLimit, review_batches
from app.source_evidence import SourceEvidence
from app.store import LocalStore, digest


@pytest.fixture
def incomplete_responses():
    return {}


@pytest.fixture
def model_wire(monkeypatch, incomplete_responses):
    openai = pytest.importorskip("openai")
    pytest.importorskip("agent_framework.openai")
    from azure.core.credentials import AccessToken
    from httpx2 import AsyncClient, MockTransport, Response

    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.services.ai.azure.com/openai/v1/responses")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-5-mini")
    monkeypatch.setenv("AZURE_OPENAI_REVIEW_DEPLOYMENT", "gpt-5.1")
    monkeypatch.delenv("AZURE_OPENAI_RESOURCE_ID", raising=False)
    monkeypatch.setenv("FOUNDRY_TPM_PER_LANE", "1000000000")
    monkeypatch.setenv("A4_REVIEW_RPM", "1000000000")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    for module in (agents, cli, rework, workflow):
        monkeypatch.setattr(module, "AGENT_RUNTIME", "direct")
    called = []
    real_client = openai.AsyncOpenAI

    class Identity:
        def get_token(self, scope):
            assert scope == direct.SCOPE
            return AccessToken("fixture-access-token", int(time.time()) + 900)

        def close(self):
            pass

    def send(request):
        assert request.method == "POST"
        assert str(request.url) == "https://example.services.ai.azure.com/openai/v1/responses"
        expected = "fixture-resource-key" if os.getenv("AZURE_OPENAI_API_KEY") else "fixture-access-token"
        assert request.headers["authorization"] == f"Bearer {expected}"
        payload = json.loads(request.content)
        assert payload["store"] is False
        assert "max_output_tokens" not in payload
        assert payload["truncation"] == "disabled"
        response_format = payload["text"]["format"]
        assert response_format["type"] == "json_schema"
        schema = response_format["schema"]["properties"]
        if "phase" in schema:
            output = {"phase": "discovery", "reason": "Verify the inventory."}
        elif "issues" in schema:
            assert payload["model"] == "gpt-5.1"
            output = {"issues": [], "gaps": []}
        else:
            assert payload["model"] == "gpt-5-mini"
            assert payload["tools"][0]["name"] == "lookup_evidence"
            output = {"claims": [], "gaps": []}
            if "dependencies" in schema:
                output["dependencies"] = []
                assert "read_source" in {tool["name"] for tool in payload["tools"]}
        messages = [part["text"] for message in payload["input"] if message.get("role") == "user"
                    for part in message["content"] if part.get("type") == "input_text"]
        context = json.loads(messages[0].split("\nReturn one concise")[0])
        if "verdicts" in schema:
            output["verdicts"] = [{"claim_id": claim["id"], "status": "supported", "reason": "Fixture evidence."}
                                  for claim in context["claims"]]
        if context.get("scope") == "DEMO/INQUIRY.RPGLE" and "dependencies" in schema and "programs" in context["sections"]:
            evidence, = context["evidence"]
            for section, heading in (("programs", "Load account details"), ("rules", "Reject empty selection")):
                output["claims"].append({"section": section, "text": "The inquiry returns when the account is blank.",
                                         "feature": "Account inquiry", "heading": heading, "certainty": "observed",
                                         "evidence": [evidence["id"]]})
        if context.get("scope", "").startswith("Application-level documentation") and "claims" in schema:
            assert "Content contract" in str(payload) and "Illustrative sample" in str(payload)
            for entry in context["claims"]:
                if entry.get("feature") == "Account inquiry":
                    claim = {k: entry[k] for k in ("section", "text", "feature", "heading", "certainty", "evidence")}
                    if context["feedback"]:
                        claim["text"] = "A blank account selection ends the inquiry before processing."
                    output["claims"].append(claim)
        tool_request = False
        if "dependencies" in schema and context["scope"] == "DEMO/NOHINT.MBR":
            evidence, = context["evidence"]
            assert "chosenPgm = 'MISSINGPGM';" in evidence["source"] and not context["static_hints"]
            if "dependencies" in context["sections"]:
                output["dependencies"].append({"target": "MISSINGPGM", "category": "program call",
                                               "target_path": None, "certainty": "unresolved",
                                               "evidence": [evidence["id"]]})
            else:
                output["claims"].append({"section": "rules", "text": "The member sets a target value.",
                                         "certainty": "observed", "evidence": [evidence["id"]]})
        if "dependencies" in schema and context["scope"] == "DEMO/TOOLMAIN.MBR" and "dependencies" in context["sections"]:
            evidence, = context["evidence"]
            tool_results = [item for item in payload["input"] if item.get("type") == "function_call_output"]
            if tool_results:
                related = json.loads(tool_results[0]["output"])
                assert related["source"] == "**free\nreturn;"
                output["dependencies"].append({"target": "TARGET", "category": "program call",
                                               "target_path": related["path"], "certainty": "observed",
                                               "evidence": [evidence["id"], related["id"]]})
            else:
                tool_request = True
        if "issues" in schema:
            for claim in context["claims"]:
                if "MISSINGPGM" in claim["text"]:
                    assert any("chosenPgm = 'MISSINGPGM';" in row.get("source", "") for row in context["evidence"])
        called.append(payload["model"])
        incomplete = incomplete_responses.get(len(called))
        result = {
            "id": f"resp_{len(called)}", "object": "response", "created_at": 1775000001,
            "model": payload["model"], "status": "completed",
            "output": [{"id": "msg_1", "type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(output), "annotations": []}]}],
            "usage": {"input_tokens": 32, "output_tokens": 19, "total_tokens": 51,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        }
        if incomplete:
            result["status"] = "incomplete"
            result["incomplete_details"] = {"reason": "max_output_tokens"}
            if incomplete == "invalid":
                result["output"][0]["content"][0]["text"] = '{"claims": [{"text": "partial source content'
        if tool_request:
            result["output"] = [{"type": "function_call", "id": "fc_read", "call_id": "call_read",
                                 "name": "read_source", "arguments": '{"member":"TARGET","line":1}',
                                 "status": "completed"}]
        return Response(200, json=result)

    monkeypatch.setattr(direct, "credential", Identity)
    monkeypatch.setattr(openai, "DefaultAsyncHttpxClient",
                        lambda **kwargs: AsyncClient(transport=MockTransport(send), **kwargs))

    def model_client(**kwargs):
        if "http_client" not in kwargs:
            kwargs["http_client"] = AsyncClient(transport=MockTransport(send))
        return real_client(**kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", model_client)
    return called


def test_rejects_a_different_review_deployment(model_wire, monkeypatch, capsys):
    monkeypatch.setenv("AZURE_OPENAI_REVIEW_DEPLOYMENT", "gpt-5-mini")
    assert cli.main(["check-model"]) == 1
    assert model_wire == []
    assert "Approved names are gpt-5-mini for A1–A3 and gpt-5.1 for A4." in capsys.readouterr().err


def test_a4_parallel_reviews_match_serial_and_reuse_independent_verdicts(model_wire, monkeypatch, tmp_path):
    facts = {key: {"id": key, "source": f"Inventory operation {key}"} for key in ("s1", "s2", "s3")}
    first = {"id": "one", "evidence": ["s1"], "section": "programs", "text": "Read stock balance."}
    second = {"id": "two", "evidence": ["s2"], "section": "programs", "text": "Write the count."}
    third = {"id": "three", "evidence": ["s1"], "section": "rules", "text": "Read current balance."}
    fourth = {"id": "four", "evidence": ["s3"], "section": "rules", "text": "Reject negative counts."}
    groups = list(review_batches([first, second, third], facts))
    assert groups == [([first, third, second], [facts["s1"], facts["s2"]])]
    active = peak = 0
    original = direct.DirectAgent.invoke

    async def measured(agent, payload, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.03 if payload["claims"][0]["id"] == "one" else 0.005)
            return await original(agent, payload, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(direct.DirectAgent, "invoke", measured)
    store = LocalStore(tmp_path / "reviews")

    def execute(claims, concurrency, folder=None, feedback=""):
        monkeypatch.setenv("A4_REVIEW_CONCURRENCY", str(concurrency))
        contexts = [
            agents.AgentContext(evidence=refs, claims=batch, feedback=feedback,
                                sections=list(dict.fromkeys(claim["section"] for claim in batch)))
            for batch, refs in [*review_batches(claims, facts), ([fourth], [facts["s3"]])]
        ]
        return asyncio.run(agents.remote_analysis("A4", contexts, (store, folder) if folder else None))

    serial, serial_metrics, _ = execute([first, second, third], 1)
    assert peak == 1
    parallel, metrics, _ = execute([first, second, third], 2, "review")
    assert peak == 2 and parallel == serial
    assert metrics["http_requests"] == serial_metrics["http_requests"] == 2
    assert metrics["fresh_verdicts"] == 4 and metrics["reused_verdicts"] == 0

    revised = {**first, "id": "revised", "text": "Read stock balance for the current item."}
    output, metrics, _ = execute([revised, second, third], 2, "review")
    assert {row["claim_id"] for batch in output for row in batch["verdicts"]} == {"revised", "two", "three", "four"}
    assert metrics["fresh_verdicts"] == metrics["reused_verdicts"] == 2
    assert metrics["reused_batches"] == 1
    _, metrics, _ = execute([revised, second, third], 2, "review", feedback="Verify the item filter.")
    assert metrics["fresh_verdicts"] == 4 and metrics["reused_verdicts"] == 0


def test_a4_rate_limit_shares_azure_cooldown(model_wire):
    from types import SimpleNamespace

    async def exercise():
        totals = {"http_requests": 0, "throttle_responses": 0, "rate_limit_wait_ms": 0}
        limiter = ReviewRateLimit(totals)
        await limiter.response(SimpleNamespace(status_code=429, headers={"retry-after-ms": "35"}))
        request = SimpleNamespace(content=b"request")
        await asyncio.gather(limiter.request(request), limiter.request(request))
        return totals

    totals = asyncio.run(exercise())
    assert totals["throttle_responses"] == 1 and totals["http_requests"] == 2
    assert totals["rate_limit_wait_ms"] >= 60


def test_a4_splits_a_batch_after_structured_output_retry(model_wire, incomplete_responses):
    incomplete_responses.update({1: "valid", 2: "valid"})
    context = agents.AgentContext(evidence=[], feedback="", sections=["batch"], claims=[
        {"id": ident, "section": "batch", "text": f"Process schedule {ident}.", "evidence": []}
        for ident in ("one", "two")
    ])
    output, metrics, _ = asyncio.run(agents.remote_analysis("A4", [context]))
    assert [row["claim_id"] for batch in output for row in batch["verdicts"]] == ["one", "two"]
    assert metrics["split_batches"] == 1 and metrics["http_requests"] == 4


def test_interactive_review_revises_only_selected_section_and_publishes(model_wire, monkeypatch, tmp_path, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    choices = iter(["reject", "Clarify the rule outcome.", "revise rules", "Clarify the rule outcome.",
                    "approve", "proceed"])
    monkeypatch.setattr("builtins.input", lambda _: next(choices))
    source = tmp_path / "input.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("DEMO/INQUIRY.RPGLE", "**free\nif account = *blanks;\n  return;\nendif;\n")
    assert cli.main(["run", str(source), "--interactive"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["revision"]) == ("published", 2)
    assert {"record_rejection", "rerun", "approve", "publish"} <= {entry["action"] for entry in result["history"]}
    original_run = workflow.current(store.get(result["project"]))
    drafts = [row for row in original_run["versions"] if row["phase"] == "assembly"]
    before, after = [json.loads(ZipFile(io.BytesIO(store.read(row["bundle"]))).read("documentation.json")) for row in drafts]
    first = {section["id"]: section["claims"] for section in before["sections"]}
    second = {section["id"]: section["claims"] for section in after["sections"]}
    assert first["programs"] == second["programs"]
    assert first["rules"] != second["rules"]
    with ZipFile(io.BytesIO(store.read(result["releases"][0]["bundle"]))) as archive:
        html = archive.read("index.html").decode()
        feature, = after["features"]
        assert f'#programs-{feature["id"]}' in html and f'#rules-{feature["id"]}' in html
        assert "Reject empty selection" in html and "A blank account selection" in html
        sources = [name for name in archive.namelist() if name.startswith("source/")]
        assert len(sources) == 1 and b'id="L3"' in archive.read(sources[0])
        assert after["quality"]["validated_links"] > 0


@pytest.mark.parametrize("use_key", [False, True])
def test_check_model_calls_all_roles_without_creating_project(model_wire, monkeypatch, capsys, use_key):
    if use_key:
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", "fixture-resource-key")
        monkeypatch.setattr(direct, "credential", lambda: pytest.fail("API-key inference must work without Azure CLI sign-in."))
    monkeypatch.setattr(cli, "get_store", lambda: pytest.fail("The live check must not access the project store."))
    assert cli.main(["check-model"]) == 0
    check = json.loads(capsys.readouterr().out)
    assert [row["role"] for row in check["roles"]] == ["A1", "A2", "A3", "A4"]
    assert model_wire == ["gpt-5-mini", "gpt-5-mini", "gpt-5-mini", "gpt-5.1"]
    assert all(row["input_tokens"] == 32 and row["output_tokens"] == 19 for row in check["roles"])


@pytest.mark.parametrize("second_incomplete", [None, "invalid", "valid"])
def test_check_model_handles_truncated_structured_output(model_wire, incomplete_responses, capsys, second_incomplete):
    incomplete_responses[1] = second_incomplete or "valid"
    if second_incomplete:
        incomplete_responses[2] = second_incomplete
    assert cli.main(["check-model"]) == int(bool(second_incomplete))
    output = capsys.readouterr()
    assert len(model_wire) == (2 if second_incomplete else 5)
    if second_incomplete:
        assert ("Structured output failed validation after one retry (json_invalid)" if second_incomplete == "invalid"
                else "Azure reached its response token limit after one retry") in output.err
        assert "partial source content" not in output.err
    else:
        assert len(json.loads(output.out)["roles"]) == 4


@pytest.mark.parametrize("role", ["A1", "A2"])
def test_analysis_splits_invalid_source_response_after_model_retry(model_wire, incomplete_responses, role):
    incomplete_responses.update({1: "invalid", 2: "invalid"})
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/SPLIT.RPGLE", "**free\n" + "field = 1;\n" * 16)
    data = buffer.getvalue()
    discovery = discover(data)
    sources = SourceEvidence(data, discovery)
    sections = agents.blueprint(role)[0]["sections"]
    contexts = agents.source_contexts(discovery, sources, "", sections, role)
    output, metrics, _ = asyncio.run(agents.remote_analysis(role, contexts, sources=sources))
    assert len(output) == 2 and metrics["split_batches"] == 1 and metrics["requests"] == 2
    assert model_wire == ["gpt-5-mini"] * 4


def test_direct_model_source_zip_to_published_release(model_wire, tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    source = Path(__file__).resolve().parents[1] / "sourcefiles.zip"
    assert cli.main(["run", str(source), "--name", "Direct model fixture"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "awaiting_review"
    assert first["agent_runtime"] == "direct"
    project = first["project"]
    with monkeypatch.context() as changed:
        changed.setenv("AZURE_OPENAI_DEPLOYMENT", "different")
        assert cli.main(["approve", project, "--revision", "1"]) == 1
        assert "Restore the run's Azure model endpoint and deployments" in capsys.readouterr().err
    before = len(model_wire)
    phase, policy = rework.recommend("Check discovery inventory.", ["discovery", "analysis", "documentation"])
    assert phase == "discovery" and policy["engine"] == "Local rules" and len(model_wire) == before
    assert cli.main(["rerun", project, "--automatic", "--comment", "Please take another look at what we received."]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["revision"] == 2 and second["status"] == "awaiting_review"
    assert any(entry.get("engine", "").startswith("A3 via ") for entry in second["history"])
    assert cli.main(["approve", project, "--revision", "2"]) == 0
    capsys.readouterr()
    assert cli.main(["publish", project]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "published"
    release = tmp_path / "release.zip"
    assert cli.main(["export", project, str(release)]) == 0
    with ZipFile(release) as archive:
        assert archive.testzip() is None
        doc = json.loads(archive.read("documentation.json"))
    assert doc["source_sha256"] == digest(source.read_bytes())
    assert len(doc["sections"]) == 15
    roles = doc["quality"]["model_execution"]["roles"]
    assert set(roles) == {"A1", "A2", "A3", "A4"}
    assert all(row["requests"] + row["cache_hits"] > 0 for row in roles.values())
    assert all(row["requests"] > 0 and row["input_tokens"] > 0 for row in first["quality"]["model_execution"]["roles"].values())
    assert len(model_wire) > 5


def test_ai_first_publishes_dependency_absent_from_regex_hints(model_wire, tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path / "store")
    monkeypatch.setattr(cli, "get_store", lambda: store)
    source = tmp_path / "no-hints.zip"
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/NOHINT.MBR", "**free\nchosenPgm = 'MISSINGPGM';\n")
        archive.writestr("DEMO/TOOLMAIN.MBR", "**free\nchosenPgm = 'TARGET';\n")
        archive.writestr("DEMO/TARGET.RPGLE", "**free\nreturn;\n")
    source.write_bytes(buffer.getvalue())
    assert cli.main(["run", str(source), "--name", "Original source fixture"]) == 0
    draft = json.loads(capsys.readouterr().out)
    assert draft["analysis_input"] == "source-v1"
    assert cli.main(["approve", draft["project"], "--revision", "1"]) == 0
    capsys.readouterr()
    assert cli.main(["publish", draft["project"]]) == 0
    release = json.loads(capsys.readouterr().out)
    with ZipFile(io.BytesIO(store.read(release["releases"][0]["bundle"]))) as archive:
        doc = json.loads(archive.read("documentation.json"))
        html = archive.read("index.html").decode()
    edges = {edge["target"]: edge for edge in doc["edges"]}
    edge = edges["MISSINGPGM"]
    assert edge["resolution"] == "unresolved"
    assert edge["id"].startswith("S") and edge["path"] == "DEMO/NOHINT.MBR"
    assert doc["quality"]["claims_by_certainty"]["unresolved"] >= 1
    assert "MISSINGPGM" in html
    assert any(ref["sha256"] == digest(b"**free\nchosenPgm = 'MISSINGPGM';\n")
               for row in doc["traceability"] for ref in row["evidence"])
    assert edges["TARGET"]["resolved"] == "DEMO/TARGET.RPGLE"
    assert len(edges["TARGET"]["evidence"]) == 2
