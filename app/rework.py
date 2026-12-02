"""Recommend a restart phase without changing workflow state."""
import asyncio
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .config import AGENT_RUNTIME
from .direct import RUNTIME as DIRECT_RUNTIME, DirectAgent
from .store import Conflict

Phase = Literal["ingestion", "discovery", "analysis", "documentation", "evidence", "assembly"]
REASON = {
    "ingestion": "The feedback concerns obtaining or opening the source archive.",
    "discovery": "The feedback concerns source inventory, parsing, or dependency candidates.",
    "analysis": "The feedback concerns the interpretation of source behavior, data, or integrations.",
    "documentation": "The feedback concerns the written documentation or missing sections.",
    "evidence": "The feedback concerns validating claims against their citations.",
    "assembly": "The feedback concerns packaging or presentation of the rendered documentation.",
}
SIGNALS = {
    "ingestion": r"\b(?:re-?upload|re-?import|corrupt(?:ed)? (?:zip|archive)|invalid zip|wrong archive|archive (?:is )?(?:corrupt|invalid)|mapped folder|staged export|sftp transfer)\b",
    "discovery": r"\b(?:inventory|manifest|ccsid|encoding|decode|parser|dependency graph|missing (?:source )?(?:members?|files?)|(?:detect|discover|resolve) (?:the )?(?:dependencies|members|files))\b",
    "analysis": r"\b(?:business rules?|program (?:logic|analysis)|processing logic|batch (?:order|sequence)|call chain|data (?:flow|model|lineage)|join logic|(?:explain|correct|reinterpret) (?:the )?(?:logic|calculation|eligibility|behavior))\b",
    "documentation": r"\b(?:rewrite|rephrase|summarize|wording|clarify|executive (?:overview|summary)|missing (?:deliverable|section)|(?:add|expand|revise) (?:the )?(?:documentation|section|overview|summary))\b",
    "evidence": r"\b(?:citation(?:s)?|traceability|unsupported claims?|(?:verify|validate|audit) (?:the )?(?:claims|evidence|citations)|evidence review)\b",
    "assembly": r"\b(?:html|doxygen|render(?:ing|ed)?|broken links?|hyperlinks?|download package|zip package|page layout)\b",
}
EXPLICIT = {
    "ingestion": r"(?:source )?(?:intake|ingestion)",
    "discovery": r"(?:source )?discovery",
    "analysis": r"(?:program and data |program or data |program |data )?analysis",
    "documentation": r"(?:documentation generation|authoring|documentation phase)",
    "evidence": r"(?:evidence review|evidence validation)",
    "assembly": r"(?:documentation )?assembly",
}


class ReworkPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phase: Phase | None
    reason: str


class ReworkInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedback: str
    eligible_phases: dict[Phase, str]


def explicit_phases(feedback):
    return [phase for phase, name in EXPLICIT.items() if re.search(
        rf"\b(?:rerun|re-run|re-execute|repeat|restart(?:\s+from)?|start\s+(?:again\s+)?from)\s+(?:the\s+)?{name}\b",
        feedback, re.I)]


def local_plan(feedback, eligible):
    match = explicit_phases(feedback)
    if match:
        choices = match
    else:
        choices = [phase for phase, pattern in SIGNALS.items() if re.search(pattern, feedback, re.I)]
    selected = next((phase for phase in eligible if phase in choices), None)
    if match and any(phase not in eligible for phase in match):
        return ReworkPlan(phase=None, reason="An explicitly requested phase is outside the current execution.")
    if not selected:
        return ReworkPlan(phase=None, reason="The feedback does not identify an available phase clearly enough.")
    return ReworkPlan(phase=selected, reason=REASON[selected])


async def direct_plan(feedback, eligible):
    payload = ReworkInput(feedback=feedback, eligible_phases={phase: REASON[phase] for phase in eligible})
    async with DirectAgent("A3") as agent:
        result = await agent.invoke(payload.model_dump(), feedback_routing=True)
    return ReworkPlan.model_validate(result.data)


def recommend(feedback, eligible):
    if not feedback.strip():
        raise Conflict("Enter SME feedback before requesting automatic phase selection.")
    plan, engine = local_plan(feedback, eligible), "Local rules"
    if AGENT_RUNTIME == "direct" and not plan.phase and not explicit_phases(feedback):
        try:
            plan = asyncio.run(direct_plan(feedback, eligible))
        except Exception as exc:
            raise Conflict("The remote model could not route the feedback. Try again or select a phase manually.") from exc
        engine = f"A3 via {DIRECT_RUNTIME}"
    if not plan.phase or plan.phase not in eligible:
        raise Conflict("The feedback did not identify an available restart phase. Specify the issue or select a phase manually.")
    return plan.phase, {"engine": engine, "reason": plan.reason.strip()[:280] or REASON[plan.phase]}

