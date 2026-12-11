"""Extract exact DDS and SQL declarations and index documented capabilities."""
import re
from collections import Counter, defaultdict

from .discovery import PROGRAMS
from .store import digest

DATABASE_KINDS = {"Physical file", "Logical file", "DDS", "Db2 SQL"}
IDENTIFIER = r'"(?:[^"]|"")+"|[A-Z_@$#][\w@$#]*'
TABLE = re.compile(rf'\bCREATE\s+TABLE\s+((?:{IDENTIFIER})(?:\s*\.\s*(?:{IDENTIFIER}))?)\s*\(', re.I)
SQL_ACCESS_PATH = re.compile(rf'(?im)^\s*CREATE\s+(?:OR\s+REPLACE\s+|UNIQUE\s+)?(VIEW|INDEX)\s+({IDENTIFIER}(?:\s*\.\s*{IDENTIFIER})?)\b([^;]*)')
SQL_REFERENCE = re.compile(rf'\bREFERENCES\s+((?:{IDENTIFIER})(?:\s*\.\s*(?:{IDENTIFIER}))?)', re.I)
SQL_TYPE = re.compile(rf'^\s*({IDENTIFIER})\s+((?:DOUBLE\s+PRECISION|CHARACTER\s+VARYING|[A-Z]+))(?:\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\))?', re.I)
DDS_DECL = re.compile(r'^\s*A\s+(?:(R|K)\s+)?([A-Z@$#][\w@$#]*)\b(.*)', re.I)
DDS_FIELD = re.compile(r'^\s+(?:(\d+)\s*([A-Z])?(?:\s+(\d+))?|([A-Z])\b)', re.I)
DDS_TYPES = {"A": "Character", "S": "Zoned decimal", "P": "Packed decimal", "B": "Binary",
             "F": "Floating point", "L": "Date", "T": "Time", "Z": "Timestamp", "H": "Hexadecimal"}


BUILD_TYPES = {
    "CRTBNDRPG": {"RPG", "RPGLE", "SQLRPGLE"}, "CRTRPGMOD": {"RPGLE", "SQLRPGLE"},
    "CRTBNDCBL": {"COBOL"}, "CRTCBLMOD": {"COBOL"}, "CRTBNDCL": {"CL"}, "CRTCLMOD": {"CL"},
    "CRTCLPGM": {"CL"}, "CRTPF": {"Physical file"}, "CRTLF": {"Logical file"}, "CRTDSPF": {"Display file"},
}
BUILD_OBJECT = re.compile(r"\b(?:PGM|MODULE|FILE)\(\s*([\w@$#]+)(?:[/.]([\w@$#]+))?\s*\)", re.I)
BUILD_MEMBER = re.compile(r"\bSRCMBR\(\s*([\w@$#]+)\s*\)", re.I)
BUILD_SOURCE = re.compile(r"\bSRCFILE\(\s*(?:([\w@$#]+)[/.])?([\w@$#]+)\s*\)", re.I)


def declared_build_targets(snapshot):
    """Link literal IBM i compile targets to one compatible exported member."""
    members = defaultdict(list)
    for path, row in snapshot.paths.items():
        members[row["member"].upper()].append((path, row))
    for path, row in snapshot.paths.items():
        if row["kind"] != "CL":
            continue
        for line, text in enumerate(snapshot.lines(path), 1):
            code = text.strip().upper()
            directive = code.split(maxsplit=1)[0] if code else ""
            target = BUILD_OBJECT.search(code)
            if directive not in BUILD_TYPES or not target or "SRCSTMF(" in code:
                continue
            library = target[1] if target[2] else None
            obj = target[2] or target[1]
            member = BUILD_MEMBER.search(code)
            name = member[1] if member else obj
            source_file = BUILD_SOURCE.search(code)
            candidates = [source for source, entry in members[name] if entry["kind"] in BUILD_TYPES[directive]
                          and (not source_file or source_file[2] == entry["source_file"].upper())
                          and (not source_file or not source_file[1] or source_file[1] == entry["library"].upper()
                               or not entry["library"])]
            yield {"path": path, "line": line, "object": obj, "library": library, "member": name,
                   "source_path": candidates[0] if len(candidates) == 1 else None, "directive": directive}


