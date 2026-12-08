import io
import stat
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

from app.assembly import assemble
from app.discovery import discover, unpack
from app.store import LocalStore
from app.workflow import PHASES, add_run, add_source, current, local_tick, new_project

BENCHMARK = Path(__file__).resolve().parents[1] / "AS400_CLMAPP_Synthetic_Source.zip"


@pytest.fixture(scope="module")
def snapshot():
    return discover(BENCHMARK.read_bytes())


def test_clmapp_source_identity_and_encoding(snapshot):
    inventory = snapshot["inventory"]
    assert len(inventory) == 102
    assert snapshot["manifest_entries"] == 75
    assert snapshot["counts"]["Physical file"] == 18
    assert snapshot["counts"]["Display file"] == 3
    assert any(row["path"].endswith("CLMPROC.SQLRPGLE") and row["member"] == "CLMPROC"
               and row["source_file"] == "QRPGLESRC" and row["library"] == "" for row in inventory)
    inbound = next(row for row in inventory if row["path"].endswith("inbound_120_cp037.dat"))
    assert (inbound["ccsid"], inbound["encoding"], inbound["line_count"]) == ("37", "cp037", 10)


def test_source_relationships_and_line_spans(snapshot):
    edges = snapshot["edges"]
    assert any(edge["path"].endswith("CLMNIGHT.CLLE") and edge["target"] == "CLMSYN/CLMIMPORT"
               and edge["resolved"].endswith("CLMIMPORT.SQLRPGLE") and edge["start"] == 3 for edge in edges)
    assert any(edge["path"].endswith("CCLMPOL.LF") and edge["target"] == "CCLAIM"
               and edge["category"] == "logical file base" for edge in edges)
    assert any(edge["path"].endswith("CLMVALID.CBLLE") and edge["resolved"].endswith("INREC.CPY") for edge in edges)
    assert any(fact["category"] == "branch rule" and "expver<>ver" in fact["statement"]
               for fact in snapshot["facts"])


def test_archive_validation():
    for invalid in ("../member.rpgle", "a\\member.rpgle", "a:member.rpgle", "/member.rpgle"):
        stream = io.BytesIO()
        with ZipFile(stream, "w") as zipfile:
            zipfile.writestr(invalid.replace("\\", "/"), "free source")
        payload = stream.getvalue()
        if "\\" in invalid:
            payload = payload.replace(b"a/member.rpgle", b"a\\member.rpgle")
        with pytest.raises(ValueError, match="unsafe"):
            unpack(payload)
    duplicate = io.BytesIO()
    with ZipFile(duplicate, "w") as zipfile:
        zipfile.writestr("APP.RPGLE", "file 1")
        zipfile.writestr("app.rpgle", "file 2")
    with pytest.raises(ValueError, match="duplicate"):
        unpack(duplicate.getvalue())
    link = io.BytesIO()
    with ZipFile(link, "w") as zipfile:
        entry = ZipInfo("link")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        zipfile.writestr(entry, "source")
    with pytest.raises(ValueError, match="unsafe"):
        unpack(link.getvalue())


def test_deterministic_quality_rejects_invalid_spans(snapshot):
    known = snapshot["facts"][0]["id"]
    doc = assemble({"name": "Test"}, snapshot,
                   {"claims": [{"id": "C1", "section": "inventory", "text": "Valid", "evidence": [known]},
                               {"id": "C2", "section": "programs", "text": "Invalid", "evidence": ["unknown"]},
                               {"id": "C3", "section": "programs", "text": "Blocked", "evidence": [known]}], "gaps": []},
                   {"gaps": [], "issues": [{"claim_id": "C3", "severity": "blocking", "reason": "Unsupported"}]})
    assert [row["claim_id"] for row in doc["traceability"]] == ["C1"]
    assert doc["quality"]["blocking_findings"] == 1
    assert len(doc["sections"]) == 15


def test_checkpoint_recovery_and_cancellation(tmp_path):
    from app.workflow import command, start_step
    store = LocalStore(tmp_path)
    project = new_project("Recovery", "", "local-test")
    project_id = project["id"]
    store.create(project)
    add_source(store, project_id, BENCHMARK.name, BENCHMARK.read_bytes(), "zip", "local-test")
    run = current(add_run(store, project_id, [], "local-test"))
    first = start_step(store, project_id, run["id"])
    reloaded = LocalStore(tmp_path)
    assert start_step(reloaded, project_id, run["id"]) == first
    local_tick(reloaded)
    run = current(reloaded.get(project_id))
    assert run["status"] == "queued" and PHASES[run["phase"]] == "discovery"
    command(reloaded, project_id, run["id"], "cancel", None, "", "local-test", 1, "discovery", "cancel-once")
    local_tick(reloaded)
    assert current(reloaded.get(project_id))["status"] == "cancelled"
    command(reloaded, project_id, run["id"], "restart", None, "", "local-test", 1, "discovery", "restart-once")
    assert PHASES[current(reloaded.get(project_id))["phase"]] == "ingestion"


