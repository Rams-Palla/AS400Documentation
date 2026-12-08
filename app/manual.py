"""Deterministic projections for the maintenance manual and quality gates."""
import re
from collections import Counter, defaultdict
from bisect import bisect_right

from .catalog import DATABASE_KINDS
from .store import digest

SECRET = re.compile(r"""(?i)(\b(?:password|passwd|pwd|api[_-]?key|access[_-]?token|client[_-]?secret|accountkey)\s*(?:[:=]|\()\s*)(?:"[^"]*"|'[^']*'|[^\s;,)>]+)""")
AUTH = re.compile(r"(?i)(\bAuthorization\s*[:=]\s*Bearer\s+)\S+")
INSERT = re.compile(r"(?i)(\bINSERT\s+INTO\b.*?\bVALUES\s*)\(.*", re.S)
ENV_SECRET = re.compile(r"(?i)(\bENVVAR\(\s*['\"]?(?:password|passwd|pwd|api[_-]?key|access[_-]?token|client[_-]?secret)['\"]?\s*\).*?\bVALUE\s*\(\s*)(?:'[^']*'|\"[^\"]*\"|[^)]+)")
RPG_ACCESS = re.compile(r"^\s*(CHAIN|READ|READE|READP|SETLL|WRITE|UPDATE|DELETE|EXFMT)\s*(?:\([^)]*\))?\s+([^;]+);", re.I)
FILE_USE = re.compile(r"^\s*DCL-F\s+([\w@$#]+)", re.I)
SCREEN_KEY = re.compile(r"\b(CA|CF)(\d\d)\s*\(([^)]*)\)", re.I)
SELECT = re.compile(r"\bSELECT\s+(.+?)\s+INTO\s+(.+?)\s+FROM\s+", re.I | re.S)
SQL_FIELD = re.compile(r"(?:(\w+)\.)?(\w+)")
SQL_CLAUSES = {"where", "join", "on", "group", "order", "having", "fetch", "for", "with",
               "inner", "left", "right", "outer", "cross", "union"}
SQL_FROM = re.compile(r"\b(?:FROM|JOIN)\s+((?:[\w@$#]+[./])?[\w@$#]+)(?:\s+(?:AS\s+)?"
                      rf"(?!(?:{'|'.join(sorted(SQL_CLAUSES))})\b)([\w@$#]+))?", re.I)
CRUD = {"CHAIN": "read", "READ": "read", "READE": "read", "READP": "read", "SETLL": "position",
        "WRITE": "create", "UPDATE": "update", "DELETE": "delete", "EXFMT": "display",
        "SQL read": "read", "SQL insert": "create", "SQL update": "update", "SQL delete": "delete"}


def redact_text(value):
    value = SECRET.sub(r"\1[redacted]", value)
    value = AUTH.sub(r"\1[redacted]", value)
    value = ENV_SECRET.sub(r"\1[redacted]", value)
    return INSERT.sub(r"\1([data payload redacted])", value)


def redact_lines(lines):
    """Project data values without changing original line coordinates."""
    pending_insert = in_values = False
    for line in lines:
        if re.match(r"^\s*INSERT\s+INTO\b", line, re.I):
            pending_insert = True
        if in_values:
            projected = "[data payload redacted]"
        elif pending_insert and (values := re.search(r"\bVALUES\s*\(?", line, re.I)):
            projected = redact_text(line[:values.end()].rstrip(" (") + " ([data payload redacted])")
            in_values = True
        else:
            projected = redact_text(line)
        if ";" in line:
            pending_insert = in_values = False
        yield projected


