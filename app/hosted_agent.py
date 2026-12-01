"""Run one fixed MAF role inside its Microsoft Foundry Hosted Agent container."""
import asyncio
import json
import logging

from starlette.responses import JSONResponse

from .agents import AgentContext, AnalysisOutput, ReviewOutput, blueprint
from .config import ROOT, required
from .foundry import ROLES, InvocationResult, project_endpoint
from .rework import ReworkInput, ReworkPlan

MAX_INPUT = 128 * 1024
log = logging.getLogger(__name__)


def make_agent(role, context, client):
    from agent_framework import Agent, tool

    if role == "Rework":
        prompt = (ROOT / "blueprints/agents/Rework/task.md").read_text(encoding="utf-8")
        return Agent(client=client, name=role, instructions=prompt), ReworkPlan
    profile, prompt, tool_registry, _ = blueprint(role)
    allowed = {entry["id"]: entry for entry in context.evidence}

    def lookup_evidence(evidence_id: str) -> str:
        """Read an evidence record already present in the current request."""
        return json.dumps(allowed.get(evidence_id, {"missing": True}), ensure_ascii=False)

    tools = [tool(lookup_evidence)] if "lookup_evidence" in profile["tools"] and "lookup_evidence" in tool_registry else []
    schema = ReviewOutput if role == "A4" else AnalysisOutput
    return Agent(client=client, name=role, instructions=prompt, tools=tools), schema


async def run_role(role, payload, client, model):
    context = (ReworkInput if role == "Rework" else AgentContext).model_validate(payload)
    agent, schema = make_agent(role, context, client)
    async with asyncio.timeout(140):
        response = await agent.run(context.model_dump_json(), options={
            "response_format": schema, "store": False, "max_tokens": 560 if role == "Rework" else 3000,
        })
    result = schema.model_validate(response.value) if response.value is not None else schema.model_validate_json(response.text)
    usage = response.usage_details or {}
    return InvocationResult(role=role, model=model, data=result.model_dump(),
                            input_tokens=usage.get("input_token_count") or 0,
                            output_tokens=usage.get("output_token_count") or 0)


def create_host(role, client, model, **host_options):
    from azure.ai.agentserver.invocations import InvocationAgentServerHost

    if role not in ROLES:
        raise ValueError("Unregistered hosted agent role.")
    host = InvocationAgentServerHost(**host_options)

    @host.invoke_handler
    async def handle(request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_INPUT:
                return JSONResponse({"error": "Agent input exceeds the request limit."}, status_code=413)
        try:
            payload = json.loads(body)
            (ReworkInput if role == "Rework" else AgentContext).model_validate(payload)
        except ValueError:
            return JSONResponse({"error": "Invalid input for this hosted agent role."}, status_code=400)
        try:
            result = await run_role(role, payload, client, model)
        except Exception as exc:
            log.warning("Hosted %s invocation failed (%s)", role, type(exc).__name__)
            return JSONResponse({"error": "Hosted agent execution failed."}, status_code=502)
        return JSONResponse(result.model_dump())

    return host


def main():
    from agent_framework.foundry import FoundryChatClient
    from azure.identity import DefaultAzureCredential

    role, endpoint, model = required("AS400_AGENT_ROLE", "FOUNDRY_PROJECT_ENDPOINT", "AS400_MODEL_DEPLOYMENT")
    with DefaultAzureCredential() as identity:
        client = FoundryChatClient(project_endpoint=project_endpoint(endpoint), model=model, credential=identity)
        create_host(role, client, model).run()


if __name__ == "__main__":
    main()

