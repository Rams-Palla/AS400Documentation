"""Source-backed indexes for IBM i maintenance tasks."""

import re
from collections import Counter, defaultdict

from .catalog import blank_sql_literals, declared_build_targets, mask_sql_comments
from .discovery import PROGRAMS, decode
from .maintenance import code_lines
from .manual import normalized_target, redact_lines, stable_id

STATUS_ASSIGNMENT = r"\b([\w-]+)\s*=\s*'([A-Z][A-Z0-9_-]{1,31})'\s*;"
RESULT = re.compile(STATUS_ASSIGNMENT + r"\s*(?:exec\s+sql\s+rollback\s*;\s*)?return\b", re.I)
STATUS_UPDATE = re.compile(STATUS_ASSIGNMENT, re.I)
COBOL_RESULT = re.compile(r"\bWHEN\s+(.+?)\s+MOVE\s+'([A-Z][A-Z0-9_-]{1,31})'\s+TO\s+([\w-]+)", re.I)
CALL = re.compile(r"^CALL\s+PGM\(", re.I)
SUBMIT = re.compile(r"^(?:SBMJOB|ADDJOBSCDE|CHGJOBSCDE)\b", re.I)
JOIN_ON = re.compile(r"\b([\w@$#]+)\.([\w@$#]+)\s*=\s*([\w@$#]+)\.([\w@$#]+)\b", re.I)
SQL_ALIAS = re.compile(r"\b(?:FROM|JOIN)\s+([\w@$#]+(?:[./][\w@$#]+)?)"
                       r"(?:\s+(?:AS\s+)?(?!ON\b|WHERE\b|JOIN\b|LEFT\b|RIGHT\b|INNER\b|"
                       r"OUTER\b|CROSS\b|FULL\b|GROUP\b|ORDER\b|FETCH\b)([\w@$#]+))?", re.I)
LIMIT = re.compile(r"^\s*(?:if|elseif)\s+((?:[\w-]+\s*\+\s*)+[\w-]+)\s*(>=|>)\s*([\w-]+)\s*;", re.I)
INCREMENT = re.compile(r"\b([\w-]+)\s*\+=\s*(\d+)\s*;", re.I)


def result_sites(path, lines, kind):
    """Index literal results only when the condition and result are adjacent in source."""
    statements = list(code_lines(lines, kind))
    terminal_variables = {match[1].upper() for index in range(len(statements))
                          for match in RESULT.finditer(" ".join(text for _, text in statements[index:index + 3]))}
    for index, (line, code) in enumerate(statements):
        nearby = statements[index:index+3]
        statement = " ".join(text for _, text in nearby)
        match = STATUS_UPDATE.search(statement)
        terminal = RESULT.match(statement, match.start()) if match else None
        if kind in {"RPG", "RPGLE", "SQLRPGLE"} and match and match[1].upper() in terminal_variables:
            prefix = statement[:match.start()].strip()
            condition = re.match(r"^(?:IF|ELSEIF|WHEN)\s+(.+?)\s*;\s*$", prefix, re.I)
            if not condition or ";" in condition[1]:
                continue
            check = LIMIT.match(prefix)
            end = next((number for number, text in nearby if match[2] in text), line)
            yield {"path": path, "line": line, "result_line": end, "code": match[2], "parameter": match[1],
                   "condition": condition[1], "disposition": "returns" if terminal else "branch assignment",
                   "calculator": (
                       {"inputs": [name.strip() for name in check[1].split("+")],
                        "operator": check[2], "limit": check[3]} if check else None)}
        elif kind == "COBOL" and code.upper().startswith("WHEN ") and (match := COBOL_RESULT.match(statement)):
            end = next((number for number, text in nearby if match[2] in text), line)
            yield {"path": path, "line": line, "result_line": end, "code": match[2], "parameter": match[3],
                   "condition": match[1], "disposition": "branch assignment", "calculator": None}