def sql_items(source, start):
    """Yield top-level table items and their original offsets."""
    level = 1
    item = start
    tokens = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*[\s\S]*?\*/|[(),]")
    for match in tokens.finditer(source, start):
        token = match[0]
        if token == "(":
            level += 1
        if token == ")":
            level -= 1
        if (level == 1 and token == ",") or level == 0:
            yield source[item:match.start()], item
            item = match.end()
        if level == 0:
            return


def mask_sql_comments(source):
    pattern = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*[\s\S]*?\*/"
    return re.sub(pattern, lambda m: m[0] if m[0][0] in "\"'" else re.sub(r"[^\n]", " ", m[0]), source)


def blank_sql_literals(source):
    return re.sub(r"'(?:[^']|'')*'", lambda match: re.sub(r"[^\n]", " ", match[0]), source)


def declared_layouts(path, lines, kind, member):
    if kind == "Db2 SQL":
        source = mask_sql_comments("\n".join(lines))
        for match in TABLE.finditer(blank_sql_literals(source)):
            fields = []
            references = []
            foreign_keys = []
            keys = []
            for item, start in sql_items(source, match.end()):
                line = source.count("\n", 0, start + len(item) - len(item.lstrip())) + 1
                column = SQL_TYPE.match(item)
                for reference in SQL_REFERENCE.finditer(blank_sql_literals(item)):
                    fields_match = re.match(r"\s*\(([^)]+)\)", item[reference.end():])
                    source_key = re.search(r"\bFOREIGN\s+KEY\s*\(([^)]+)\)", item[:reference.start()], re.I)
                    base_ref = {"target": reference[1], "line": source.count("\n", 0, start + reference.start()) + 1}
                    references.append(base_ref)
                    field_name = column[1] if column and column[1].upper() not in {"CONSTRAINT", "FOREIGN"} else None
                    foreign_keys.append({**base_ref, "fields": source_key[1].strip() if source_key else field_name,
                                         "target_fields": fields_match[1].strip() if fields_match else None})
                if table_key := re.search(r"^\s*(?:CONSTRAINT\s+[\w]+\s+)?(PRIMARY\s+KEY|UNIQUE)\s*\(([^)]+)\)", item, re.I):
                    keys.append({"name": table_key[2].strip(), "kind": table_key[1].upper(), "line": line})
                if not column or column[1].upper() in {"CONSTRAINT", "PRIMARY", "FOREIGN", "CHECK", "UNIQUE"}:
                    continue
                field = {"name": column[1], "type": column[2].upper(), "size": column[3], "scale": column[4], "line": line}
                suffix = blank_sql_literals(item[column.end():])
                if re.search(r"\bNOT\s+NULL\b", suffix, re.I):
                    field["nullable"] = False
                if re.search(r"\bDEFAULT\b", suffix, re.I):
                    field["default_declared"] = True
                if column_key := re.search(r"\b(PRIMARY\s+KEY|UNIQUE)\b", suffix, re.I):
                    keys.append({"name": column[1], "kind": column_key[1].upper(), "line": line})
                fields.append(field)
            yield {"name": match[1], "path": path, "kind": kind, "line": source.count("\n", 0, match.start()) + 1,
                   "fields": fields, "keys": keys, "references": references, "foreign_keys": foreign_keys,
                   "object_kind": "SQL table"}
        for match in SQL_ACCESS_PATH.finditer(blank_sql_literals(source)):
            token = "ON" if match[1].upper() == "INDEX" else "FROM|JOIN"
            dependencies = [{"target": target[1], "line": source.count("\n", 0, match.start(3) + target.start()) + 1}
                            for target in re.finditer(rf'\b(?:{token})\s+({IDENTIFIER}(?:\s*\.\s*{IDENTIFIER})?)',
                                                      match[3], re.I)]
            yield {"name": match[2], "path": path, "kind": kind, "line": source.count("\n", 0, match.start(1)) + 1,
                   "fields": [], "keys": [], "references": dependencies, "object_kind": f"SQL {match[1].lower()}"}
        return
    record = None
    unique_line = None
    for line_number, line in enumerate(lines, 1):
        if line[6:7] == "*" or line.lstrip().upper().startswith("A*"):
            continue
        if re.fullmatch(r"\s*A\s+UNIQUE\s*", line, re.I):
            unique_line = line_number
            continue
        if not (match := DDS_DECL.match(line)):
            continue
        role, name, suffix = match.groups()
        name = name.upper()
        if role and role.upper() == "R":
            record = {"name": name, "path": path, "kind": kind, "line": line_number, "fields": [], "keys": [],
                      "references": []}
            if unique_line:
                record["unique_access_path_line"] = unique_line
            yield record
        elif record and role and role.upper() == "K":
            record["keys"].append({"name": name, "line": line_number, "kind": "DDS access path"})
        elif record and re.match(r"^\s*A\s{8,}", line, re.I):
            column = DDS_FIELD.match(suffix)
            if not column and not re.match(r"^\s+(?:REFFLD|REF)\(", suffix, re.I):
                continue
            size, code, scale, standalone = column.groups() if column else (None, None, None, None)
            code = (code or standalone or "").upper()
            field = {"name": name, "type": DDS_TYPES.get(code, code or None),
                     "size": size, "scale": scale, "line": line_number}
            if inherited := re.search(r"\b(?:REFFLD|REF)\(([^)]+)\)", suffix, re.I):
                field["inherited_from"] = inherited[1]
            if kind == "Display file":
                tail = suffix[column.end():] if column else suffix
                if usage := re.match(r"^\s*([BIOH])\s*(?:(\d+)\s+(\d+))?", tail, re.I):
                    field["direction"] = {"B": "input/output", "I": "input", "O": "output", "H": "hidden"}[usage[1].upper()]
                    field["position"] = [int(usage[2]), int(usage[3])] if usage[2] else None
            record["fields"].append(field)
        if record:
            for reference in re.finditer(r"\bPFILE\(([^)]+)\)", line, re.I):
                for target in reference[1].upper().split():
                    record["references"].append({"target": target, "line": line_number})


