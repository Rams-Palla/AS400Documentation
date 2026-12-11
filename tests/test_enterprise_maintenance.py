import io
import re
from pathlib import Path
from zipfile import ZipFile

from app.assembly import assemble
from app.catalog import feature_index
from app.discovery import discover
from app.maintenance import member_declarations
from app.manual import redact_lines
from app.source_evidence import SourceEvidence


def test_embedded_sql_projection_preserves_bindings_and_masks_supplied_values():
    rows = ["exec sql insert into EVENTS (ID, STATE, STAMP, NOTE) values",
            "  (:id, 'P', '00000000', 'person@example.com; optional');",
            "INSERT INTO FIXTURES VALUES ('X', 42, 'fixture-person');"]
    result = list(redact_lines(rows, structural=True))
    assert len(result) == len(rows)
    assert "EVENTS (ID, STATE, STAMP, NOTE)" in result[0]
    assert ":id" in result[1] and "'P'" in result[1] and "'00000000'" in result[1]
    assert "person@example.com" not in "\n".join(result)
    assert "fixture-person" not in result[2] and "42" not in result[2]


def test_rpg_signature_accepts_inline_and_multiline_parameters():
    lines = ["dcl-pr Convert extpgm('CODEMAP');", "inputRecord char(120) const; result",
             "char(16); count packed(9:2); end-pr;"]
    _, contracts, _ = member_declarations({"kind": "RPGLE", "member": "UTIL"}, lines, [])
    assert [(p["name"], p["type"], p["line"]) for p in contracts[0]["parameters"]] == [
        ("INPUTRECORD", "CHAR(120)", 2), ("RESULT", "CHAR(16)", 2), ("COUNT", "PACKED(9:2)", 3)]


def test_reviewed_aliases_consolidate_without_merging_technical_and_business_work():
    rows = [
        {"id": ident, "section": section, "feature": name, "semantic_review": "supported",
         "detail": {"capability_type": kind, "equivalent_feature_labels": [alias]}}
        for ident, section, name, kind, alias in [
            ("P", "programs", "Order fulfillment", "business", "Order dispatch"),
            ("R", "rules", "Order dispatch", "business", "Order fulfillment"),
            ("T", "programs", "Order dispatch", "operational", "Order fulfillment"),
        ]
    ]
    groups = feature_index(rows)
    assert len(groups) == 2
    business = next(row for row in groups if row["kind"] == "business")
    assert business["rules"] == ["R"] and business["units"] == ["P"]
    assert business["id"] == next(row["id"] for row in feature_index(list(reversed(rows))) if row["kind"] == "business")


def test_renamed_benchmark_preserves_structural_behavior_and_evidence():
    archive = Path(__file__).resolve().parents[1] / "AS400_CLMAPP_Synthetic_Source.zip"
    replacements = {"CLMPROC": "RTEENTRY", "CLMBATCH": "RUNQUEUE", "PROCPR": "ROUTEPR",
                    "Process": "Route", "CLMPAYQ": "MAKEENTRY", "CPAY": "TENTRIES",
                    "PAYID": "ENTRYID", "NORESERVE": "NOSPACE", "'PQ'": "'EN'"}
    tokens = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, replacements)) + r")(?!\w)")
    renamed = io.BytesIO()
    with ZipFile(archive) as supplied, ZipFile(renamed, "w") as altered:
        for item in supplied.namelist():
            data = supplied.read(item)
            name = tokens.sub(lambda m: replacements[m[0]], item)
            try:
                source = data.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                data = tokens.sub(lambda m: replacements[m[0]], source).encode("utf-8")
            altered.writestr(name, data)
    data = renamed.getvalue()
    discovery = discover(data)
    snapshot = SourceEvidence(data, discovery)
    doc = assemble({"name": "Renamed source"}, discovery, {"claims": [], "gaps": []},
                   {"issues": [], "gaps": []}, snapshot)
    assert any(row["path"].endswith("/RUNQUEUE.SQLRPGLE") and row["start"] == 17
               and row["resolved"].endswith("/RTEENTRY.SQLRPGLE")
               and row.get("declaration", {}).get("path", "").endswith("/ROUTEPR.RPGLEINC")
               for row in doc["edges"])
    model = doc["developer_maintenance"]
    assert any(row["code"] == "NOSPACE" and row["path"].endswith("/MAKEENTRY.SQLRPGLE")
               for row in model["troubleshooting"])
    assert any(row["label"] == "TENTRIES" for row in model["database"]["entities"])
    assert any(row["program"].endswith("/MAKEENTRY.SQLRPGLE") and row["operation"] == "create"
               and row["target"] == "TENTRIES" for row in doc["data_access"])
