"""Build an IBM i maintenance reference from verified export lines and relationships."""
import re
from collections import defaultdict, deque

from .discovery import NAME
from .store import digest

RPG = {"RPG", "RPGLE", "SQLRPGLE", "Copybook"}
OPERATIONS = {
    "Build and deployment": r"^\s*(?:CRT(?:BNDRPG|RPGMOD|PGM|SRVPGM|BNDCBL|CBLMOD|BNDCL|CLMOD|CLPGM|PF|LF|DSPF)|RUNSQLSTM)\b",
    "Library lists and overrides": r"^\s*(?:CHGCURLIB|ADDLIBLE|RMVLIBLE|CHGLIBL|OVRDBF|DLTOVR)\b",
    "Configuration and authorities": r"^\s*(?:CTL-OPT|CHGOBJAUT|GRTOBJAUT|RVKOBJAUT|CRTDTAARA|CHGDTAARA|ADDENVVAR|CHGENVVAR|CRTMSGF|CRTJOBD)\b",
    "Job submission and scheduling": r"^\s*(?:SBMJOB|ADDJOBSCDE|CHGJOBSCDE|CHGJOB)\b",
    "Messages and error handling": r"^\s*(?:MONMSG|SNDPGMMSG|RCVMSG|SNDMSG|DSPJOBLOG|ON-ERROR|ON-EXCP)\b",
    "Commit and recovery": r"^\s*(?:(?:EXEC\s+SQL\s+)?(?:COMMIT|ROLLBACK)|STRCMTCTL|ENDCMTCTL)\b",
}
OPERATIONS = {name: re.compile(pattern, re.I) for name, pattern in OPERATIONS.items()}
RPG_DECL = re.compile(rf"^\s*DCL-(PROC|PR|PI|DS|F|S|C)\s+(\*N|{NAME})(.*)$", re.I)
RPG_PARAMETER = re.compile(rf"^\s*({NAME})\s+(\w+(?:\([^;]*?\))?)(.*)$", re.I)
RPG_RETURN = re.compile(r"^\s*((?:CHAR|VARCHAR|UCS2|PACKED|ZONED|INT|UNS|FLOAT|IND|DATE|TIME|TIMESTAMP|POINTER|LIKE|LIKEDS)(?:\([^)]*\))?)(?:\s|;|$)", re.I)
CL_PARAMETER = re.compile(r"\bVAR\(\s*(&[\w@$#]+)\s*\)", re.I)
COBOL_FIELD = re.compile(rf"^\s*(?:0[1-9]|[1-4]\d|66|77|88)\s+({NAME})\b", re.I)
COBOL_ENTRY = re.compile(rf"^\s*PROGRAM-ID\.\s*({NAME})\b", re.I)
COBOL_SECTION = re.compile(rf"^\s*({NAME})\s+SECTION\.", re.I)
MESSAGE = re.compile(r"\b(?:MSGID|MSGID\()\s*\(?\s*((?:CPF|MCH|RNX|SQL|CEE)[0-9A-Z]{4})\b", re.I)


def object_id(path):
    return digest(path.encode())[:24]


def symbol(name, kind, line):
    return {"id": "symbol-" + digest(f"{line}/{kind}/{name}".encode())[:24],
            "name": name.upper(), "kind": kind, "line": line}


def code_lines(lines, kind):
    """Yield declaration text with original line coordinates."""
    for number, original in enumerate(lines, 1):
        text = original.strip()
        if not text or text.startswith(("//", "--", "/*", "*/", "*>")):
            continue
        if kind in RPG and len(original) > 6 and original[5:7].upper() in {"C*", "D*", "P*", "F*", "H*"}:
            continue
        if kind == "COBOL" and len(original) > 6 and original[:6].strip().isdigit():
            if original[6] in "*/":
                continue
            text = original[7:].strip()
        elif kind == "COBOL" and original[:6] == "      " and len(original) > 6 and original[6] in "*/":
            continue
        yield number, re.split(r"\s+//", text, maxsplit=1)[0]


