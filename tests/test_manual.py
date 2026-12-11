import io
import json
from zipfile import ZipFile

import pytest

from app.assembly import assemble, package, source_asset, validate_links
from app import agents
from app.discovery import discover
from app.maintenance import build_reference, compare_signatures
from app.manual import reconcile_edges
from app.source_evidence import SourceEvidence
from app.store import digest


@pytest.fixture
def snapshot():
    data = io.BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr("LIB/DEMO.RPGLE", "**free\ndcl-f LEDGER usage(*update:*output);\n"
                   "dcl-f PANEL workstn;\nchain key LEDGER;\nif %found(LEDGER);\n"
                   "  update BALREC;\nelse;\n  write BALREC;\nendif;\nexfmt MENU;\n"
                   "dcl-ds INPUTS qualified;\n partId char(12);\nend-ds;\n"
                   "dcl-pi *n;\n  account char(12) const;\nend-pi;\n")
        z.writestr("LIB/LEDGER.PF", "     A          R BALREC\n     A            AMOUNT        17P 2\n"
                   "     A          K AMOUNT\n")
        z.writestr("LIB/PANEL.DSPF", "     A                                      CA03(03)\n     A          R MENU\n"
                   "     A            OPT           1A  B  4 35\n")
        z.writestr("LIB/DRIVER.CLLE", "PGM\nCALL PGM(DEMO)\nMONMSG MSGID(CPF0000)\nENDPGM\n")
        z.writestr("LIB/FINANCE.SQLRPGLE", "**free\nexec sql select L.AMOUNT into :pending\n"
                   " from LEDGER L where L.AMOUNT > 0;\n")
        z.writestr("LIB/FORMAT.CPY", "       01 P-RECORD.\n          05 P-AMOUNT PIC 9(9)V99 OCCURS 2 TIMES.\n")
        z.writestr("LIB/SQL.SQL", "CREATE TABLE PAYMENTS (ID CHAR(12));\n"
                   "CREATE INDEX PAY_INDEX ON PAYMENTS(ID);\nINSERT INTO PAYMENTS VALUES ('sample-payment-id');\n")
        z.writestr("LIB/ENV.CLLE", "PGM\nCHGENVVAR ENVVAR(PASSWORD) VALUE('example')\n"
                   "/* api_key='secret-demo-value' */\nENDPGM\n")
    archive = data.getvalue()
    inventory = discover(archive)
    return inventory, SourceEvidence(archive, inventory)


def test_manual_retains_only_supported_material_claims(snapshot):
    discovery, sources = snapshot
    eid = sources.spans("LIB/DEMO.RPGLE")[0]["id"]
    claims = [
        {"id": "A3-good", "section": "rules", "certainty": "observed", "text": "Update when found, otherwise write.",
         "feature": "Ledger maintenance", "heading": "Store ledger record", "evidence": [eid]},
        {"id": "A3-bad", "section": "rules", "certainty": "observed", "text": "Concurrent writers are prevented.",
         "evidence": [eid]},
        {"id": "A3-missing", "section": "rules", "certainty": "observed", "text": "Reruns are idempotent.",
         "evidence": [eid]},
        {"id": "A3-invalid", "section": "rules", "certainty": "observed", "text": "Invalid reference.",
         "evidence": ["E00000"]},
    ]
    reviews = {"issues": [], "gaps": [], "verdicts": [
        {"claim_id": "A3-good", "status": "supported", "reason": "Both branches are visible."},
        {"claim_id": "A3-bad", "status": "unsupported", "reason": "No locking evidence."},
        {"claim_id": "A3-invalid", "status": "supported", "reason": "Invalid test reference."},
    ]}
    doc = assemble({"name": "Fixture"}, discovery, {"claims": claims, "gaps": []}, reviews, sources,
                   provenance={"revision": 2, "runtime": "direct", "sme_status": "pending"})
    rule, = doc["rules"].values()
    assert rule["claim_ids"] == ["A3-good"]
    assert rule["implementations"] == ["LIB/DEMO.RPGLE"]
    assert {row["reason"] for row in doc["risk_register"]} >= {
        "No locking evidence.", "missing explicit review verdict", "invalid source citation"}
    assert doc["traceability"][0]["evidence"][0]["verification"] == "verified snapshot"
    assert doc["quality"]["gates"]["rule_semantic_accuracy"]["status"] == "NOT VALIDATED"


