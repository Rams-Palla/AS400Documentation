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
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "primary")
    monkeypatch.setenv("AZURE_OPENAI_REVIEW_DEPLOYMENT", "review")
    monkeypatch.setenv("FOUNDRY_TPM_PER_LANE", "1000000000")
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    for module in (agents, cli, rework, workflow):
        monkeypatch.setattr(module, "AGENT_RUNTIME", "direct")
    called = []
    real_client = openai.AsyncOpenAI

    class Identity:
        def get_token(self, scope):
            assert scope == "https://cognitiveservices.azure.com/.default"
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
        response_format = payload["text"]["format"]
        assert response_format["type"] == "json_schema"
        schema = response_format["schema"]["properties"]
        if "phase" in schema:
            output = {"phase": "discovery", "reason": "Verify the inventory."}
        elif "issues" in schema:
            assert payload["model"] == "review"
            output = {"issues": [], "gaps": []}
        else:
            assert payload["model"] == "primary"
            assert payload["tools"][0]["name"] == "lookup_evidence"
            output = {"claims": [], "gaps": []}
            if "dependencies" in schema:
                output["dependencies"] = []
                assert "read_source" in {tool["name"] for tool in payload["tools"]}
        messages = [part["text"] for message in payload["input"] if message.get("role") == "user"
                    for part in message["content"] if part.get("type") == "input_text"]
        context = json.loads(messages[0].split("\nReturn one concise")[0])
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
        if incomplete:
            assert payload["max_output_tokens"] == incomplete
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
            result["output"][0]["content"][0]["text"] = '{"claims": [{"text": "partial source content'
        if tool_request:
            result["output"] = [{"type": "function_call", "id": "fc_read", "call_id": "call_read",
                                 "name": "read_source", "arguments": '{"member":"TARGET","line":1}',
                                 "status": "completed"}]
        return Response(200, json=result)

    monkeypatch.setattr(direct, "credential", Identity)
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: real_client(
        http_client=AsyncClient(transport=MockTransport(send)), **kwargs))
    return called


@pytest.mark.parametrize("use_key", [False, True])
def test_check_model_calls_all_roles_without_creating_project(model_wire, monkeypatch, capsys, use_key):
    if use_key:
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", "fixture-resource-key")
        monkeypatch.setattr(direct, "credential", lambda: pytest.fail("A local API key does not require Entra sign-in."))
    monkeypatch.setattr(cli, "get_store", lambda: pytest.fail("The live check must not access the project store."))
    assert cli.main(["check-model"]) == 0
    check = json.loads(capsys.readouterr().out)
    assert [row["role"] for row in check["roles"]] == ["A1", "A2", "A3", "A4"]
    assert model_wire == ["primary", "primary", "primary", "review"]
    assert all(row["input_tokens"] == 32 and row["output_tokens"] == 19 for row in check["roles"])


@pytest.mark.parametrize("second_incomplete", [False, True])
def test_check_model_handles_truncated_structured_output(model_wire, incomplete_responses, capsys, second_incomplete):
    incomplete_responses[1] = 3000
    if second_incomplete:
        incomplete_responses[2] = 6000
    assert cli.main(["check-model"]) == int(second_incomplete)
    output = capsys.readouterr()
    assert len(model_wire) == (2 if second_incomplete else 5)
    if second_incomplete:
        assert "Structured output failed validation after one retry (json_invalid)" in output.err
        assert "partial source content" not in output.err
    else:
        assert len(json.loads(output.out)["roles"]) == 4


def test_a2_splits_invalid_source_response_after_model_retry(model_wire, incomplete_responses):
    incomplete_responses.update({1: 3000, 2: 6000})
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("DEMO/SPLIT.RPGLE", "**free\n" + "field = 1;\n" * 16)
    data = buffer.getvalue()
    discovery = discover(data)
    sources = SourceEvidence(data, discovery)
    sections = agents.blueprint("A2")[0]["sections"]
    contexts = agents.source_contexts(discovery, sources, "", sections, "A2")
    output, metrics, _ = asyncio.run(agents.remote_analysis("A2", contexts, sources=sources))
    assert len(output) == 2 and metrics["split_batches"] == 1 and metrics["requests"] == 2
    assert model_wire == ["primary"] * 4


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
