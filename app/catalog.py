"""Extract exact DDS and SQL declarations and index documented capabilities."""
import re
from collections import defaultdict

from .store import digest

DATABASE_KINDS = {"Physical file", "Logical file", "DDS", "Db2 SQL"}
IDENTIFIER = r'"(?:[^"]|"")+"|[A-Z_@$#][\w@$#]*'
TABLE = re.compile(rf'\bCREATE\s+TABLE\s+((?:{IDENTIFIER})(?:\s*\.\s*(?:{IDENTIFIER}))?)\s*\(', re.I)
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
            for item, start in sql_items(source, match.end()):
                for reference in SQL_REFERENCE.finditer(blank_sql_literals(item)):
                    references.append({"target": reference[1], "line": source.count("\n", 0, start + reference.start()) + 1})
                column = SQL_TYPE.match(item)
                if not column or column[1].upper() in {"CONSTRAINT", "PRIMARY", "FOREIGN", "CHECK", "UNIQUE"}:
                    continue
                fields.append({"name": column[1], "type": column[2].upper(), "size": column[3],
                               "scale": column[4], "line": source.count("\n", 0, start + len(item) - len(item.lstrip())) + 1})
            yield {"name": match[1], "path": path, "kind": kind, "line": source.count("\n", 0, match.start()) + 1,
                   "fields": fields, "keys": [], "references": references}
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
            record["keys"].append({"name": name, "line": line_number})
        elif record and re.match(r"^\s*A\s{8,}", line, re.I):
            column = DDS_FIELD.match(suffix)
            if not column and not re.match(r"^\s+(?:REFFLD|REF)\(", suffix, re.I):
                continue
            size, code, scale, standalone = column.groups() if column else (None, None, None, None)
            code = (code or standalone or "").upper()
            record["fields"].append({"name": name, "type": DDS_TYPES.get(code, code or None),
                                     "size": size, "scale": scale, "line": line_number})
        if record:
            for reference in re.finditer(r"\bPFILE\(([^)]+)\)", line, re.I):
                for target in reference[1].upper().split():
                    record["references"].append({"target": target, "line": line_number})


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