def test_manual_catalog_and_bundle_manifest(snapshot):
    discovery, sources = snapshot
    doc = assemble({"name": "Fixture"}, discovery, {"claims": [], "gaps": []}, {"issues": [], "gaps": []},
                   snapshot=sources, provenance={"revision": 1, "runtime": "deterministic"})
    access = {(row["operation"], row["target_path"]) for row in doc["data_access"]}
    assert {("read", "LIB/LEDGER.PF"), ("update", "LIB/LEDGER.PF"), ("create", "LIB/LEDGER.PF"),
            ("display", "LIB/PANEL.DSPF")} <= access
    fields = {row["name"]: row["fields"] for row in doc["record_layouts"]}
    assert {"INPUTS", "P-RECORD", "PAY_INDEX", "BALREC"} <= fields.keys()
    assert (fields["BALREC"][0]["size"], fields["BALREC"][0]["scale"]) == ("17", "2")
    assert fields["MENU"][0]["direction"] == "input/output"
    assert doc["screen_formats"][0]["keys"][0]["command"] == "CA03"
    lineage, = doc["field_usage"]
    assert (lineage["origin"], lineage["field"], lineage["destination"], lineage["line"]) == (
        "LIB/LEDGER.PF", "AMOUNT", "PENDING", 2)
    members, _, _ = build_reference(doc, sources)
    finding, = compare_signatures(members, sources)
    assert (finding["supplied"], finding["declared"]) == (0, 1)
    with ZipFile(io.BytesIO(package(doc, sources))) as z:
        data = json.loads(z.read("documentation.json"))
        manifest = json.loads(z.read("bundle-manifest.json"))
        assert data["quality"]["gates"]["internal_links"]["status"] == "PASS"
        assert manifest["source_sha256"] == discovery["archive_sha256"]
        assert all(digest(z.read(row["path"])) == row["sha256"] for row in manifest["files"])
        all_text = b"\n".join(z.read(name) for name in z.namelist() if name.endswith((".html", ".json")))
        assert b"sample-payment-id" not in all_text and b"secret-demo-value" not in all_text
    with pytest.raises(ValueError, match="Broken documentation link"):
        validate_links({"index.html": b'<a href="#missing">Broken</a>'})


def test_business_function_navigation_requires_semantics_and_precise_source_overlap(snapshot):
    discovery, sources = snapshot
    program = "LIB/DEMO.RPGLE"
    first, second = sources.spans(program)
    copybook, = sources.spans("LIB/FORMAT.CPY")
    claims = [
        {"id": ident, "section": section, "feature": feature, "heading": title, "text": title,
         "certainty": "observed", "evidence": evidence}
        for ident, section, feature, title, evidence in [
            ("PROGRAM", "programs", "Store ledger record", "Write balance record", [first["id"], copybook["id"]]),
            ("RULE", "rules", "Ledger balance maintenance", "Update when account is found", [first["id"]]),
            ("OTHER", "rules", "Account setup", "Pass account identifier", [second["id"]]),
            ("COPY", "rules", "Shared format", "Format amount", [copybook["id"]]),
            ("NEARBY", "programs", "Unrelated operation", "Open the worker", [first["id"]]),
            ("BLOCKED", "rules", "Unsupported relation", "Prevent duplicate updates", [first["id"]]),
        ]
    ]
    for row in claims:
        if row["id"] in {"PROGRAM", "RULE"}:
            row["detail"] = {"evidence_locations": [
                {"evidence_id": first["id"], "start": 5, "end": 8, "role": "direct"}],
                "related_unit_headings": ["Write balance record"] if row["id"] == "RULE" else []}
    review = {"issues": [{"claim_id": "BLOCKED", "severity": "blocking", "reason": "No evidence"}],
              "gaps": [], "verdicts": [{"claim_id": row["id"], "status": "supported", "reason": "Source visible."}
                                        for row in claims]}
    doc = assemble({"name": "Ledger"}, discovery, {"claims": claims, "gaps": []}, review, sources)
    assert doc["feature_associations"] == [
        {"program": "PROGRAM", "rule": "RULE", "source": [{"path": program, "start": 5, "end": 8}]}
    ]
    with ZipFile(io.BytesIO(package(doc, sources))) as bundle:
        page = bundle.read("index.html").decode()
        assert 'id="business-function-source"' in page
        assert '<h5>Related business rules</h5><ul><li><a href="#claim-RULE">' in page
        assert '<h5>Related programs</h5><ul><li><a href="#claim-PROGRAM">' in page
        assert f'href="{source_asset(program)}#L5"' in page
        assert 'id="L5"' in bundle.read(source_asset(program)).decode()


