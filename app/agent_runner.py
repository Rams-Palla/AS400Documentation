"""Shared MAF role contracts, instructions and request-scoped tools."""
import asyncio
import json
from enum import Enum
from functools import lru_cache

from pydantic import ValidationError, create_model

from .agents import AgentContext, SourceAuthorOutput, SourceClaim, blueprint, output_contract, section_template
from .config import ROOT
from .direct import InvocationResult
from .rework import ReworkInput, ReworkPlan
from .telemetry import record


class InvalidModelOutput(RuntimeError):
    """The model response failed validation without exposing its contents."""


class OutputValidationFailed(InvalidModelOutput):
    """The structured response remained invalid after the model retry."""


def remap_claim_evidence(claim, ids):
    row = {**claim, "evidence": [ids.get(key, key) for key in claim.get("evidence", [])]}
    if detail := claim.get("detail"):
        if "evidence_locations" in detail:
            row["detail"] = {**detail, "evidence_locations": [
                {**location, "evidence_id": ids.get(location["evidence_id"], location["evidence_id"])}
                for location in detail["evidence_locations"]]}
    return row


def alias_request_evidence(context):
    """Use short IDs in authoring requests and retain the real source IDs for validation."""
    keys = {ref["id"]: f"R{number}" for number, ref in enumerate(context.evidence, 1)}
    return context.model_copy(update={
        "evidence": [{**ref, "id": keys[ref["id"]]} for ref in context.evidence],
        "claims": [remap_claim_evidence(row, keys) for row in context.claims],
        "static_hints": [{**row, "support_id": keys.get(row["support_id"], row["support_id"])}
                         if "support_id" in row else row for row in context.static_hints],
    }), {alias: source for source, alias in keys.items()}


def restore_evidence_ids(output, aliases):
    return {**output, "claims": [remap_claim_evidence(claim, aliases) for claim in output["claims"]]}


@lru_cache(maxsize=64)
def scoped_author_contract(sections, references):
    section = Enum("RequestedSection", {f"section_{i}": value for i, value in enumerate(sections)}, type=str)
    fields = {"section": (section, ...)}
    if references:
        evidence = Enum("RequestEvidence", {f"ref_{i}": value for i, value in enumerate(references)}, type=str)
        fields["evidence"] = (list[evidence], ...)
    claim = create_model("ScopedAuthorFinding", __base__=SourceClaim, **fields)
    return create_model("ScopedAuthorOutput", __base__=SourceAuthorOutput, claims=(list[claim], ...))


def make_agent(role, context, client, feedback_routing, sources, source_reads):
    from agent_framework import Agent, tool

    if feedback_routing:
        if role != "A3":
            raise ValueError("Only A3 can interpret ambiguous documentation feedback.")
        _, instructions, _, _ = blueprint(role)
        task = (ROOT / "blueprints/agents/A3/rework.md").read_text(encoding="utf-8")
        prompt = f"{instructions}\n\nFor this request, perform only the feedback routing task below.\n{task}"
        return Agent(client=client, name=role, instructions=prompt), ReworkPlan
    profile, prompt, tool_registry, _ = blueprint(role)
    if role == "A3" and sources is not None:
        prompt += "\n\nUse the assigned Golden Templates as the content and depth contract. Examples illustrate style only.\n"
        prompt += "\n\n".join(section_template(section) for section in context.sections)
    allowed = {entry["id"]: entry for entry in context.evidence}

    def lookup_evidence(evidence_id: str) -> str:
        """Read an evidence record already present in the current request."""
        return json.dumps(allowed.get(evidence_id, {"missing": True}), ensure_ascii=False)

    tools = [tool(lookup_evidence)] if "lookup_evidence" in profile["tools"] and "lookup_evidence" in tool_registry else []
    if (sources is not None and role in {"A1", "A2", "A4"}
            and "read_source" in profile["tools"] and "read_source" in tool_registry):
        reads = 0

        def read_source(member: str, line: int = 1) -> str:
            """Read a bounded span from an exported member by exact relative path or unique member name."""
            nonlocal reads
            if reads >= 4:
                return '{"status":"limit_reached"}'
            reads += 1
            found = sources.read(member, line)
            if "id" in found:
                source_reads.append(found["id"])
            return json.dumps(found, ensure_ascii=False)

        tools.append(tool(read_source))
    schema = (scoped_author_contract(tuple(dict.fromkeys(context.sections)), tuple(allowed))
              if role == "A3" and sources is not None and context.sections else output_contract(role, sources is not None))
    return Agent(client=client, name=role, instructions=prompt, tools=tools), schema


async def run_role(role, payload, client, model, *, feedback_routing=False, sources=None):
    from agent_framework.exceptions import ChatClientException

    context = (ReworkInput if feedback_routing else AgentContext).model_validate(payload)
    aliases = {}
    if role == "A3" and sources is not None and not feedback_routing:
        context, aliases = alias_request_evidence(context)
    source_reads = []
    agent, schema = make_agent(role, context, client, feedback_routing, sources, source_reads)
    for attempt in range(2):
        prompt = context.model_dump_json()
        if attempt:
            prompt += "\nReturn one concise, complete JSON object matching the required schema."
            if not feedback_routing:
                prompt += " Use only the supplied evidence and cite the most relevant IDs."
            if role == "A2" and sources is not None:
                prompt += " Group repeated operations and related fields. Describe each distinct dependency once."
        try:
            async with asyncio.timeout(140):
                response = await agent.run(prompt, options={
                    "response_format": schema, "store": False, "truncation": "disabled",
                })
            if str(response.finish_reason) == "content_filter":
                raise InvalidModelOutput("Azure filtered the model response.")
            if str(response.finish_reason) == "length":
                if attempt:
                    raise OutputValidationFailed("Azure reached its response token limit after one retry.")
                record("agent.validation_retries", 1, {"agent": role}, kind="counter")
                continue
            result = (schema.model_validate(response.value) if response.value is not None
                      else schema.model_validate_json(response.text))
            if role == "A4":
                expected = {claim["id"] for claim in context.claims}
                returned = [entry.claim_id for entry in result.verdicts]
                if len(returned) != len(expected) or set(returned) != expected:
                    if attempt:
                        raise OutputValidationFailed("Each assertion must have exactly one verdict.")
                    record("agent.validation_retries", 1, {"agent": role}, kind="counter")
                    continue
        except (ChatClientException, ValidationError) as exc:
            invalid = exc.__cause__ if isinstance(exc, ChatClientException) else exc
            if not isinstance(invalid, ValidationError):
                raise
            if attempt:
                codes = ", ".join(sorted({issue["type"] for issue in invalid.errors(
                    include_url=False, include_context=False, include_input=False)}))
                raise OutputValidationFailed(f"Structured output failed validation after one retry ({codes}).") from exc
            record("agent.validation_retries", 1, {"agent": role}, kind="counter")
        else:
            break
    usage = response.usage_details or {}
    data = result.model_dump(mode="json")
    if aliases:
        data = restore_evidence_ids(data, aliases)
    return InvocationResult(role=role, model=model, data=data,
                            input_tokens=usage.get("input_token_count") or 0,
                            output_tokens=usage.get("output_token_count") or 0, source_reads=source_reads)