def test_retry_cap_and_explicit_retry(tmp_path):
    from app.workflow import command, commit, start_step
    store = LocalStore(tmp_path)
    project = new_project("Retries", "", "local-test")
    project_id = project["id"]
    store.create(project)
    add_source(store, project_id, BENCHMARK.name, BENCHMARK.read_bytes(), "zip", "local-test")
    run_id = current(add_run(store, project_id, [], "local-test"))["id"]
    for i in range(1, 4):
        task = start_step(store, project_id, run_id)
        assert task["attempt"] == i
        assert current(store.get(project_id))["error"] is None
        status = commit(store, task, error={"type": "TestFailure", "message": "Synthetic transient failure."})
        assert status == ("queued" if i < 3 else "failed")
    revised = command(store, project_id, run_id, "retry", None, "", "local-test", 1, "ingestion", "retried")
    run = current(revised)
    assert run["revision"] == 2 and run["attempt"] == 0 and run["error"] is None
    assert sum(event["action"] == "phase_failed" for event in run["history"]) == 3


def test_feedback_phase_eligibility_and_priority():
    from app.rework import local_plan

    eligible = PHASES[:-1]
    assert local_plan("The inventory omitted source members and the summary needs a rewrite.", eligible).phase == "discovery"
    assert local_plan("Rerun evidence review for the missing citations.", eligible).phase == "evidence"
    assert local_plan("Please correct the batch sequence.", eligible).phase == "analysis"
    assert local_plan("Rewrite the executive summary.", eligible).phase == "documentation"
    assert local_plan("Fix the broken hyperlinks in the HTML.", eligible).phase == "assembly"
    assert local_plan("Make it better.", eligible).phase is None
    assert local_plan("Rerun assembly.", ["ingestion", "discovery"]).phase is None
def test_consolidated_graph_keeps_deep_and_cyclic_relationships_with_canonical_ids():
    from app.assembly import consolidated_graph, dot_source

    paths = [f"{library}/SAME.PF" for library in ("A", "B", "C", "D", "E")]
    inventory = [{"path": path, "member": "SAME", "library": path[0], "kind": "Physical file"} for path in paths]
    edges = [{"id": str(n), "path": source, "resolved": target, "category": "SQL constraint", "start": n,
              "resolution": "export candidate"}
             for n, (source, target) in enumerate(zip(paths, [*paths[1:], paths[0]]), 1)]
    edges.append({**edges[0], "id": "duplicate-declaration", "start": 8})
    graph = consolidated_graph(edges, "database", inventory)
    assert len({node["id"] for node in graph["nodes"]}) == 5
    assert len(graph["connections"]) == 5
    assert len(graph["connections"][0]["evidence"]) == 2
    assert dot_source(graph).count(" -> ") == 5


def test_layout_fields_and_db2_foreign_keys_preserve_distinct_entities_in_one_member():
    from app.assembly import consolidated_graph
    from app.catalog import declared_layouts

    source = [
        "CREATE TABLE DEMO.ACCOUNT (ID CHAR(12), BALANCE DECIMAL(11, 2));",
        "-- CREATE TABLE DEMO.FALSE_TABLE (COL CHAR(1));",
        "CREATE TABLE DEMO.PAYMENT (ACCT CHAR(12),",
        "  MEMO VARCHAR(60) DEFAULT 'REFERENCES SOME_OTHER_TABLE',",
        "  CONSTRAINT ACCT_FK FOREIGN KEY (ACCT) REFERENCES DEMO.ACCOUNT (ID));",
    ]
    path = "DEMO/TABLES.SQL"
    layouts = [{**layout, "id": f"layout-{index}"}
               for index, layout in enumerate(declared_layouts(path, source, "Db2 SQL", "TABLES"))]
    assert [layout["name"] for layout in layouts] == ["DEMO.ACCOUNT", "DEMO.PAYMENT"]
    assert layouts[0]["fields"][1] == {"name": "BALANCE", "type": "DECIMAL", "size": "11", "scale": "2", "line": 1}
    assert layouts[1]["references"] == [{"target": "DEMO.ACCOUNT", "line": 5}]
    graph = consolidated_graph([], "database", [{"path": path, "kind": "Db2 SQL"}], layouts)
    assert len(graph["nodes"]) == 2 and len(graph["connections"]) == 1
    assert graph["connections"][0]["evidence"][0]["line"] == 5
