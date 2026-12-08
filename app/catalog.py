"""Extract exact DDS and SQL declarations and index documented capabilities."""
import re
from collections import defaultdict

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
            keys = []
            for item, start in sql_items(source, match.end()):
                line = source.count("\n", 0, start + len(item) - len(item.lstrip())) + 1
                for reference in SQL_REFERENCE.finditer(blank_sql_literals(item)):
                    references.append({"target": reference[1], "line": source.count("\n", 0, start + reference.start()) + 1})
                column = SQL_TYPE.match(item)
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
                   "fields": fields, "keys": keys, "references": references, "object_kind": "SQL table"}
        for match in SQL_ACCESS_PATH.finditer(blank_sql_literals(source)):
            token = "ON" if match[1].upper() == "INDEX" else "FROM|JOIN"
            dependencies = [{"target": target[1], "line": source.count("\n", 0, match.start(3) + target.start()) + 1}
                            for target in re.finditer(rf'\b(?:{token})\s+({IDENTIFIER}(?:\s*\.\s*{IDENTIFIER})?)',
                                                      match[3], re.I)]
            yield {"name": match[2], "path": path, "kind": kind, "line": source.count("\n", 0, match.start(1)) + 1,
                   "fields": [], "keys": [], "references": dependencies, "object_kind": f"SQL {match[1].lower()}"}
        return
    record = None
    for line_number, line in enumerate(lines, 1):
        if line.lstrip().startswith(("A*", "a*")) or not (match := DDS_DECL.match(line)):
            continue
        role, name, suffix = match.groups()
        name = name.upper()
        if role and role.upper() == "R":
            record = {"name": name, "path": path, "kind": kind, "line": line_number, "fields": [], "keys": [],
                      "references": []}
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
            field = re.match(r"^(\d{2})\s+([\w-]+)\b(.*)", source, re.I)
            if not field or not 1 <= int(field[1]) <= 49:
                continue
            if field[1] == "01" or cobol is None:
                cobol = layout(field[2].upper(), number, field[3].strip() or None)
                yield cobol
            if re.search(r"\b(?:PIC(?:TURE)?|OCCURS|REDEFINES)\b", field[3], re.I):
                pic = re.search(r"\bPIC(?:TURE)?\s+(?:IS\s+)?([^\s.]+)", field[3], re.I)
                cobol["fields"].append({"name": field[2].upper(), "type": pic[1] if pic else None,
                                        "size": None, "scale": None, "line": number, "attributes": field[3].strip()})


def feature_index(claims):
    groups = {}
    for claim in claims:
        if claim["section"] not in {"programs", "rules"}:
            continue
        name = " ".join((claim.get("feature") or "").split())
        key = re.sub(r"[^\w ]+", "", name.casefold()).strip()
        group = groups.setdefault(key, {"id": "feature-" + digest(key.encode())[:24],
                                        "name": name or "Functionality unresolved", "units": [], "rules": []})
        group["units" if claim["section"] == "programs" else "rules"].append(claim["id"])
    return sorted(groups.values(), key=lambda row: (row["name"] == "Functionality unresolved", row["name"].casefold()))


def related_claims(traceability, sections):
    by_path = defaultdict(set)
    for trace in traceability:
        if trace["section"] in sections:
            for ref in trace["evidence"]:
                by_path[ref["path"]].add(trace["claim_id"])
    return by_path
