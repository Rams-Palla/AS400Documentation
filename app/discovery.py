import csv
import io
import json
import re
import stat
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from .config import MAX_ARCHIVE, MAX_EXPANDED, ROOT
from .store import digest

KINDS = {
    "rpg": "RPG", "rpg400": "RPG", "rpgle": "RPGLE", "sqlrpgle": "SQLRPGLE",
    "cl": "CL", "clle": "CL", "clp": "CL", "cbl": "COBOL", "cblle": "COBOL", "cob": "COBOL",
    "cpy": "Copybook", "rpgleinc": "Copybook", "rpginc": "Copybook",
    "pf": "Physical file", "lf": "Logical file", "dds": "DDS", "dspf": "Display file",
    "prtf": "Printer file", "sql": "Db2 SQL", "bnd": "Binder", "bndsrc": "Binder",
    "csv": "Data fixture", "md": "Operational notes", "sh": "Operational script",
    "txt": "Text", "dat": "Interface sample",
}
PROGRAMS = {"RPG", "RPGLE", "SQLRPGLE", "CL", "COBOL"}
DDS = {"Physical file", "Logical file", "Display file", "Printer file", "DDS"}
NAME = r"[\w@$#-]+"
QUAL = NAME + r"(?:[/.]" + NAME + r")?"
PATTERNS = [
    ("program call", rf"\b(?:CALL(?:P)?\s+(?:PGM\(\s*)?['\"]?|EXTPGM\s*\(\s*['\"]?)({QUAL})"),
    ("logical file base", rf"\b(?:PFILE|JFILE)\(\s*({QUAL})"),
    ("copybook", rf"(?:/\s*(?:COPY|INCLUDE)\s+|\bCOPY\s+)[\"']?({QUAL}(?:,{NAME})?)"),
    ("file declaration", rf"\bDCL-F\s+({NAME})"),
    ("record I/O", rf"\b(?:CHAIN|SETLL|READE|EXFMT|READC)\s+(?:\([^)]+\)\s+)?({NAME})"),
    ("SQL read", rf"\b(?:FROM|JOIN)\s+({QUAL})"),
    ("SQL insert", rf"\bINSERT\s+INTO\s+({QUAL})"),
    ("SQL update", rf"\bUPDATE\s+({QUAL})\s+SET"),
    ("SQL delete", rf"\bDELETE\s+FROM\s+({QUAL})"),
    ("SQL definition", rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW|INDEX)\s+({QUAL})"),
    ("SQL constraint", rf"\bREFERENCES\s+({QUAL})"),
    ("build member", rf"\b(?:SRCMBR|MODULE)\(\s*({QUAL})"),
]
PATTERNS = [(kind, re.compile(regex, re.I)) for kind, regex in PATTERNS]
V21 = json.loads((ROOT / "blueprints/ibmi/patterns.json").read_text(encoding="utf-8"))["patterns"]
SIGNALS = {
    "logic": r"(?:^|;)\s*(?:IF|ELSEIF|WHEN|SELECT\s*;|EVALUATE|ON-ERROR|MONITOR|RETURN|EXEC\s+SQL\s+(?:COMMIT|ROLLBACK))\b",
    "batch": r"\b(?:SBMJOB|ADDJOBSCDE|OVRDBF|DLYJOB|CPYFRMIMPF|CPYTOIMPF|RUNSQLSTM)\b",
    "interface": r"\b(?:LINKAGE SECTION|PROCEDURE DIVISION USING|DCL-PI|DCL-PR|PIC\s|EXPORT\s+SYMBOL)\b",
    "configuration": r"\b(?:CHGCURLIB|ADDLIBLE|USRPRF|AUT\b|GRTOBJAUT|OPTION\(|ACTGRP\(|AUTHORITY|COMMIT\()",
    "screen": r"\b(?:EXFMT|READC|CF\d\d|CA\d\d|DSPSIZ)\b",
}
SIGNALS = {k: re.compile(v, re.I) for k, v in SIGNALS.items()}
CODECS = {"37": "cp037", "037": "cp037", "500": "cp500", "1140": "cp1140",
          "1208": "utf-8", "819": "latin-1", "1252": "cp1252"}