def database_model(doc, snapshot):
    layouts = [row for row in doc["record_layouts"] if row["kind"] in {"Physical file", "Db2 SQL"}
               and row.get("object_kind", "SQL table") == "SQL table"]
    members = {row["path"]: row for row in doc["inventory"]}
    aliases = defaultdict(list)
    entities = []
    for layout in layouts:
        member = members[layout["path"]]
        name = layout["name"] if layout["kind"] == "Db2 SQL" else member["member"]
        row = {"id": layout["id"], "label": name, "format": layout["name"], "path": layout["path"],
               "line": layout["line"], "fields": [field["name"] for field in layout["fields"]],
               "keys": layout["keys"], "unique_access_path_line": layout.get("unique_access_path_line")}
        entities.append(row)
        token = normalized_target(name)
        possibilities = {token, token.split(".")[-1]}
        if member["library"] and "." not in token:
            possibilities.add(normalized_target(member["library"]) + "." + token)
        for key in possibilities:
            aliases[key].append(row)

    connections, predicates = {}, []

    def add(left, right, left_fields, right_fields, kind, path, line):
        key = (left["id"], right["id"], left_fields, right_fields, kind)
        row = connections.setdefault(key, {"source": left["id"], "target": right["id"], "type": kind,
                                           "fields": left_fields, "target_fields": right_fields,
                                           "cardinality": "Runtime not verified", "evidence": []})
        ref = {"path": path, "line": line}
        if ref not in row["evidence"]:
            row["evidence"].append(ref)

    for layout, entity in zip(layouts, entities, strict=True):
        for ref in layout.get("foreign_keys", []):
            targets = aliases[normalized_target(ref["target"])]
            if len(targets) == 1:
                add(entity, targets[0], ref["fields"], ref["target_fields"], "declared SQL foreign key",
                    layout["path"], ref["line"])
    for path, member in members.items():
        if path not in snapshot.paths or member["kind"] not in {"Db2 SQL", "SQLRPGLE", "COBOL", "RPGLE"}:
            continue
        clean = blank_sql_literals(mask_sql_comments("\n".join(snapshot.lines(path))))
        line = 1
        for statement in clean.split(";"):
            scope = {}
            for alias in SQL_ALIAS.finditer(statement):
                candidates = aliases[normalized_target(alias[1])]
                if len(candidates) == 1:
                    key = (alias[2] or normalized_target(alias[1]).split(".")[-1]).upper()
                    if key not in scope:
                        scope[key] = candidates[0]
                    else:
                        scope[key] = None
            comparisons = []
            for match in JOIN_ON.finditer(statement):
                left, field, right, target = (value.upper() for value in match.groups())
                a, b = scope.get(left), scope.get(right)
                if a and b and a != b and field in {name.upper() for name in a["fields"]} and target in {
                        name.upper() for name in b["fields"]}:
                    comparisons.append((a, field, b, target, line + statement.count("\n", 0, match.start())))
                    add(a, b, field, target, "observed SQL comparison", path, comparisons[-1][-1])
            if len(comparisons) > 1 and not re.search(r"\bOR\b|\bUNION\b", statement, re.I):
                participants = {entity["id"] for left, _, right, _, _ in comparisons for entity in (left, right)}
                predicates.append({"id": stable_id("predicate", path, *[(a["id"], f, b["id"], t, n)
                                                                       for a, f, b, t, n in comparisons]),
                                   "entities": sorted(participants), "basis": "observed conjunction, runtime unverified",
                                   "comparisons": [{"source": a["id"], "field": field, "target": b["id"],
                                                    "target_field": target, "path": path, "line": evidence}
                                                   for a, field, b, target, evidence in comparisons]})
                by_origin = defaultdict(list)
                for a, field, b, target, evidence in comparisons:
                    by_origin[a["id"]].append((a, field, b, target, evidence))
                for comparison in by_origin.values():
                    if len(comparison) < 2:
                        continue
                    description = ", ".join(f'{b["label"]}.{target}' for _, _, b, target, _ in comparison)
                    fields = ", ".join(field for _, field, _, _, _ in comparison)
                    for a, _, b, _, evidence in comparison:
                        add(a, b, fields, description, "conjunctive SQL predicate", path, evidence)
            line += statement.count("\n")
    unique = {row["id"]: row for row in predicates}
    return {"entities": entities, "relationships": list(connections.values()), "composite_predicates": list(unique.values())}