def language_layouts(path, lines, kind, member):
    """Extract explicit layout clauses. Offsets and external types need compiler metadata."""
    def layout(name, line, definition=None):
        return {"name": name, "kind": kind, "path": path, "line": line, "fields": [],
                "keys": [], "references": [], "definition": definition}

    active = []
    cobol = None
    for number, text in enumerate(lines, 1):
        source = text.strip()
        if not source or source.startswith(("//", "/*", "*/", "*>")) or text[6:7] == "*":
            continue
        if kind in {"RPGLE", "SQLRPGLE", "RPG", "Copybook"}:
            ds = re.match(r"^DCL-DS\s+([\w@$#]+)\b(.*)", source, re.I)
            if ds:
                record = layout(ds[1].upper(), number, ds[2].strip().rstrip(";"))
                if active:
                    record["parent"] = active[-1]["name"]
                if not re.search(r"\bEND-DS\b|\b(?:LIKEDS|EXTNAME)\s*\(", ds[2], re.I):
                    active.append(record)
                yield record
                continue
            if re.match(r"^END-DS\b", source, re.I):
                if active:
                    active.pop()
                continue
            array = re.match(r"^DCL-S\s+([\w@$#]+)\s+(.*\bDIM\s*\([^)]*\).*)", source, re.I)
            if array:
                yield layout(array[1].upper(), number, array[2].rstrip(";"))
                continue
            field = re.match(r"^([\w@$#]+)\s+([\w]+)(?:\((\d+)(?::(\d+))?\))?([^;]*);", source, re.I)
            if active and field:
                active[-1]["fields"].append({"name": field[1].upper(), "type": field[2].upper(),
                                             "size": field[3], "scale": field[4], "line": number,
                                             "attributes": field[5].strip() or None})
        if kind in {"COBOL", "Copybook"}:
            source = re.sub(r"^\d{6}\s+", "", source)
            if cobol and re.match(r"^COPY\b", source, re.I):
                cobol["external_layout"] = True
            field = re.match(r"^(\d{2})\s+([\w-]+)\b(.*)", source, re.I)
            if not field or not 1 <= int(field[1]) <= 49:
                continue
            if field[1] == "01" or cobol is None:
                cobol = layout(field[2].upper(), number, field[3].strip() or None)
                yield cobol
            if re.search(r"\b(?:PIC(?:TURE)?|OCCURS|REDEFINES)\b", field[3], re.I):
                pic = re.search(r"\bPIC(?:TURE)?\s+(?:IS\s+)?([^\s.]+)", field[3], re.I)
                cobol["fields"].append({"name": field[2].upper(), "type": pic[1] if pic else None,
                                        "size": None, "scale": None, "line": number, "level": int(field[1]),
                                        "attributes": field[3].strip()})