def redact_record(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_record(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_record(item) for key, item in value.items()}
    return value


def stable_id(prefix, *parts):
    return prefix + "-" + digest("\x00".join(str(part).strip().casefold() for part in parts).encode())[:24]


def verdicts_for(review):
    priority = {"supported": 0, "qualified": 1, "unsupported": 2, "contradictory": 3}
    verdicts = {}
    for entry in review.get("verdicts", []):
        previous = verdicts.get(entry["claim_id"])
        if previous is None or priority[entry["status"]] > priority[previous["status"]]:
            verdicts[entry["claim_id"]] = entry
    return verdicts


def evidence_status(verdict, flags):
    if flags:
        return "blocking issue"
    return verdict["status"] if verdict else "not validated"


def reconcile_edges(discovery, reviewed, snapshot):
    """Prefer checked declaration edges at the same call site; keep distinct reviewed findings."""
    facts = {row["id"]: row for row in discovery["facts"]}
    base = {}
    candidates = defaultdict(list)
    checked = {}

    def signature(edge):
        category = "program" if edge["category"] in {"program call", "program invocation"} else edge["category"]
        return edge["path"], category, re.sub(r"\s+", "", edge["target"]).upper()

    for edge in discovery["edges"]:
        path = edge["path"]
        fact = facts.get(edge["id"])
        if not fact or path not in snapshot.paths:
            continue
        if path not in checked:
            checked[path] = len(snapshot.lines(path))
        if fact["path"] != path or fact["start"] != edge["start"] or not 1 <= edge["start"] <= checked[path]:
            continue
        row = {**edge, "provenance": "deterministic declaration", "evidence": [edge["id"]]}
        base[edge["id"]] = row
        candidates[signature(edge)].append(row)
    extras = []
    for edge in reviewed:
        spans = [snapshot.resolve(key) for key in edge.get("evidence", [])]
        matches = [row for row in candidates[signature(edge)]
                   if any(span and span["path"] == row["path"] and span["start"] <= row["start"] <= span["end"]
                          for span in spans)]
        if len(matches) == 1:
            row = matches[0]
            if not edge["resolved"] or row["resolved"] == edge["resolved"]:
                row["evidence"] = list(dict.fromkeys([*row["evidence"], *edge.get("evidence", [])]))
                row.setdefault("supporting_claims", []).append(edge["claim_id"])
                continue
        extras.append({**edge, "provenance": "reviewed agent finding"})
    return [*base.values(), *extras]


def sql_projection(path, lines, database):
    """Resolve bare or qualified fields projected directly into RPG host variables."""
    statement = []
    start_line = 1
    for line, text in enumerate(lines, 1):
        clean = re.sub(r"'(?:[^']|'')*'|//.*|--.*", " ", text)
        if re.search(r"\bEXEC\s+SQL\s+SELECT\b", clean, re.I):
            statement, start_line = [clean], line
        elif statement:
            statement.append(clean)
        if not statement or ";" not in clean:
            continue
        sql = "\n".join(statement).split(";", 1)[0]
        statement = []
        if len(re.findall(r"\bSELECT\b", sql, re.I)) != 1 or " UNION " in sql.upper():
            continue
        selected = SELECT.search(sql)
        if not selected:
            continue
        bindings, named = [], {}
        for match in SQL_FROM.finditer(sql, selected.start(2)):
            target = match[1].replace("/", ".").upper()
            choices = database.get(target, ())
            if len(choices) != 1:
                break
            layout = choices[0]
            alias = match[2]
            aliases = [target.split(".")[-1]]
            if alias and alias.casefold() not in SQL_CLAUSES:
                aliases.append(alias.upper())
            for name in aliases:
                named.setdefault(name, []).append(layout)
            bindings.append(layout)
        else:
            projection = selected[1].split(",")
            destinations = selected[2].split(",")
            if len(projection) != len(destinations):
                continue
            end_lines = [match.start() for match in re.finditer("\n", sql)]
            offset = selected.start(1)
            for expression, destination in zip(projection, destinations, strict=True):
                field = SQL_FIELD.fullmatch(expression.strip())
                host = re.fullmatch(r":([\w@$#]+)", destination.strip())
                location = offset + len(expression) - len(expression.lstrip())
                offset += len(expression) + 1
                if not (field and host):
                    continue
                candidates = named.get(field[1].upper(), []) if field[1] else bindings
                definitions = [(entry, column) for entry in candidates for column in entry["fields"]
                               if column["name"].upper() == field[2].upper()]
                if len(definitions) != 1:
                    continue
                layout, column = definitions[0]
                yield {"program": path, "line": start_line + bisect_right(end_lines, location),
                       "field": column["name"], "layout": layout["id"], "origin": layout["path"],
                       "declaration_line": column["line"], "flow": "SQL projection into host variable",
                       "destination": host[1].upper()}


def source_references(doc, snapshot):
    """Resolve only named file/record targets and keep exact call-site line numbers."""
    if snapshot is None:
        return [], [], []
    paths = {row["path"]: row for row in doc["inventory"]}
    layouts = defaultdict(list)
    database = defaultdict(list)
    for layout in doc["record_layouts"]:
        layouts[layout["path"]].append(layout)
        if layout["kind"] in DATABASE_KINDS:
            member = paths[layout["path"]]
            simple = layout["name"] if layout["kind"] == "Db2 SQL" else member["member"]
            keys = {simple.upper(), simple.upper().split(".")[-1]}
            if member["library"] and "." not in simple:
                keys.add(f'{member["library"]}.{simple}'.upper())
            for key in keys:
                database[key].append(layout)
    access, fields, screens = [], [], []
    for path, row in paths.items():
        if path not in snapshot.paths:
            continue
        lines = snapshot.lines(path)
        if row["kind"] == "SQLRPGLE":
            fields.extend(sql_projection(path, lines, database))
        if row["kind"] == "Display file":
            keys = [{"command": key + number, "indicator": body.split()[0] if body.split() else None, "line": line}
                    for line, text in enumerate(lines, 1) if text[6:7] != "*"
                    for key, number, body in SCREEN_KEY.findall(text)]
            for layout in layouts[path]:
                screens.append({"path": path, "line": layout["line"], "format": layout["name"], "layout": layout["id"],
                                "keys": keys, "subfile": any(re.search(r"\bSFL(?:CTL)?\(", text) for text in lines)})
        if row["kind"] not in {"RPGLE", "SQLRPGLE", "RPG"}:
            continue
        declared = {item[1].upper() for text in lines if (item := FILE_USE.match(text))}
        candidates = [item for item in paths.values() if item["member"].upper() in declared
                      and item["kind"] in DATABASE_KINDS | {"Display file"}]
        by_token = defaultdict(set)
        for candidate in candidates:
            by_token[candidate["member"].upper()].add(candidate["path"])
            for layout in layouts[candidate["path"]]:
                by_token[layout["name"].upper()].add(candidate["path"])
        for line, text in enumerate(lines, 1):
            if match := RPG_ACCESS.match(text):
                op = match[1].upper()
                target = re.split(r"\s+", match[2].strip())[0 if op in {"WRITE", "UPDATE", "DELETE", "READ", "READP", "EXFMT"} else -1]
                target = target.upper()
                found = by_token[target]
                access.append({"program": path, "target": target, "target_path": next(iter(found)) if len(found) == 1 else None,
                               "operation": CRUD[op], "statement": op, "line": line, "certainty": "declared syntax"})
            # Qualified field references avoid conflating unrelated unqualified names.
            statement = re.sub(r"'(?:[^']|'')*'|//.*", " ", text)
            for parent, field in re.findall(r"\b([A-Z_][\w]*)\.([A-Z_][\w]*)\b", statement, re.I):
                definitions = [(layout, column) for target in by_token[parent.upper()] for layout in layouts[target]
                               for column in layout["fields"] if column["name"].upper() == field.upper()]
                if len(definitions) == 1:
                    layout, column = definitions[0]
                    fields.append({"program": path, "line": line, "field": field.upper(), "layout": layout["id"],
                                   "origin": layout["path"], "declaration_line": column["line"],
                                   "flow": "qualified reference", "destination": None})
    for edge in doc["edges"]:
        if edge["category"].startswith("SQL") and edge["category"] in CRUD:
            access.append({"program": edge["path"], "target": edge["target"], "target_path": edge["resolved"] or None,
                           "operation": CRUD[edge["category"]], "statement": edge["category"], "line": edge["start"],
                           "certainty": edge.get("certainty", "source candidate")})
    return access, fields, screens


def inventory_status(files, eligible, analyzed, documented, edges, original):
    incoming, outgoing = Counter(), Counter()
    for edge in edges:
        outgoing[edge["path"]] += 1
        if edge["resolved"]:
            incoming[edge["resolved"]] += 1
    for path, row in files.items():
        status = ("documented" if path in documented else "analyzed" if path in analyzed else
                  "eligible without retained analysis" if path in eligible else
                  "unsupported or undecodable" if original and path in original.paths else "excluded from semantic scope")
        metadata = original.metadata.get(path.casefold(), {}) if original else {}
        row.update(analysis_status=status, canonical_member_id=stable_id("member", path),
                   incoming_dependencies=incoming[path], outgoing_dependencies=outgoing[path],
                   object_name=metadata.get("object_name") or None, object_type=metadata.get("object_type") or None,
                   business_owner=metadata.get("business_owner") or None)


def risk_register(doc, rejected, provenance):
    entries = {}
    revision = provenance.get("revision")

    def add(category, severity, component, reason, impact, action, owner, evidence=None):
        key = stable_id("risk", category, component, reason)
        entry = entries.setdefault(key, {"id": key, "category": category, "severity": severity, "component": component,
                        "reason": reason, "impact": impact, "action": action, "owner_role": owner, "status": "open",
                        "revision": revision, "evidence": [], "occurrences": 0})
        entry["occurrences"] += 1
        for ref in evidence or []:
            if ref not in entry["evidence"]:
                entry["evidence"].append(ref)

    for edge in doc["edges"]:
        if edge["resolution"] != "export candidate":
            add("dependency", "high", edge["path"], f'{edge["category"]}: {edge["target"]} ({edge["resolution"]})',
                "Call chain or impact may be incomplete.", "Obtain the target member or binding evidence.",
                "IBM i application owner", [{"path": edge["path"], "line": edge["start"]}])
    for item in rejected:
        add("validation", "high" if item["reason"] != "missing explicit review verdict" else "medium",
            item["claim_id"], item["reason"], "The finding is excluded from the maintenance manual.",
            "Review the cited implementation and regenerate the affected section.", "Technical reviewer", item["evidence"])
    for text in doc["gaps"]:
        add("source or review gap", "medium", None, text, "Documentation scope is incomplete.",
            "Identify the missing member, runtime evidence, or SME decision.", "Documentation SME")
    for category, component, reason, action in [
        ("scheduling", "batch", "Production scheduling, restart and reprocessing safety require operational evidence.",
         "Obtain the scheduler definition, job logs and approved recovery runbook."),
        ("runtime configuration", "security", "Effective authorities and configuration cannot be established from an export.",
         "Confirm with object authority, job descriptions and environment configuration records."),
    ]:
        add(category, "medium", component, reason, "Production behavior remains unverified.", action, "IBM i operations")
    return list(entries.values())


def quality_gates(candidate_count, retained, verified, inventory, eligible, analyzed, grading):
    def gate(num, den, target, method):
        return {"status": ("PASS" if num / den >= target else "FAIL") if den else "NOT APPLICABLE",
                "numerator": num, "denominator": den, "target": target, "method": method}

    results = {
        "inventory_reconciliation": gate(len(inventory), grading.get("snapshot_files") or len(inventory), 1,
                                          "Unique export paths compared with the recorded snapshot manifest."),
        "eligible_source_analysis": gate(len(analyzed & eligible), len(eligible), .95,
                                         "Eligible members cited by an A1 or A2 finding, or present as an analyzed dependency origin."),
        "citation_coverage": gate(verified, retained, 1, "Retained claims with a verified snapshot path, hash and source range."),
        "candidate_retention": {"status": "NOT APPLICABLE", "numerator": retained, "denominator": candidate_count,
                                "method": "Informational retention ratio. It has no accuracy threshold."},
    }
    for name, target, reference in (
        ("rule_semantic_accuracy", .95, "SME-reviewed rule sample"),
        ("program_semantic_accuracy", .95, "SME-reviewed program sample"),
        ("dependency_precision", .95, "Curated dependency reference"),
        ("dependency_recall", .90, "Curated dependency reference"),
        ("field_declaration_accuracy", .99, "Independent field declaration reference"),
        ("critical_rule_omissions", 0, "Agreed critical business scenarios"),
        ("critical_sme_findings_resolved", 1, "Revision-specific SME findings"),
        ("maintenance_scenarios", 1, "Independent maintenance walkthrough"),
    ):
        results[name] = {"status": "NOT VALIDATED", "numerator": None, "denominator": None, "target": target,
                         "method": "Requires an independent reference set.", "reference_set": reference}
    return results
