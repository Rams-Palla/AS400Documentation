import io
import json
from zipfile import ZipFile

import pytest

from app.assembly import assemble, package, validate_links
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