def unpack(data):
    if len(data) > MAX_ARCHIVE:
        raise ValueError("ZIP exceeds the upload limit.")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > 4000 or sum(i.file_size for i in infos) > MAX_EXPANDED:
                raise ValueError("ZIP exceeds member or expanded-size limits.")
            result = {}
            seen = set()
            for info in infos:
                path = info.orig_filename
                parts = path.rstrip("/").split("/")
                if (not path or len(path) > 400 or "\\" in path or ":" in path
                        or any(p in {"", ".", ".."} or p.endswith((".", " ")) for p in parts)
                        or any(ord(c) < 32 for c in path) or info.flag_bits & 1
                        or stat.S_ISLNK(info.external_attr >> 16)):
                    raise ValueError("ZIP contains an unsafe path, link or encrypted member.")
                if info.is_dir():
                    continue
                if path.casefold() in seen:
                    raise ValueError("ZIP contains duplicate member paths.")
                seen.add(path.casefold())
                result[path] = archive.read(info)
            if not result:
                raise ValueError("ZIP has no files.")
            return result
    except (BadZipFile, NotImplementedError, OSError) as exc:
        raise ValueError("Invalid or unsupported ZIP file.") from exc


def manifest(files):
    result = {}
    for path, data in files.items():
        if PurePosixPath(path).name.lower() not in {"source_members.csv", "manifest.csv", "source_manifest.csv"}:
            continue
        root = path.rpartition("/")[0]
        if root.endswith("/operations"):
            root = root.rsplit("/", 1)[0]
        elif root == "operations":
            root = ""
        for row in csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace"))):
            clean = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k and isinstance(v, str)}
            rel = clean.get("path")
            if rel:
                result[(f"{root}/{rel}" if root else rel).casefold()] = clean
    return result


def decode(path, data, metadata):
    encoding_hint = re.search(r"_(?:cp|ccsid)(\d{1,5})\.[^.]+$", path, re.I)
    ccsid = metadata.get("ccsid") or (str(int(encoding_hint[1])) if encoding_hint else "")
    if ccsid and ccsid not in CODECS:
        return "", f"Unsupported CCSID {ccsid}", ccsid
    if not ccsid and (b"\x00" in data[:2048] or path.lower().endswith(".dat")):
        return "", "Binary or unspecified encoding", ccsid
    choices = [CODECS[ccsid]] if ccsid else ["utf-8-sig", "cp1252"]
    width_hint = re.search(r"_(\d{1,5})_(?:cp|ccsid)\d{1,5}\.dat$", path, re.I)
    width_text = metadata.get("record_length") or (width_hint[1] if width_hint else "")
    width = int(width_text) if width_text.isdecimal() and len(width_text) <= 5 else 0
    if width and len(data) % width:
        return "", "Invalid fixed record length", ccsid
    for codec in choices:
        try:
            content = ("\n".join(data[i:i + width].decode(codec) for i in range(0, len(data), width))
                       if width else data.decode(codec))
            return content, codec, ccsid
        except UnicodeError:
            pass
    return "", "Decode failed", ccsid


def classify(path, metadata):
    suffix = PurePosixPath(path).suffix.lower().lstrip(".")
    if "/fixtures/" in f"/{path.lower()}":
        return "Data fixture"
    if "/interfaces/" in f"/{path.lower()}":
        return "Interface sample"
    if suffix == "csv" and "manifest" in path.lower() or path.lower().endswith("/source_members.csv"):
        return "Export manifest"
    return KINDS.get(suffix, KINDS.get(metadata.get("source_type", "").lower(), "Other"))