def add_display_positions(record):
    """Assign positions only for a flat, explicit COBOL DISPLAY record."""
    if (record["kind"] not in {"Copybook", "COBOL"} or not record["fields"] or record.get("external_layout")
            or re.search(r"\b(?:OCCURS|REDEFINES|USAGE)\b", record.get("definition") or "", re.I)):
        return
    fields = record["fields"]
    if any(field.get("level") != 5 for field in fields):
        return
    lengths = []
    for field in fields:
        raw = field.get("attributes", "")
        if re.search(r"\b(?:OCCURS|REDEFINES|RENAMES|COMP(?:-[1-5])?|BINARY|PACKED-DECIMAL|SIGN|SYNCHRONIZED|SYNC)\b",
                     raw, re.I):
            return
        picture = re.fullmatch(r"([X9A])(?:\((\d+)\)|\1*)", field.get("type") or "", re.I)
        if not picture:
            return
        lengths.append(int(picture[2]) if picture[2] else len(picture[0]))
    start = 1
    for field, length in zip(fields, lengths, strict=True):
        field["size"] = str(length)
        field["character_positions"] = [start, start + length - 1]
        start += length
    record["display_length"] = start - 1


def feature_key(name):
    return " ".join(re.findall(r"\w+", (name or "").casefold()))


def feature_index(claims):
    identities = defaultdict(set)
    preferred = Counter()
    for claim in claims:
        if claim["section"] in {"programs", "rules", "overview"} and claim.get("semantic_review") == "supported":
            name = feature_key(claim.get("feature"))
            detail = claim.get("detail") or {}
            kind = detail.get("capability_type") or "unresolved"
            if name:
                if claim["section"] == "overview" and not detail.get("equivalent_feature_labels"):
                    continue
                preferred[kind, name] += len(claims) + 1 if claim["section"] == "overview" else 1
                for synonym in detail.get("equivalent_feature_labels", []):
                    if alias := feature_key(synonym):
                        identities[kind, alias].add(name)
    parents = {}

    def root(key):
        while key in parents:
            key = parents[key]
        return key

    for (kind, alias), choices in sorted(identities.items()):
        if len(choices) != 1:
            continue
        first, second = root((kind, alias)), root((kind, next(iter(choices))))
        if first != second:
            canonical, other = sorted((first, second), key=lambda key: (-preferred[key], key))
            parents[other] = canonical
    groups = {}
    for claim in claims:
        if claim["section"] not in {"programs", "rules"}:
            continue
        name = " ".join((claim.get("feature") or "").split())
        detail = claim.get("detail") or {}
        kind = detail.get("capability_type") or "unresolved"
        key = feature_key(name)
        _, key = root((kind, key))
        group = groups.setdefault((kind, key), {"id": "feature-" + digest(f"{kind}/{key}".encode())[:24],
                                        "name": (name if feature_key(name) == key else key.title()) or "Functionality unresolved", "units": [], "rules": [],
                                        "kind": kind, "domain": detail.get("domain"), "subfunctions": {}})
        if feature_key(name) == key:
            group["name"] = name or "Functionality unresolved"
        group["units" if claim["section"] == "programs" else "rules"].append(claim["id"])
        if subfunction := detail.get("subfunction"):
            group["subfunctions"].setdefault(subfunction, []).append(claim["id"])
    return sorted(groups.values(), key=lambda row: (row["name"] == "Functionality unresolved", row["name"].casefold()))


