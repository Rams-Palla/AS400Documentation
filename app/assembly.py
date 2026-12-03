import html
import io
import json
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .agents import SECTIONS
from .config import AGENT_RUNTIME, MODE, ROOT
from .discovery import DDS, PROGRAMS
from .store import digest, encode


def assemble(project, discovery, author, review, sources=None):
    files = {row["path"]: row for row in discovery["inventory"]}
    facts = {fact["id"]: fact for fact in discovery["facts"]}
    issues = review["issues"]
    blocked = {issue["claim_id"] for issue in issues if issue["severity"].lower() == "blocking"}
    claims = []
    gaps = list(dict.fromkeys(discovery["gaps"] + author["gaps"] + review["gaps"]))
    for entry in author["claims"]:
        if entry["id"] in blocked:
            continue
        for key in entry["evidence"]:
            if key not in facts and sources is not None and (span := sources.resolve(key)):
                facts[key] = span
        refs = [facts.get(key) for key in entry["evidence"]]
        if not refs or any(not f or f["path"] not in files or
                           not 1 <= f["start"] <= f["end"] <= files[f["path"]]["line_count"] for f in refs):
            gaps.append(f"Excluded {entry['id']} due to invalid source citation.")
            continue
        claims.append(entry)
    traces = [{
        "claim_id": c["id"], "section": c["section"], "evidence": [
            {"id": f["id"], "path": f["path"], "start": f["start"], "end": f["end"],
                "sha256": files[f["path"]]["sha256"],
                **{k: f[k] for k in ("column", "end_column") if k in f}}
            for f in (facts[key] for key in dict.fromkeys(c["evidence"]))]
    } for c in claims]
    analyzed = {ref["path"] for row in traces if row["section"] != "inventory" for ref in row["evidence"]}
    scoped = set(sources.index()) if sources is not None else {
        p for p, i in files.items() if i["kind"] in PROGRAMS | DDS | {"Db2 SQL", "Copybook", "Binder"}}
    edges = discovery["edges"]
    if sources is not None:
        retained = {c["id"] for c in claims}
        edges = [edge for edge in author["source_edges"] if edge["claim_id"] in retained]
    coverage = round(100 * len(analyzed & scoped) / len(scoped), 1) if scoped else 0
    file_count = len(files)
    score = round(100 * len(claims) / len(author["claims"]), 1) if author["claims"] else 0
    summary = {"source_files": file_count, "scoped_source_members": len(scoped),
               "members_with_analysis": len(analyzed & scoped), "coverage_percent": coverage,
               "sections": len(SECTIONS), "claims": len(claims), "verified_citations_percent": 100 if claims else 0,
               "quality_score": score, "quality_measure": "Percentage of candidate claims retained after citation and reviewer checks",
               "review_issues": len(issues), "blocking_findings": len(blocked),
               "unresolved_dependencies": sum(e["resolution"] != "export candidate" for e in edges),
               "source_kinds": discovery["counts"], "engine": MODE, "agent_runtime": AGENT_RUNTIME,
               "analysis_groups": len(discovery.get("analysis_groups", []))}
    if sources is not None:
        summary["analysis_input"] = "original source"
        summary["analysis_groups"] = len(scoped)
        summary["claims_by_certainty"] = dict(Counter(c["certainty"] for c in claims))
    sections = []
    for section in SECTIONS:
        key = section["id"]
        selected = [c for c in claims if c["section"] == key]
        derived = key in {"quality", "traceability"} or key == "inventory" and file_count > 0
        sections.append({**section, "status": "available" if selected or derived else "insufficient evidence",
                         "claims": selected, "reason": "" if selected or derived else
                         "The approved export and verified analysis do not establish this subject."})
    return {"schema": "1.0", "application": project["name"], "source_sha256": discovery["archive_sha256"],
            "sections": sections, "inventory": list(files.values()), "edges": edges,
            "traceability": traces, "quality": summary, "review_issues": issues, "gaps": gaps}


def esc(value):
    return html.escape(str(value), quote=True)