def developer_index(doc, snapshot):
    model = {"programs": {}, "capabilities": [], "troubleshooting": [], "batch_flows": [], "operations_notes": [],
             "reconciliation_queries": [],
             "runtime_settings": [], "interface_samples": [], "database": {"entities": [], "relationships": []},
             "interactive_flows": [], "lifecycle_views": [], "maintenance_priority": []}
    if snapshot is None:
        return model
    model["runtime_settings"] = list(declared_build_targets(snapshot))
    claims = {row["id"]: row for section in doc["sections"] for row in section["claims"]}
    features_by_claim = {ident: feature["name"] for feature in doc["features"] for ident in feature["rules"] + feature["units"]}
    associations_by_rule = defaultdict(list)
    for association in doc.get("feature_associations", []):
        associations_by_rule[association["rule"]].append(association["program"])
    traced = defaultdict(list)
    for trace in doc["traceability"]:
        if trace["section"] in {"programs", "rules", "interfaces", "security", "batch", "screens"}:
            for ref in trace["evidence"]:
                traced[ref["path"]].append((trace, ref))
    calls = defaultdict(list)
    inbound = defaultdict(list)
    for edge in doc["edges"]:
        if edge["category"] in {"program call", "program invocation"} and edge["resolved"]:
            calls[edge["path"]].append(edge)
            inbound[edge["resolved"]].append(edge)
    access = defaultdict(list)
    for row in doc["data_access"]:
        access[row["program"]].append(row)
    coverage = {row["path"]: row for row in doc.get("source_coverage_ledger", [])}
    for member in doc["inventory"]:
        path, kind = member["path"], member["kind"]
        if kind == "Interface sample" and path in snapshot.files:
            body, _, _ = decode(path, snapshot.files[path], snapshot.metadata.get(path.casefold(), {}))
            lengths = sorted({len(record) for record in body.splitlines()})
            model["interface_samples"].append({"path": path, "encoding": member["encoding"],
                                               "ccsid": member["ccsid"], "record_count": member["line_count"],
                                               "decoded_lengths": lengths})
        if path not in snapshot.paths:
            continue
        lines = tuple(redact_lines(snapshot.lines(path)))
        if kind == "Operational notes":
            for line, item in enumerate(lines, 1):
                if re.search(r"initializ|build|deploy|rollback|commit|restart|recover|reconcil|retry|resubmit|spool|failure|batch|job\s+log",
                             item, re.I) and len(item.strip()) > 12:
                    model["operations_notes"].append({"path": path, "line": line, "instruction": item.strip()[:600]})
        if kind not in PROGRAMS:
            continue
        ordered = {}
        for trace, ref in sorted(traced[path], key=lambda row: row[1]["start"]):
            direct_lines = [loc["start"] for loc in ref.get("locations", []) if loc["role"] == "direct"]
            if ref.get("locations") and not direct_lines:
                continue
            ordered.setdefault(trace["claim_id"], {"id": trace["claim_id"], "section": trace["section"],
                                                   "line": min(direct_lines, default=ref["start"])})
        routes = []
        for edge in sorted(calls[path], key=lambda row: row["start"]):
            code = lines[edge["start"] - 1] if 1 <= edge["start"] <= len(lines) else ""
            condition = re.match(r"\s*(?:WHEN|IF|ELSEIF)\s+([^;]+);", code, re.I)
            routes.append({**edge, "condition": condition[1] if condition else None})
        program = model["programs"][path] = {"entries": sorted(ordered.values(), key=lambda row: row["line"]), "callers": inbound[path],
                                           "calls": routes,
                                           "data": access[path], "outcomes": [], "transaction_sites": [],
                                           "counter_sites": [], "coverage": coverage.get(path)}
        for line, code in code_lines(lines, kind):
            if command := re.match(r"^(?:EXEC\s+SQL\s+)?(COMMIT|ROLLBACK|STRCMTCTL|ENDCMTCTL)\b", code, re.I):
                program["transaction_sites"].append({"line": line, "operation": command[1].upper()})
            if kind in {"RPG", "RPGLE", "SQLRPGLE"} and (counter := INCREMENT.search(code)):
                prefix = code[:counter.start()].strip()
                condition = re.search(r"\b(?:IF|ELSEIF)\s+([^;]+);\s*$", prefix, re.I)
                program["counter_sites"].append({"line": line, "name": counter[1], "amount": int(counter[2]),
                                                 "condition": condition[1] if condition else None})
        for site in result_sites(path, lines, kind):
            direct = {trace["claim_id"] for trace, ref in traced[path]
                      if ref["start"] <= site["result_line"] <= ref["end"] and
                      (claims[trace["claim_id"]]["semantic_review"] == "supported" and any(
                          loc["role"] == "direct" and loc["start"] <= site["result_line"] <= loc["end"]
                          and (loc["end"] - loc["start"] <= 3 or re.search(
                              r"(?<![\w-])" + re.escape(site["code"]) + r"(?![\w-])", claims[trace["claim_id"]]["text"], re.I))
                          for loc in ref.get("locations", [])) or
                       not doc.get("source_coverage_ledger") and re.search(
                           r"(?<![\w-])" + re.escape(site["code"]) + r"(?![\w-])", claims[trace["claim_id"]]["text"], re.I))}
            site["id"] = stable_id("symptom", path, site["line"], site["code"])
            site["rules"] = sorted(ident for ident in direct if claims[ident]["section"] == "rules")
            site["programs"] = sorted({ident for ident in direct if claims[ident]["section"] == "programs"} |
                                      {unit for rule in site["rules"] for unit in associations_by_rule[rule]})
            site["features"] = sorted({features_by_claim[ident] for ident in direct if ident in features_by_claim})
            details = [claims[ident].get("detail") or {} for ident in sorted(direct)]
            site["guidance"] = {key: list(dict.fromkeys(value for detail in details for value in detail.get(key, [])))
                                for key in ("diagnostics", "recovery", "maintenance_impact")}
            program["outcomes"].append(site["id"])
            model["troubleshooting"].append(site)
        if kind == "CL":
            steps = [{"line": line, "command": "Submit" if SUBMIT.match(code) else "Call",
                      "target": next((row["resolved"] for row in calls[path] if row["start"] == line), None),
                      "source": code[:240], "scope": "submitted job" if SUBMIT.match(code) else "driver call"}
                     for line, code in code_lines(lines, kind)
                     if SUBMIT.match(code) or CALL.match(code)]
            if steps:
                model["batch_flows"].append({"path": path, "steps": steps})
    model["database"] = database_model(doc, snapshot)
    for flow in model["batch_flows"]:
        for step in flow["steps"]:
            step["observed_child_calls"] = [
                {"path": row["path"], "resolved": row["resolved"], "line": row["start"],
                 "condition": row.get("condition"), "scope": "inside called member"}
                for row in model["programs"].get(step["target"], {}).get("calls", [])]
    site_counts = Counter(site["code"].upper() for site in model["troubleshooting"])
    trace_by_id = {trace["claim_id"]: trace["evidence"] for trace in doc["traceability"]}
    notes_by_code = defaultdict(list)
    for ident, claim in claims.items():
        refs = trace_by_id[ident]
        if claim["section"] == "rules" and claim["semantic_review"] == "supported" and refs and all(
                snapshot.paths.get(ref["path"], {}).get("kind") == "Operational notes" for ref in refs):
            for code in set(re.findall(r"(?<![\w-])[A-Z][A-Z0-9_-]+(?![\w-])", claim["text"].upper())):
                if site_counts[code] == 1:
                    notes_by_code[code].append(ident)
    for site in model["troubleshooting"]:
        site["related_notes"] = notes_by_code[site["code"].upper()]
    for path, program in model["programs"].items():
        sources = {edge["path"] for edge in program["callers"]}
        writes = {row["target_path"] or row["target"] for row in program["data"]
                  if row["operation"] in {"create", "update", "delete"}}
        transactions = bool(program["transaction_sites"])
        if not (len(sources) >= 2 or writes and transactions or len(writes) >= 2):
            continue
        authored = any(row["section"] == "programs" for row in program["entries"])
        model["maintenance_priority"].append({"path": path, "direct_callers": len(sources),
                                              "written_objects": len(writes), "transaction_sites": transactions,
                                              "authored_walkthrough": authored})
    model["maintenance_priority"].sort(key=lambda row: (
        row["authored_walkthrough"], -row["direct_callers"], -row["written_objects"], row["path"]))
    for access_row in doc["data_access"]:
        if access_row["operation"] != "display":
            continue
        path = access_row["program"]
        model["interactive_flows"].append({
            "program": path, "display": access_row["target_path"], "format": access_row["target"], "line": access_row["line"],
            "behavior": [row["id"] for row in model["programs"].get(path, {}).get("entries", [])
                         if row["section"] in {"screens", "programs"}],
            "rule_ids": [row["id"] for row in model["programs"].get(path, {}).get("entries", []) if row["section"] == "rules"],
            "program_calls": model["programs"].get(path, {}).get("calls", []),
            "runtime_verification": "native 5250 execution unverified",
        })
    note_text = "\n".join(row["instruction"].upper() for row in model["operations_notes"])
    for path, member in snapshot.paths.items():
        if member["kind"] != "Db2 SQL":
            continue
        filename = path.rsplit("/", 1)[-1]
        if filename.upper() not in note_text and not re.search(r"reconcil|recon|verify|diagnos", filename, re.I):
            continue
        clean = mask_sql_comments("\n".join(snapshot.lines(path)))
        for match in re.finditer(r"(?:^|;)\s*(SELECT\b[^;]*)", clean, re.M | re.I):
            line = clean.count("\n", 0, match.start(1)) + 1
            model["reconciliation_queries"].append({"path": path, "line": line})
    effects_by_program = {path: {row["target_path"] for row in rows if row["target_path"]}
                          for path, rows in access.items()}
    for feature in doc["features"]:
        selected = [*feature["rules"], *feature["units"]]
        programs = {ref["path"] for ident in selected for ref in trace_by_id[ident]
                    if ref["path"] in model["programs"]}
        model["capabilities"].append({"id": feature["id"], "name": feature["name"], "rules": feature["rules"],
                                      "units": feature["units"], "programs": sorted(programs),
                                      "kind": feature.get("kind", "business"), "domain": feature.get("domain"),
                                      "data": sorted({target for path in programs for target in effects_by_program.get(path, ())})})
        if feature.get("kind", "business") == "business" and feature["units"]:
            model["lifecycle_views"].append({"feature": feature["id"], "name": feature["name"],
                "subfunctions": feature.get("subfunctions", {}), "blocks": [
                    {"claim_id": ident, "steps": (claims[ident].get("detail") or {}).get("steps", []),
                     "branches": (claims[ident].get("detail") or {}).get("branches", []),
                     "transitions": (claims[ident].get("detail") or {}).get("transitions", [])}
                    for ident in feature["units"]],
                "observed_calls": [edge for path in sorted(programs) for edge in calls[path] if edge["resolved"] in programs]})
    return model