def scan(path, data, meta):
    posix = PurePosixPath(path)
    kind = classify(path, meta)
    body, encoding, ccsid = decode(path, data, meta)
    if kind == "Other" and any(ord(char) < 32 and char not in "\t\n\r\f" for char in body):
        body, encoding = "", "Binary or unspecified encoding"
    lines = body.splitlines()
    entry = {"path": path, "member": meta.get("member") or posix.stem.upper(), "kind": kind,
             "source_type": meta.get("source_type") or posix.suffix.lstrip(".").upper(),
             "source_file": meta.get("source_file") or (posix.parent.name if kind in PROGRAMS | DDS | {"Copybook"} else ""),
             "source_area": posix.parts[-3] if len(posix.parts) >= 3 else "",
             "library": meta.get("library", ""), "ccsid": ccsid, "encoding": encoding,
             "line_count": len(lines), "bytes": len(data), "sha256": digest(data)}
    facts = []
    def add(category, number, statement, target="", basis="source statement", end=None):
        facts.append({"category": category, "path": path, "start": number, "end": end or number,
                      "statement": statement[:440], "target": target.upper(), "basis": basis})
    if lines:
        add("inventory", 1, f'{kind} member {entry["member"]} · {len(lines)} lines')
    if kind in {"Interface sample", "Operational notes", "Operational script"}:
        if kind == "Interface sample" and lines:
            lengths = sorted({len(line) for line in lines})
            add("interface", 1, f"{len(lines)} records; decoded record lengths {lengths}; encoding {encoding}")
        for n, line in enumerate(lines, 1):
            if kind != "Interface sample" and re.search(
                    r"^#|\blibrar(?:y|ies)\b|CHGCURLIB|ADDLIBLE|SBMJOB|CCSID|scheduler|journal", line, re.I):
                add("operations", n, line.strip())
    if kind in PROGRAMS | DDS | {"Copybook", "Db2 SQL", "Binder"}:
        if lines:
            add("program" if kind in PROGRAMS else "structure", 1,
                f'{entry["member"]} is a {kind} source member.')
        prototypes = {}
        header_sql = kind == "Db2 SQL"
        data_loads = Counter()
        for n, line in enumerate(lines, 1):
            code = line.strip()
            if not code or code.startswith(("//", "--", "/*", "*>")) or (
                kind in DDS and len(line) > 6 and line[6:7] == "*"
            ) or (kind == "COBOL" and line[6:7] in {"*", "/"}):
                continue
            if kind in DDS:
                match = re.match(r"^\s*A\s+(?:(R|K|S|O)\s+)?([A-Z@$#][A-Z0-9_@$#]*)\b", line, re.I)
                if match:
                    role = {"R": "record", "K": "key", "S": "select", "O": "omit"}.get(match[1], "field")
                    if role != "field" or re.match(r"^\s*A\s{8,}", line, re.I):
                        add("database" if kind in {"Physical file", "Logical file", "DDS"} else "screen",
                            n, f"{role.title()} {match[2]} · {code}")
            if kind in {"RPG", "RPGLE", "SQLRPGLE"}:
                declaration = re.search(rf"\bDCL-PR\s+({NAME})\s+EXTPGM\(\s*['\"]({QUAL})", code, re.I)
                if declaration:
                    prototypes[declaration[1].upper()] = declaration[2]
                else:
                    for proc, target in prototypes.items():
                        if re.search(rf"(?<![\w-]){re.escape(proc)}\s*\(", code, re.I):
                            add("program invocation", n, code, target)
            if re.search(r"\bEXEC\s+SQL\b", code, re.I):
                header_sql = True
            for category, regex in PATTERNS:
                if category.startswith("SQL") and not header_sql:
                    continue
                if category == "program call" and kind == "Db2 SQL":
                    continue
                for m in regex.finditer(code):
                    if category == "SQL read" and re.search(r"\bDELETE\s+$", code[:m.start()], re.I):
                        continue
                    if category == "SQL insert" and kind == "Db2 SQL" and re.search(r"\bVALUES\b", code, re.I):
                        name = m[1].upper()
                        data_loads[name] += 1
                        if data_loads[name] > 1:
                            continue
                        add(category, n, f"Literal seed data inserted into {name}.", name)
                    else:
                        add(category, n, code, m[1])
            if kind != "Db2 SQL" and ";" in code:
                header_sql = False
            for category, regex in SIGNALS.items():
                if regex.search(code):
                    add(category, n, code)
            if kind in {"RPG", "RPGLE", "SQLRPGLE"}:
                for branch in re.finditer(r"(?i)\b(if|elseif|when)\s+([^;]+);\s*([^;]+);", code):
                    action = branch[3].strip()
                    if not re.match(r"(?i)(endif|else|endmon|when|other)\b", action):
                        add("branch rule", n, f"When {branch[2].strip()}, the branch executes {action}.")
                if re.match(r"(?i)^(if|elseif|when)\s+[^;]+;$", code) and n < len(lines):
                    following = lines[n].strip().split(";", 1)[0]
                    if following and not re.match(r"(?i)(if|endif|else|when|other|endmon|//)\b", following):
                        add("branch rule", n, f"When {code.split(None, 1)[1][:-1]}, the next statement is {following}.", end=n + 1)
            if kind == "COBOL" and re.match(r"(?i)^WHEN\b", code) and n < len(lines):
                following = lines[n].strip()
                if re.match(r"(?i)^(MOVE|CALL|SET|DISPLAY|COMPUTE|PERFORM|ADD|SUBTRACT)\b", following):
                    add("branch rule", n, f"{code.capitalize()} leads to {following}.", end=n + 1)
            if kind == "Copybook" and re.search(r"\bPIC\b|\bDCL-PR\b|\bDCL-DS\b", code, re.I):
                add("record layout", n, code)
            if kind != "Db2 SQL" and not any(f["start"] == n for f in facts[-16:]):
                for rule in V21:
                    if re.search(rule["regex"], code):
                        add("v2.1 candidate", n, code, basis=rule["category"] + " candidate")
                        break
    return entry, facts