STYLE = """
:root{font-family:system-ui;color:#19243a;background:#f1f5fa}*{box-sizing:border-box}
body{margin:0;display:grid;grid-template-columns:17rem 1fr;min-height:100vh}nav{background:#10223d;color:white;padding:1.5rem;position:sticky;top:0;height:100vh;overflow:auto}nav a{display:block;color:#dae5f6;text-decoration:none;padding:.4rem 0;font-size:.9rem}nav span{color:#73d8e1}
main{padding:2rem;min-width:0}h1{margin-bottom:.5rem}section{background:white;border:1px solid #dce5ef;border-radius:.75rem;margin:1.1rem 0;padding:1.25rem;overflow:auto}li{margin:.45rem 0}input{padding:.7rem;width:100%;max-width:32rem;border:1px solid #b6c8dc;border-radius:.5rem}table{width:100%;border-collapse:collapse;font-size:.86rem}td,th{padding:.5rem;text-align:left;border-bottom:1px solid #e5edf4}small{color:#4c5d74}code{overflow-wrap:anywhere}img{max-width:100%;max-height:40rem}a{color:#006a7d}.links{display:flex;gap:1rem;flex-wrap:wrap}.citations{display:block;color:#405771}li[hidden],tr[hidden]{display:none}@media(max-width:720px){body{display:block}nav{position:static;height:auto}nav a{display:inline-block;margin-right:.6rem}main{padding:1rem}}
"""
STYLE += """
.contents{border:1px solid #dce5ef;background:white;border-radius:.75rem;padding:1rem 1.25rem;margin:1rem 0}
.contents ul{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));padding-left:1.2rem}
:target{scroll-margin:1rem}li:target,tr:target{background:#e9f5f8}a:focus-visible{outline:2px solid #006a7d}
"""
JS = """
const field = document.querySelector('#query');
field.addEventListener('input', () => {
  const search = field.value.toLowerCase().trim();
  for (const item of document.querySelectorAll('[data-search]')) {
    item.hidden = !!search && !item.textContent.toLowerCase().includes(search);
  }
});
document.addEventListener('click', event => {
  const link = event.target.closest('a[href^="#"]');
  if (!link) return;
  const target = document.getElementById(link.hash.slice(1));
  if (target?.hidden) {
    field.value = '';
    field.dispatchEvent(new Event('input'));
  }
});
"""


@dataclass(frozen=True)
class Link:
    href: str
    label: str

    def html(self):
        return f'<a href="{esc(self.href)}">{esc(self.label)}</a>'


def table(headers, rows, row_ids=None):
    def render_row(index, row):
        anchor = f' id="{esc(row_ids[index])}"' if row_ids is not None else ""
        cells = "".join(f"<td>{value.html() if isinstance(value, Link) else esc(value)}</td>" for value in row)
        return f"<tr data-search{anchor}>{cells}</tr>"

    return ("<table><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) +
            "</tr></thead><tbody>" + "".join(render_row(index, row) for index, row in enumerate(rows)) + "</tbody></table>")