def feature_associations(features, traces, inventory, claims=(), edges=()):
    """Link independently reviewed semantic associations with precise source support."""
    groups = {ident: feature["id"] for feature in features for ident in feature["units"] + feature["rules"]}
    by_id = {claim["id"]: claim for claim in claims}
    programs = {path for path, entry in inventory.items() if entry["kind"] in PROGRAMS}
    by_member = defaultdict(lambda: defaultdict(list))
    for trace in traces:
        if trace["claim_id"] not in groups:
            continue
        for ref in trace["evidence"]:
            if ref["path"] in programs and ref["verification"] == "verified snapshot":
                by_member[ref["path"]][trace["section"]].append((trace["claim_id"], ref))
    pairs = defaultdict(set)

    def reviewed_branches(claim):
        if claim.get("semantic_review") != "supported":
            return set()
        return {tuple(" ".join((branch.get(key) or "").casefold().split()) for key in ("condition", "action", "outcome"))
                for branch in (claim.get("detail") or {}).get("branches", [])
                if branch.get("condition") and branch.get("action") and branch.get("outcome")}

    fingerprints = {ident: reviewed_branches(row) for ident, row in by_id.items()}
    direct = defaultdict(list)
    for path, sections in by_member.items():
        for entries in sections.values():
            for ident, ref in entries:
                direct[ident].extend((path, loc["start"], loc["end"])
                                     for loc in ref.get("locations", []) if loc["role"] == "direct")
    for path, sections in by_member.items():
        for program, unit_ref in sections["programs"]:
            for rule, rule_ref in sections["rules"]:
                if unit_ref["sha256"] != rule_ref["sha256"] or program not in by_id or rule not in by_id:
                    continue
                unit, decision = by_id[program], by_id[rule]
                explicitly_related = feature_key(unit.get("heading")) in {
                    feature_key(title) for title in (decision.get("detail") or {}).get("related_unit_headings", [])}
                for u in unit_ref.get("locations", []):
                    for r in rule_ref.get("locations", []):
                        if u["role"] != "direct" or r["role"] != "direct":
                            continue
                        start, end = max(u["start"], r["start"]), min(u["end"], r["end"])
                        same_branch = (u["start"], u["end"]) == (r["start"], r["end"]) and end - start <= 3 and bool(
                            fingerprints[program].intersection(fingerprints[rule]))
                        if start <= end and (explicitly_related or groups[program] == groups[rule] or same_branch):
                            pairs[program, rule].add((path, start, end))
    titles = defaultdict(list)
    for ident in groups:
        claim = by_id.get(ident, {})
        if claim.get("heading") and claim.get("semantic_review") == "supported" and claim["section"] == "programs":
            titles[feature_key(claim["heading"])].append(ident)
    connected = {(edge["path"], edge["resolved"]) for edge in edges
                 if edge.get("resolved") and edge["category"] in {"program call", "program invocation"}}
    for rule in groups:
        decision = by_id.get(rule, {})
        if decision.get("section") != "rules" or decision.get("semantic_review") != "supported":
            continue
        for heading in (decision.get("detail") or {}).get("related_unit_headings", []):
            options = [unit for unit in titles[feature_key(heading)] if groups[unit] == groups[rule]]
            if len(options) != 1:
                continue
            unit = options[0]
            for u in direct[unit]:
                for r in direct[rule]:
                    if (u[0], r[0]) in connected or (r[0], u[0]) in connected:
                        pairs[unit, rule].update((u, r))
    return [{"program": program, "rule": rule,
             "source": [{"path": path, "start": start, "end": end} for path, start, end in sorted(refs)]}
            for (program, rule), refs in sorted(pairs.items())]


def related_claims(traceability, sections):
    by_path = defaultdict(set)
    for trace in traceability:
        if trace["section"] in sections:
            for ref in trace["evidence"]:
                by_path[ref["path"]].add(trace["claim_id"])
    return by_path