def member_declarations(member, lines, layouts):
    symbols, contracts, operations = [], [], []
    active = None
    cl_parameters = {}
    procedure = member["member"]
    kind = member["kind"]
    for number, text in code_lines(lines, kind):
        if kind in RPG:
            if match := RPG_DECL.match(text):
                declaration, name, details = match.groups()
                declaration = declaration.upper()
                kinds = {"PROC": "Procedure", "PR": "Prototype", "PI": "Procedure interface",
                         "DS": "Data structure", "F": "File declaration", "S": "Variable", "C": "Constant"}
                if declaration == "PROC":
                    procedure = name.upper()
                display = procedure if name.upper() == "*N" else name
                symbols.append(symbol(display, kinds[declaration], number))
                active = None
                if declaration in {"PI", "PR"}:
                    returned = RPG_RETURN.match(details)
                    active = {"symbol": symbols[-1]["id"], "name": display.upper(), "kind": kinds[declaration],
                              "line": number, "returns": returned[1] if returned else None,
                              "attributes": details.strip().rstrip(";") or None, "parameters": []}
                    contracts.append(active)
                    if re.search(r"\bEND-(?:PR|PI)\b", details, re.I):
                        active = None
            elif re.match(r"^END-(?:PR|PI)\b", text, re.I):
                active = None
            elif active and (param := RPG_PARAMETER.match(text)):
                name, datatype, modifiers = param.groups()
                active["parameters"].append({"name": name.upper(), "type": datatype.upper(), "line": number,
                                             "passing": "Read-only reference" if re.search(r"\bCONST\b", modifiers, re.I)
                                             else "By value" if re.search(r"\bVALUE\b", modifiers, re.I) else "By reference",
                                             "direction": "Input" if re.search(r"\b(?:CONST|VALUE)\b", modifiers, re.I) else None})
            elif match := re.match(r"^P\s+([\w@$#]+)\s+B\b", text, re.I):
                symbols.append(symbol(match[1], "Procedure", number))
        if kind == "CL":
            if re.match(r"^PGM\b", text, re.I):
                symbols.append(symbol(member["member"], "Program entry", number))
                if params := re.search(r"\bPARM\(([^)]*)\)", text, re.I):
                    cl_parameters = {name.upper(): {"name": name.upper(), "line": number, "type": None,
                                                    "passing": "By reference", "direction": None}
                                     for name in re.findall(r"&[\w@$#]+", params[1])}
                    contracts.append({"symbol": symbols[-1]["id"], "name": member["member"], "kind": "CL program entry",
                                      "line": number, "returns": None, "parameters": list(cl_parameters.values())})
            if re.match(r"^DCL\b", text, re.I) and (var := CL_PARAMETER.search(text)):
                name = var[1].upper()
                symbols.append(symbol(name, "Variable", number))
                if name in cl_parameters:
                    attributes = re.findall(r"\b(?:TYPE|LEN)\([^)]*\)", text, re.I)
                    cl_parameters[name].update(line=number, type=" ".join(attributes) or None)
        if kind in {"COBOL", "Copybook"}:
            for pattern, label in ((COBOL_ENTRY, "Program entry"), (COBOL_SECTION, "Section"), (COBOL_FIELD, "Data item")):
                if match := pattern.match(text):
                    symbols.append(symbol(match[1], label, number))
            if kind == "COBOL" and (using := re.match(r"^PROCEDURE\s+DIVISION\s+USING\s+([^.]*)", text, re.I)):
                entry = symbol(member["member"], "Procedure division", number)
                symbols.append(entry)
                declaration = re.split(r"\b(?:RETURNING|GIVING)\b", using[1], maxsplit=1, flags=re.I)
                parameters = [{"name": name.upper(), "line": number, "type": None, "passing": None, "direction": None}
                              for name in re.findall(NAME, declaration[0], re.I)
                              if name.upper() not in {"BY", "REFERENCE", "CONTENT", "VALUE", "OPTIONAL"}]
                contracts.append({"symbol": entry["id"], "name": member["member"], "kind": "COBOL program entry",
                                  "line": number, "returns": declaration[1].strip() if len(declaration) > 1 else None,
                                  "parameters": parameters})
        if kind in RPG | {"CL", "COBOL", "Db2 SQL", "Operational script"}:
            for area, pattern in OPERATIONS.items():
                if pattern.search(text):
                    operations.append({"area": area, "line": number, "operation": text.split()[0].upper(),
                                       "messages": sorted({m.upper() for m in MESSAGE.findall(text)})})
    for layout in layouts:
        record = symbol(layout["name"], "SQL table" if kind == "Db2 SQL" else "Record format", layout["line"])
        symbols.append(record)
        symbols.extend(symbol(field["name"], f'Field in {layout["name"]}', field["line"]) for field in layout["fields"])
    return sorted(symbols, key=lambda row: (row["line"], row["name"], row["kind"])), contracts, operations


