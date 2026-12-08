"""Version-specific SME feedback and engineering disposition."""
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .agents import TITLES
from .store import Conflict, digest

REWORK_PHASES = ("ingestion", "discovery", "analysis", "documentation", "evidence", "assembly")
ATTACHMENT_TYPES = {".txt", ".md", ".csv", ".json", ".pdf", ".png", ".jpg", ".jpeg"}
MAX_ATTACHMENT = 5 * 1024 * 1024


class FeedbackItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    section: str
    comment: str = Field(min_length=1, max_length=600)
    lane: str
    claim_id: str | None = None
    rule_id: str | None = None
    severity: Literal["note", "minor", "major", "critical"] = "note"
    source_path: str | None = None
    source_line: int | None = Field(default=None, ge=1)
    anchor: str | None = Field(default=None, max_length=150)
    phase: str | None = None
    attachments: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("section")
    @classmethod
    def known_section(cls, value):
        if value not in TITLES:
            raise ValueError("Use a documentation section ID.")
        return value

    @model_validator(mode="after")
    def check_target(self):
        if self.lane not in {"agent", "engineering"}:
            raise ValueError("Use the agent or engineering lane.")
        if self.phase is not None and self.phase not in REWORK_PHASES or self.lane == "engineering" and not self.phase:
            raise ValueError("Engineering feedback requires a valid restart phase.")
        if self.source_line is not None and not self.source_path:
            raise ValueError("Provide a source path with a line number.")
        if self.anchor:
            anchor = urlsplit(self.anchor)
            if not self.anchor.startswith("#") or not anchor.fragment:
                raise ValueError("Use a local HTML fragment, such as #rules.")
        return self


class FeedbackPacket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_revision: int = Field(ge=1)
    items: list[FeedbackItem] = Field(min_length=1, max_length=20)


def read_packet(path, project_id, store, document):
    with path.open("rb") as stream:
        raw = stream.read(128 * 1024 + 1)
    if len(raw) > 128 * 1024:
        raise ValueError("Feedback JSON exceeds 128 KiB.")
    packet = FeedbackPacket.model_validate_json(raw)
    folder = path.resolve().parent
    claims = {c["id"]: s["id"] for s in document["sections"] for c in s["claims"]}
    rules = document.get("rules", {})
    members = {row["path"]: row["line_count"] for row in document["inventory"]}
    output = []
    total = 0
    for item in packet.items:
        if item.claim_id and claims.get(item.claim_id) != item.section:
            raise ValueError("Feedback claim does not exist in its selected draft section.")
        if item.rule_id and (item.rule_id not in rules or item.section != "rules" or
                             item.claim_id and item.claim_id not in rules[item.rule_id]["claim_ids"]):
            raise ValueError("Feedback rule does not exist in its selected draft section.")
        if item.source_path and (item.source_path not in members or
                item.source_line is not None and item.source_line > members[item.source_path]):
            raise ValueError("Feedback source reference is outside the selected draft inventory.")
        record = item.model_dump(exclude={"attachments"})
        record.update(id=uuid4().hex, attachments=[], disposition="open")
        for entry in item.attachments:
            relative = Path(entry)
            attachment = (folder / relative).resolve()
            if relative.is_absolute() or not attachment.is_relative_to(folder) or attachment.suffix.lower() not in ATTACHMENT_TYPES:
                raise ValueError("Use an approved attachment format inside the feedback file's folder.")
            with attachment.open("rb") as stream:
                data = stream.read(MAX_ATTACHMENT + 1)
            total += len(data)
            if len(data) > MAX_ATTACHMENT or total > 20 * 1024 * 1024:
                raise ValueError("Feedback attachments exceed the size limit.")
            sha = digest(data)
            key = f"{project_id}/review-attachments/{sha}"
            store.put(key, data)
            record["attachments"].append({"name": attachment.name, "sha256": sha, "key": key})
        output.append(record)
    return {"draft_revision": packet.draft_revision, "items": output}


def feedback_item(run, item_id):
    for packet in run.get("review_feedback", []):
        for item in packet["items"]:
            if item["id"] == item_id:
                return packet, item
    raise Conflict("Feedback item was not found on this run.")


def feedback_text(items):
    parts = []
    for item in items:
        target = " ".join(str(item[key]) for key in ("claim_id", "rule_id", "source_path", "source_line", "anchor") if item.get(key))
        parts.append(f'{TITLES[item["section"]]} {target}: {item["comment"]}')
    result = "\n".join(parts)
    if len(result) > 4000:
        raise Conflict("Submit fewer feedback items in one rework request.")
    return result


def approval_ready(run, draft):
    for packet in run.get("review_feedback", []):
        for item in packet["items"]:
            if item["lane"] == "agent" and item.get("severity") == "critical":
                if not item.get("addressed") or not any(
                        item["id"] in row.get("feedback_ids", []) and packet["draft_revision"] < row["revision"] <= draft["revision"]
                        for row in run["history"]):
                    raise Conflict("Resolve critical SME agent feedback on a re-executed revision before approval.")
            if item["lane"] != "engineering":
                continue
            addressed = item.get("addressed")
            if not addressed or draft["revision"] <= addressed["revision"]:
                raise Conflict("Resolve the engineering feedback and regenerate the draft before approval.")
            if not any(row.get("feedback_ids") and item["id"] in row["feedback_ids"]
                       and addressed["revision"] < row["revision"] <= draft["revision"]
                       for row in run["history"]):
                raise Conflict("Re-execute from the engineering feedback's required phase before approval.")