def render_page(doc, doxygen, graph_names):
    traces = {row["claim_id"]: row["evidence"] for row in doc["traceability"]}
    links = [Link(f'#{s["id"]}', s["title"]).html() for s in doc["sections"]]
    contents = "".join(f"<li>{link}</li>" for link in links)
    members = {row["path"]: "member-" + digest(row["path"].encode())[:24] for row in doc["inventory"]}
    related = {}
    for trace in doc["traceability"]:
        if trace["section"] == "inventory":
            continue
        for ref in trace["evidence"]:
            linked = related.setdefault(ref["path"], {})
            if trace["section"] not in linked:
                linked[trace["section"]] = trace["claim_id"]
    titles = {s["id"]: s["title"] for s in doc["sections"]}

    def member_link(path):
        return Link("#" + members[path], path) if path in members else path

    def related_link(path):
        match = next(iter(related.get(path, {}).items()), None)
        return Link(f"#claim-{match[1]}", titles[match[0]]) if match else ""

    sections = []
    for section in doc["sections"]:
        key = section["id"]
        claims = []
        for claim in section["claims"]:
            claim_id = claim["id"]
            evidence = " · ".join(Link(f'#trace-{claim_id}-{ref["id"]}',
                                      f'{ref["path"]}:{ref["start"]}–{ref["end"]} ({ref["id"]})').html()
                                  for ref in traces[claim_id])
            certainty = f'<strong>{esc(claim["certainty"].capitalize())}</strong> · ' if "certainty" in claim else ""
            claims.append(f'<li id="claim-{esc(claim_id)}" data-search>{certainty}{esc(claim["text"])}'
                          f'<small class="citations">{evidence}</small></li>')
        body = "<ul>" + "".join(claims) + "</ul>" if claims else ""
        if key == "inventory":
            body = table(["Member", "Kind", "Source path", "Encoding", "CCSID", "Lines", "Duplicate of", "Related analysis"],
                         ([i["member"], i["kind"], i["path"], i["encoding"], i["ccsid"], i["line_count"],
                           member_link(i["duplicate_of"] or ""), related_link(i["path"])]
                          for i in doc["inventory"]), list(members.values())) + body
        if key in graph_names:
            body = f'<figure><a href="{key}.svg"><img src="{key}.svg" alt="{esc(section["title"])} diagram"></a></figure>' + body
        if key == "dependencies":
            body += table(["Source", "Line", "Type", "Target", "Resolution", "Export match"],
                          ([member_link(e["path"]), e["start"], e["category"], e["target"], e["resolution"], member_link(e["resolved"])]
                           for e in doc["edges"]))
        if key == "risks":
            body += "<ul>" + "".join(f"<li data-search>{esc(g)}</li>" for g in doc["gaps"]) + "</ul>"
        if key == "traceability":
            rows = [(t["claim_id"], e) for t in doc["traceability"] for e in t["evidence"]]
            body = table(["Claim", "Evidence", "Path", "Lines", "SHA-256"],
                         ([Link(f"#claim-{claim_id}", claim_id), e["id"], member_link(e["path"]),
                           f'{e["start"]}–{e["end"]}', e["sha256"]] for claim_id, e in rows),
                         [f'trace-{claim_id}-{e["id"]}' for claim_id, e in rows])
        if key == "quality":
            body = table(["Metric", "Value"], ((k.replace("_", " ").title(), v) for k, v in doc["quality"].items()))
            body += table(["Claim", "Severity", "Finding"], ((i["claim_id"], i["severity"], i["reason"])
                                                           for i in doc["review_issues"]))
        template = (ROOT / f"blueprints/golden/{key}.md").read_text(encoding="utf-8")
        template_body = template.split("\n\n", 1)[1]
        scope, _ = template_body.split("{{claims}}", 1)
        reason = f'<p>{esc(section["reason"])}</p>' if section["reason"] else ""
        sections.append(f'<section id="{key}"><h2>{esc(section["title"])}</h2><p>{esc(scope.strip())}</p>'
                        f'<p class="links"><a href="#contents">Contents</a><a href="sections/{key}.json">Section JSON</a></p>'
                        f'{body}{reason}</section>')
    doxy_link = '<a href="doxygen/index.html">Doxygen reference</a>' if doxygen else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(doc["application"])} · AS400 documentation</title><link rel="stylesheet" href="site.css"><body>