def test_maintenance_manual_for_independent_inventory_application():
    payload = io.BytesIO()
    caller = "WARE/PGM/QCLSRC/SHIFT.CLLE"
    program = "WARE/PGM/QRPGLESRC/STOCK.SQLRPGLE"
    cobol = "WARE/PGM/QCBLLESRC/SIZECHK.CBLLE"
    copybook = "WARE/PGM/QCBLLESRC/SIZES.CPY"
    record = "WARE/PGM/QCBLLESRC/INPUT.CPY"
    ddl = "WARE/DATA/SQL/SCHEMA.SQL"
    with ZipFile(payload, "w") as source:
        source.writestr(caller, "PGM\nSBMJOB CMD(CALL PGM(STOCK))\nCALL PGM(STOCK)\nENDPGM\n")
        source.writestr(program, "**free\nexec sql select I.QTY into :qty from ITEM I join BIN B on I.ID = B.ID;\n"
                                   "if qty + incoming > maximum;\nstatus = 'NOCAPACITY';\nreturn;\nendif;\n"
                                   "exec sql insert into BIN (ID) values (:ident);\nexec sql commit;\n")
        source.writestr(ddl, "CREATE TABLE ITEM (ID INT PRIMARY KEY, QTY INT);\n"
                              "CREATE TABLE BIN (ID INT REFERENCES ITEM (ID));\n")
        source.writestr(cobol, "PROGRAM-ID. SIZECHK.\nLINKAGE SECTION.\nCOPY SIZES.\n"
                               "PROCEDURE DIVISION USING IN-SIZE\nOUT-CODE.\n"
                               "EVALUATE TRUE\nWHEN IN-SIZE < '00'\nMOVE 'BADSIZE' TO OUT-CODE.\n")
        source.writestr(copybook, "01 IN-SIZE PIC X(2).\n01 OUT-CODE PIC X(10).\n")
        source.writestr(record, "01 INPUT-RECORD.\n05 ITEM-ID PIC X(6).\n05 ITEM-QTY PIC 9(4).\n")
        source.writestr("WARE/operations/OPS.md", "# Operations\nReview reconciliation totals before restarting the job.\n")
    archive = payload.getvalue()
    discovery = discover(archive)
    snapshot = SourceEvidence(archive, discovery)
    ref = snapshot.spans(program)[0]["id"]
    claims = [{"id": "RULE", "section": "rules", "text": "NOCAPACITY is returned when the stock exceeds its limit.",
               "evidence": [ref], "feature": "Stock placement", "heading": "Capacity check", "certainty": "observed",
               "detail": {"kind": "business policy", "capability_type": "business", "evidence_locations": [
                   {"evidence_id": ref, "start": 3, "end": 4, "role": "direct"}]}},
              {"id": "WRONG-SQL", "section": "dependencies", "text": "Delete BIN.",
               "evidence": [ref], "certainty": "observed"}]
    reviewed_edge = {"claim_id": "WRONG-SQL", "path": program, "target": "BIN", "resolved": "",
                     "start": 7, "category": "SQL delete", "evidence": [ref]}
    verdicts = [{"claim_id": c["id"], "status": "supported", "reason": "Review fixture."} for c in claims]
    doc = assemble({"name": "Warehouse"}, discovery, {"claims": claims, "gaps": [], "source_edges": [reviewed_edge]},
                   {"issues": [], "gaps": [], "verdicts": verdicts}, snapshot)
    model = doc["developer_maintenance"]
    capacity = next(row for row in model["troubleshooting"] if row["code"] == "NOCAPACITY")
    assert (capacity["line"], capacity["result_line"], capacity["rules"]) == (3, 4, ["RULE"])
    assert capacity["calculator"]["limit"] == "maximum"
    assert model["programs"][program]["transaction_sites"] == [{"line": 8, "operation": "COMMIT"}]
    assert model["batch_flows"][0]["steps"][0]["command"] == "Submit"
    flat = next(row for row in doc["record_layouts"] if row["path"] == record)
    assert flat["display_length"] == 10
    assert [field["character_positions"] for field in flat["fields"]] == [[1, 6], [7, 10]]
    assert {relation["type"] for relation in model["database"]["relationships"]} == {
        "observed SQL comparison", "declared SQL foreign key"}
    assert not any(row["claim_id"] == "WRONG-SQL" for row in doc["traceability"])
    assert any("SQL operation or target" in row["reason"] for row in doc["risk_register"])
    with ZipFile(io.BytesIO(package(doc, snapshot))) as bundle:
        data = json.loads(bundle.read("documentation.json"))
        member = next(row for row in data["maintenance"]["members"] if row["path"] == cobol)
        params = member["contracts"][0]["parameters"]
        assert [(p["name"], p["type"]) for p in params] == [("IN-SIZE", "PIC X(2)"), ("OUT-CODE", "PIC X(10)")]
        assert all(p["declaration_path"] == copybook for p in params)
        html = bundle.read("maintenance/troubleshooting.html").decode()
        assert f'id="{capacity["id"]}"' in html and "Illustrative calculation" in html
        assert "Review reconciliation totals" in bundle.read("maintenance/operations.html").decode()
        assert "logical-data.dot" in bundle.namelist()


