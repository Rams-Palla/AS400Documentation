import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app import agents, foundry, rework
from scripts import deploy_hosted_agents


@pytest.fixture
def hosted_config(monkeypatch):
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://account.services.ai.azure.com/api/projects/ibmi")
    monkeypatch.setenv("FOUNDRY_AGENT_RELEASE", "build-123")


def result_for(role):
    if role == "A4":
        return {"issues": [], "gaps": ["Independent review gap"]}
    if role == "Rework":
        return {"phase": "discovery", "reason": "Verify source inventory."}
    return {"claims": [{"section": "programs", "text": "Observed entry", "evidence": ["E1"]}], "gaps": []}


@pytest.mark.parametrize("role", foundry.ROLES)
def test_durable_side_uses_versioned_hosted_endpoint(monkeypatch, hosted_config, role):
    actual_client = httpx.AsyncClient
    methods = []

    class Identity:
        def get_token(self, scope):
            assert scope == "https://ai.azure.com/.default"
            return SimpleNamespace(token="test-entra-token")

        def close(self):
            methods.append("close")

    def route(request):
        methods.append(request.method)
        assert request.url.host == "account.services.ai.azure.com"
        assert f"/agents/as400-{role.lower()}-build-123/endpoint/" in request.url.path
        assert request.url.params["api-version"] == "v1"
        assert request.headers["Authorization"] == "Bearer test-entra-token"
        if request.url.path.endswith("/sessions"):
            assert json.loads(request.content)["version_indicator"]["agent_version"] == "1"
            return httpx.Response(201, json={"agent_session_id": "test-session"})
        if request.method == "DELETE":
            assert request.url.path.endswith("/sessions/test-session")
            return httpx.Response(204)
        assert request.url.path.endswith("/protocols/invocations")
        assert request.url.params["agent_session_id"] == "test-session"
        assert ("eligible_phases" if role == "Rework" else "evidence") in json.loads(request.content)
        return httpx.Response(200, json={"role": role, "model": "fixture", "data": result_for(role),
                                        "input_tokens": 32, "output_tokens": 19})

    monkeypatch.setattr(foundry, "credential", Identity)
    monkeypatch.setattr(foundry.httpx, "AsyncClient",
                        lambda **kwargs: actual_client(transport=httpx.MockTransport(route), **kwargs))
    if role == "Rework":
        assert asyncio.run(rework.foundry_plan("Check inventory.", ["discovery"])).model_dump() == result_for(role)
    else:
        context = agents.AgentContext(evidence=[{"id": "E1", "statement": "Program entry"}],
                                      claims=[], feedback="", sections=["programs"])
        data, usage, _ = asyncio.run(agents.foundry(role, [context]))
        assert data == [result_for(role)]
        assert usage["requests"] == 1
        assert usage["input_tokens"] == 32 and usage["output_tokens"] == 19
    assert methods == ["POST", "POST", "DELETE", "close"]


def test_native_host_executes_maf_with_typed_output_and_evidence_tool():
    pytest.importorskip("azure.ai.agentserver.invocations")
    pytest.importorskip("agent_framework.openai")
    from agent_framework.openai import OpenAIChatClient
    from httpx2 import AsyncClient, MockTransport, Response
    from openai import AsyncOpenAI

    from app.hosted_agent import create_host

    calls = []

    def send(request):
        calls.append(json.loads(request.content))
        return Response(200, json={
            "id": "resp_sdk_contract", "object": "response", "created_at": 1775000001,
            "model": "fixture", "status": "completed",
            "output": [{"id": "msg_1", "type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(result_for("A1")), "annotations": []}]}],
            "usage": {"input_tokens": 32, "output_tokens": 19, "total_tokens": 51,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    async def exercise():
        async with AsyncClient(transport=MockTransport(send)) as wire:
            async with AsyncOpenAI(api_key="fixture", base_url="https://fixture.invalid/openai/v1", http_client=wire) as provider:
                host = create_host("A1", OpenAIChatClient(model="fixture", async_client=provider), "fixture",
                                   configure_observability=None)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=host), base_url="http://test") as client:
                    context = agents.AgentContext(evidence=[{"id": "E1", "statement": "Program entry"}],
                                                  claims=[], feedback="", sections=["programs"])
                    invalid = await client.post("/invocations?agent_session_id=test", json={"role": "A4"})
                    assert invalid.status_code == 400
                    response = await client.post("/invocations?agent_session_id=test", json=context.model_dump())
                    assert response.status_code == 200, response.text
                    return response.json()

    result = asyncio.run(exercise())
    assert result == {"role": "A1", "model": "fixture", "data": result_for("A1"),
                      "input_tokens": 32, "output_tokens": 19}
    assert calls[0]["text"]["format"]["type"] == "json_schema"
    assert calls[0]["store"] is False
    assert calls[0]["tools"][0]["name"] == "lookup_evidence"


def test_register_hosted_versions_and_reuse_identical_release(monkeypatch):
    deployed = {}
    creations = []
    image = "registry.azurecr.io/as400-hosted-agent:build-123"

    def route(request):
        parts = request.url.path.split("/")
        if request.method == "POST":
            payload = json.loads(request.content)
            assert payload["definition"]["kind"] == "hosted"
            assert payload["definition"]["protocol_versions"] == [{"protocol": "invocations", "version": "2.0.0"}]
            creations.append(payload["name"])
            deployed[payload["name"]] = {"status": "active", "definition": payload["definition"]}
            return httpx.Response(201, json={})
        assert parts[-1] == "1"
        record = deployed.get(parts[-3])
        return httpx.Response(200, json=record) if record else httpx.Response(404)

    monkeypatch.setattr(deploy_hosted_agents.time, "sleep", lambda seconds: None)
    with httpx.Client(transport=httpx.MockTransport(route), base_url="https://fixture.invalid/") as client:
        deploy_hosted_agents.register(client, "build-123", image, "primary", "review")
        deploy_hosted_agents.register(client, "build-123", image, "primary", "review")
        assert len(creations) == 5
        assert deployed["as400-a4-build-123"]["definition"]["environment_variables"]["AS400_MODEL_DEPLOYMENT"] == "review"
        with pytest.raises(RuntimeError, match="different settings"):
            deploy_hosted_agents.register(client, "build-123", image, "other", "review")