def reachable(seen_from, links):
    seen = {seen_from}
    pending = deque((seen_from,))
    while pending:
        for neighbor in links.get(pending.popleft(), ()):
            if neighbor not in seen:
                seen.add(neighbor)
                pending.append(neighbor)
    return sorted(seen - {seen_from})


def build_reference(doc, snapshot):
    layouts = defaultdict(list)
    for item in doc["record_layouts"]:
        layouts[item["path"]].append(item)
    by_path = defaultdict(list)
    for trace in doc["traceability"]:
        for path in {ref["path"] for ref in trace["evidence"]}:
            by_path[path].append({"id": trace["claim_id"], "section": trace["section"]})
    features = {claim: row for row in doc["features"] for claim in [*row["units"], *row["rules"]]}
    members = {}
    anchors = defaultdict(set)
    runbook = []
    for row in doc["inventory"]:
        path = row["path"]
        obj = {key: row[key] for key in ("path", "member", "kind", "library", "source_file", "sha256")}
        obj["line_count"] = row["line_count"]
        obj.update(id=object_id(path), symbols=[], contracts=[], incoming=[], outgoing=[], claims=by_path[path],
                   layouts=[layout["id"] for layout in layouts[path]])
        members[path] = obj
        if snapshot and path in snapshot.paths:
            obj["symbols"], obj["contracts"], operations = member_declarations(row, snapshot.lines(path), layouts[path])
            runbook.extend({**operation, "path": path} for operation in operations)
            anchors[path].update(item["line"] for item in [*obj["symbols"], *operations])
            for contract in obj["contracts"]:
                anchors[path].update(param["line"] for param in contract["parameters"])
    upstream = defaultdict(set)
    for edge in doc["edges"]:
        path = edge["path"]
        if path not in members:
            continue
        target = edge["resolved"]
        label = edge["category"]
        relationship = {"from": path, "to": target, "target": edge["target"], "type": label,
                        "line": edge["start"], "resolution": edge["resolution"], "claim": edge.get("claim_id")}
        if snapshot and path in snapshot.paths and 1 <= edge["start"] <= members[path]["line_count"]:
            anchors[path].add(edge["start"])
        members[path]["outgoing"].append(relationship)
        if target in members:
            members[target]["incoming"].append(relationship)
            upstream[target].add(path)
    for path, member in members.items():
        member["impact"] = reachable(path, upstream)
        claims = [claim for affected in [path, *member["impact"]] for claim in by_path[affected]]
        linked_features = {features[claim["id"]]["id"]: features[claim["id"]]
                           for claim in claims if claim["id"] in features}
        member["features"] = [{"id": key, "name": feature["name"], "section": "programs" if feature["units"] else "rules"}
                              for key, feature in sorted(linked_features.items())]
        member["jobs"] = sorted({affected for affected in member["impact"]
                                 if any(claim["section"] == "batch" for claim in by_path[affected])})
    return members, runbook, anchors


CL_CALL = re.compile(r"^\s*CALL\s+PGM\(\s*[\w@$#/.]+\s*\)(?:\s+PARM\((.*)\))?\s*$", re.I)
CL_ARGUMENT = re.compile(r"'(?:[^']|'')*'|&[\w@$#]+|[-+]?\d+(?:\.\d+)?")


def compare_signatures(members, snapshot):
    """Compare only simple CL calls with one fully extracted entry contract."""
    findings = []
    if not snapshot:
        return findings
    for path, member in members.items():
        if member["kind"] != "CL" or path not in snapshot.paths:
            continue
        lines = snapshot.lines(path)
        for edge in member["outgoing"]:
            target = members.get(edge["to"])
            if not target or edge["type"] not in {"program call", "program invocation"}:
                continue
            contracts = [contract for contract in target["contracts"] if contract["kind"] in {
                "CL program entry", "Procedure interface", "COBOL program entry"}]
            if len(contracts) != 1:
                continue
            number = edge["line"]
            if not 1 <= number <= len(lines) or not (call := CL_CALL.fullmatch(lines[number - 1])):
                continue
            params = call[1] or ""
            if CL_ARGUMENT.sub("", params).strip():
                continue
            expected = len(contracts[0]["parameters"])
            supplied = len(CL_ARGUMENT.findall(params))
            if expected != supplied:
                findings.append({"caller": path, "line": number, "callee": edge["to"],
                                 "declaration_line": contracts[0]["line"], "supplied": supplied,
                                 "declared": expected, "status": "review required"})
    return findings
