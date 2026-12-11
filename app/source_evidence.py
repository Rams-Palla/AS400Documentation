"""Bounded, read-only evidence from a run's immutable IBM i source export."""
import os
import re
from collections import defaultdict
from functools import lru_cache

from .discovery import DDS, PROGRAMS, decode, manifest, unpack
from .manual import redact_lines
from .store import digest

SOURCE_KINDS = PROGRAMS | DDS | {"Db2 SQL", "Copybook", "Binder", "Operational notes",
                                 "Operational script", "Text", "Other"}
EVIDENCE_ID = re.compile(r"S([a-f0-9]{32})-(\d{1,8})")
SPAN_BYTES = 1600


class SourceEvidence:
    def __init__(self, archive, discovery):
        if digest(archive) != discovery["archive_sha256"]:
            raise ValueError("Source archive does not match the discovery fingerprint.")
        self.archive_sha256 = discovery["archive_sha256"]
        self.policy = os.getenv("IBMI_SQL_EVIDENCE_POLICY", "structured")
        protected = os.getenv("IBMI_PROTECTED_LITERALS", "")
        self.policy_signature = digest(f"projected-source-v2:{self.policy}:{protected}".encode())
        self.files = unpack(archive)
        self.metadata = manifest(self.files)
        self.paths = {row["path"]: row for row in discovery["inventory"] if row["kind"] in SOURCE_KINDS}
        self.members = defaultdict(list)
        self.ids = {}
        for path, row in self.paths.items():
            self.ids[digest(path.encode())[:32]] = path
            self.members[row["member"].casefold()].append(path)

        self.spans = lru_cache(maxsize=128)(self._spans)

    def lines(self, path):
        row = self.paths[path]
        raw = self.files[path]
        if digest(raw) != row["sha256"]:
            raise ValueError("A source member does not match its inventory fingerprint.")
        body, _, _ = decode(path, raw, self.metadata.get(path.casefold(), {}))
        if any(ord(char) < 32 and char not in "\t\n\r\f" for char in body):
            return ()
        lines = body.splitlines()
        if len(lines) != row["line_count"]:
            raise ValueError("Decoded source line count does not match the inventory.")
        return lines

    def _spans(self, path):
        lines = self.lines(path)
        redacted = tuple(redact_lines(lines, structural=self.paths[path]["kind"] in PROGRAMS))
        records = []
        source_id = digest(path.encode())[:32]

        def put(first, last, code, column=None):
            if column is None:
                text = "\n".join(redacted[first - 1:last])
            elif redacted[first - 1] != lines[first - 1]:
                text = redacted[first - 1] if column == 1 else "[data or secret redacted]"
            else:
                text = code
            record = {"id": f"S{source_id}-{len(records) + 1}", "category": "original source",
                      "path": path, "start": first, "end": last, "source": text,
                      "sha256": self.paths[path]["sha256"]}
            if column is not None:
                record.update(column=column, end_column=column + len(code) - 1)
            records.append(record)

        start, group, size = 1, [], 0
        for number, line in enumerate(lines, 1):
            width = len(line.encode()) + 1
            if group and (len(group) >= 12 or size + width > SPAN_BYTES):
                put(start, number - 1, "\n".join(group))
                group, size = [], 0
            if not group:
                start = number
            if width > SPAN_BYTES:
                for offset in range(0, len(line), 399):
                    put(number, number, line[offset:offset + 399], offset + 1)
            else:
                group.append(line)
                size += width
        if group:
            put(start, len(lines), "\n".join(group))
        return tuple(records)

    def resolve(self, key):
        match = EVIDENCE_ID.fullmatch(key)
        if match and match[1] in self.ids:
            records = self.spans(self.ids[match[1]])
            number = int(match[2])
            if 1 <= number <= len(records) and records[number - 1]["id"] == key:
                return records[number - 1]
        return None

    def read(self, member, line):
        if member in self.paths:
            paths = [member]
        else:
            paths = self.members.get(member.casefold(), [])
        if len(paths) != 1:
            return {"status": "ambiguous" if paths else "missing", "candidates": paths[:8]}
        path = paths[0]
        record = next((span for span in self.spans(path) if span["start"] <= line <= span["end"]), None)
        return record or {"status": "unavailable", "path": path}

    def index(self):
        return [path for path, row in self.paths.items() if row["line_count"]]