def test_hybrid_preserves_static_edges_and_keeps_distinct_reviewed_findings(snapshot):
    discovery, sources = snapshot
    caller = "LIB/DRIVER.CLLE"
    original = sources.spans(caller)[0]["id"]
    reviewed = [
        {"path": caller, "target": "DEMO", "resolved": "", "category": "program call",
         "claim_id": "A3-1", "start": 1, "id": original, "evidence": [original], "resolution": "unresolved"},
        {"path": caller, "target": "EXTERNAL", "resolved": "", "category": "interface",
         "claim_id": "A3-2", "start": 1, "id": original, "evidence": [original], "resolution": "unresolved"},
    ]
    reconciled = reconcile_edges(discovery, reviewed, sources)
    demo, = [row for row in reconciled if row["path"] == caller and row["target"] == "DEMO"]
    assert demo["resolved"] == "LIB/DEMO.RPGLE" and demo["start"] == 2
    assert demo["supporting_claims"] == ["A3-1"]
    assert any(row["target"] == "EXTERNAL" and row["provenance"] == "reviewed agent finding" for row in reconciled)


def test_qualified_repair_requires_new_independent_verdict(snapshot, monkeypatch):
    discovery, sources = snapshot
    key = sources.spans("LIB/DEMO.RPGLE")[0]["id"]
    claim = {"id": "claim-1", "section": "rules", "certainty": "observed", "text": "Runtime is guaranteed.",
             "evidence": [key]}
    review = {"issues": [], "verdicts": [{"claim_id": claim["id"], "status": "qualified",
                                       "reason": "Only describe the source."}]}

    async def revise(role, contexts, cache, source):
        assert role == "A3"
        revised = {**claim, "text": "Write is in the else branch."}
        return [{"claims": [revised]}], {}, None

    monkeypatch.setattr(agents, "remote_analysis", revise)
    monkeypatch.setattr(agents, "run_agent", lambda *a: {"issues": [], "verdicts": [], "metrics": {}})
    assert agents.repair_qualified_claims(discovery, {"claims": [claim]}, review, None, sources)["repaired_claims"] == {}
    monkeypatch.setattr(agents, "run_agent", lambda *a: {"issues": [], "verdicts": [
        {"claim_id": claim["id"], "status": "supported", "reason": "The else branch is shown."}], "metrics": {}})
    accepted = agents.repair_qualified_claims(discovery, {"claims": [claim]}, review, None, sources)
    assert accepted["repaired_claims"][claim["id"]]["text"] == "Write is in the else branch."