def analysis_groups(inventory, edges):
    linked = defaultdict(set)
    for edge in edges:
        if edge["resolved"] and edge["resolved"] != edge["path"] and edge["category"] != "build member":
            linked[edge["path"]].add(edge["resolved"])
            if edge["category"] in {"program call", "program invocation"}:
                linked[edge["resolved"]].add(edge["path"])
    eligible = PROGRAMS | DDS | {"Copybook", "Db2 SQL", "Binder", "Operational notes",
                                 "Operational script", "Interface sample"}
    return [{"primary": row["path"], "kind": row["kind"],
             "related": sorted(linked[row["path"]])} for row in inventory if row["kind"] in eligible]


PROTOTYPE = re.compile(rf"\bDCL-PR\s+({NAME})\s+EXTPGM\(\s*['\"]({QUAL})", re.I)


def included_program_calls(inventory, facts, files, metadata):
    """Find executable free-form RPG calls through unambiguous local or included prototypes."""
    members = defaultdict(list)
    for item in inventory:
        if item["kind"] == "Copybook":
            members[item["member"].upper()].append(item)
    includes = defaultdict(set)
    for fact in facts:
        if fact["category"] != "copybook":
            continue
        *qualifiers, member = re.split(r"[./,]", fact["target"])
        matches = members[member]
        if qualifiers:
            matches = [row for row in matches if qualifiers[-1] in {
                row["source_file"].upper(), row["library"].upper()}]
        if len(matches) == 1:
            includes[fact["path"]].add(matches[0]["path"])
    known_sites = {(f["path"], f["start"], f["target"]) for f in facts if f["category"] == "program invocation"}
    statements = {}

    def source(path):
        if path not in statements:
            code, _, _ = decode(path, files[path], metadata.get(path.casefold(), {}))
            statements[path] = [(n, row.split("//", 1)[0]) for n, row in enumerate(code.splitlines(), 1)
                                if not row.lstrip().startswith(("//", "/*", "*"))]
        return statements[path]

    for item in inventory:
        path = item["path"]
        if not includes[path] or item["kind"] not in {"RPG", "RPGLE", "SQLRPGLE"}:
            continue
        seen = {path}
        remaining = [path]
        prototypes = defaultdict(set)
        while remaining:
            current = remaining.pop()
            for line, code in source(current):
                if match := PROTOTYPE.search(code):
                    prototypes[match[1].upper()].add((match[2].upper(), current, line))
            for included in includes[current] - seen:
                seen.add(included)
                remaining.append(included)
        if not prototypes:
            continue
        call = re.compile(rf"\b({'|'.join(re.escape(name) for name in sorted(prototypes))})\s*\(", re.I)
        for line, code in source(path):
            if re.search(r"\b(?:DCL-PR|DCL-PI|END-PR|END-PI)\b", code, re.I):
                continue
            sanitized = re.sub(r"'(?:[^']|'')*'", " ", code)
            for match in call.finditer(sanitized):
                matches = prototypes[match[1].upper()]
                if len(matches) != 1:
                    continue
                target, declaration, declaration_line = next(iter(matches))
                if (path, line, target) in known_sites:
                    continue
                known_sites.add((path, line, target))
                yield {"category": "program invocation", "path": path, "start": line, "end": line,
                       "statement": f"Call through {match[1]} prototype", "target": target,
                       "basis": "resolved prototype", "declaration": {"path": declaration, "line": declaration_line}}