<nav><b>ValueMomentum</b><p><span>AS400 Documentation</span></p>{''.join(links)}</nav>
<main><header><h1>{esc(doc["application"])}</h1><p>Technical documentation · {doc["quality"]["sections"]} deliverables</p>
<p class="links"><a href="documentation.json">Structured JSON</a>{doxy_link}</p>
<label for="query">Find text in this documentation</label><br><input id="query" type="search" placeholder="Program, claim or source file…"></header>
<div class="contents" id="contents"><h2>Contents</h2><ul>{contents}</ul></div>
{''.join(sections)}</main><script src="search.js" defer></script></body></html>"""


def dot_source(edges, section):
    by_name = set()
    lines = ['digraph IBM_i {', 'rankdir=LR; graph [bgcolor="transparent"];',
             'node [shape=box,style="rounded,filled",fillcolor="#e8f5fb",color="#4c7894",fontname="Helvetica"];']
    for edge in edges:
        category = edge["category"]
        if section == "database" and category not in {"logical file base", "SQL constraint"}:
            continue
        if section == "batch" and not ("/QCL" in edge["path"] and category == "program call"):
            continue
        if section == "architecture" and category not in {"program invocation", "program call", "logical file base"}:
            continue
        if not edge["resolved"] or category == "build member":
            continue
        source = Path(edge["path"]).stem
        target = Path(edge["resolved"]).stem
        triplet = source, target, category
        if source == target or triplet in by_name:
            continue
        by_name.add(triplet)
        lines.append(f'{json.dumps(source)} -> {json.dumps(target)} [label={json.dumps(category)}];')
        if len(by_name) >= 85:
            break
    return "\n".join([*lines, "}"]), bool(by_name)


def run_renderer(command, cwd):
    result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"Documentation renderer {Path(command[0]).name} failed (exit {result.returncode}).")


def package(doc):
    assets = {"site.css": STYLE.encode(), "search.js": JS.encode()}
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        dot = shutil.which(os.getenv("GRAPHVIZ_DOT", "dot"))
        doxygen = shutil.which(os.getenv("DOXYGEN_PATH", "doxygen"))
        if MODE == "azure" and not (dot and doxygen):
            raise RuntimeError("Graphviz and Doxygen are required in the Azure processing image.")
        graph_names = set()
        for section in ("architecture", "database", "batch"):
            source, has_edges = dot_source(doc["edges"], section)
            if not has_edges:
                continue
            name = f"{section}.dot"
            assets[name] = source.encode()
            if dot:
                (temp / name).write_bytes(assets[name])
                run_renderer([dot, "-Tsvg", name, "-o", f"{section}.svg"], temp)
                assets[f"{section}.svg"] = (temp / f"{section}.svg").read_bytes()
                graph_names.add(section)
        if doxygen:
            pages = temp / "pages"
            pages.mkdir()
            for section in doc["sections"]:
                key = section["id"]
                scope = (ROOT / f"blueprints/golden/{key}.md").read_text(encoding="utf-8")
                lines = [f'# {section["title"]} {{#{key}}}', "", scope.split("\n\n")[1], ""]
                for claim in section["claims"]:
                    statement = esc(claim["text"]).replace("@", "&#64;").replace("\\", "&#92;")
                    lines.append(f'<p>{statement} [{", ".join(claim["evidence"])}]</p>')
                if key in graph_names:
                    lines.extend(["", f'![{section["title"]}]({key}.svg)'])
                (pages / f"{key}.md").write_text("\n".join(lines), encoding="utf-8")
            config = """PROJECT_NAME = "ValueMomentum AS400 Reference"
INPUT = pages
FILE_PATTERNS = *.md
GENERATE_HTML = YES
HTML_OUTPUT = doxygen
GENERATE_LATEX = NO
GENERATE_TREEVIEW = YES
SEARCHENGINE = YES
QUIET = YES
IMAGE_PATH = .
"""
            (temp / "Doxyfile").write_text(config, encoding="utf-8")
            run_renderer([doxygen, "Doxyfile"], temp)
            assets.update({p.relative_to(temp).as_posix(): p.read_bytes() for p in (temp / "doxygen").rglob("*") if p.is_file()})
        doc["quality"]["renderers"] = {"html": "Golden Templates", "doxygen": bool(doxygen),
                                        "graphviz": bool(dot), "diagrams": sorted(graph_names)}
        if [section["id"] for section in doc["sections"]] != [section["id"] for section in SECTIONS]:
            raise ValueError("The documentation bundle must contain all 15 sections in order.")
        traces_by_section = {}
        for ref in doc["traceability"]:
            traces_by_section.setdefault(ref["section"], []).append(ref)
        report_data = {"inventory": doc["inventory"], "dependencies": doc["edges"],
                       "risks": doc["gaps"], "traceability": doc["traceability"],
                       "quality": {"metrics": doc["quality"], "review": doc["review_issues"]}}
        for section in doc["sections"]:
            key = section["id"]
            assets[f"sections/{key}.json"] = encode({**section, "data": report_data.get(key),
                                                    "traceability": traces_by_section.get(key, [])})
        assets["documentation.schema.json"] = (ROOT / "blueprints/golden/schema.json").read_bytes()
        assets["documentation.json"] = encode(doc)
        assets["index.html"] = render_page(doc, bool(doxygen), graph_names).encode()
    memory = io.BytesIO()
    with ZipFile(memory, "w", ZIP_DEFLATED) as archive:
        for name, data in assets.items():
            archive.writestr(name, data)
    return memory.getvalue()