def discover(data):
    files = unpack(data)
    metadata = manifest(files)
    with ThreadPoolExecutor(max_workers=6) as executor:
        rows = list(executor.map(lambda p: scan(p, files[p], metadata.get(p.casefold(), {})), sorted(files)))
    inventory = [row[0] for row in rows]
    facts = [fact for _, group in rows for fact in group]
    facts.extend(included_program_calls(inventory, facts, files, metadata))
    by_name = defaultdict(list)
    known_hashes = {}
    for item in inventory:
        by_name[item["member"].upper()].append(item)
        sha = item["sha256"]
        item["duplicate_of"] = known_hashes.get(sha)
        known_hashes.setdefault(sha, item["path"])
    edges = []
    for index, fact in enumerate(facts, 1):
        fact["id"] = f"E{index:05}"
        if not fact["target"] or fact["category"] == "SQL definition":
            continue
        name = re.split(r"[./,]", fact["target"])[-1]
        candidates = by_name[name]
        category = fact["category"]
        if category in {"program call", "program invocation"}:
            candidates = [c for c in candidates if c["kind"] in PROGRAMS]
        if category == "copybook":
            candidates = [c for c in candidates if c["kind"] == "Copybook"]
        if category.startswith("SQL") or category == "logical file base":
            candidates = [c for c in candidates if c["kind"] in DDS | {"Db2 SQL"}]
        if category in {"file declaration", "record I/O"}:
            candidates = [c for c in candidates if c["kind"] in DDS | {"Db2 SQL"}]
        qualifier = re.split(r"[./,]", fact["target"])[:-1]
        if qualifier:
            matches = [c for c in candidates if qualifier[-1] in
                       {c["library"].upper(), c["source_file"].upper()}]
            declared = [c for c in candidates if c["library"] or "," in fact["target"]]
            candidates = matches or ([] if declared else candidates)
        fact["resolution"] = ("export candidate" if len(candidates) == 1 else
                              "ambiguous" if candidates else "unresolved")
        fact["resolved"] = candidates[0]["path"] if len(candidates) == 1 else ""
        edges.append({k: fact[k] for k in ("id", "category", "path", "start", "target", "resolution", "resolved", "declaration")
                      if k in fact})
    gaps = [f"{item['path']}: {item['encoding']}" for item in inventory
            if not item["line_count"] and item["kind"] != "Data fixture"]
    gaps.extend(f"Manifest entry missing from export: {p}" for p in sorted(set(metadata) - {p.casefold() for p in files}))
    return {"inventory": inventory, "facts": facts, "edges": edges, "gaps": gaps,
            "analysis_groups": analysis_groups(inventory, edges),
            "counts": dict(Counter(i["kind"] for i in inventory)),
            "archive_sha256": digest(data), "manifest_entries": len(metadata)}
