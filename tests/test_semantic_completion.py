from io import BytesIO
from zipfile import ZipFile

from app.agents import contexts_for, preserve_precise_analysis_rules
from app.assembly import assemble, package
from app.catalog import feature_associations
from app.discovery import discover
from app.manual import reconcile_edges, redact_lines, redact_text
from app.maintenance import member_declarations
from app.completeness import coverage_ledger
from app.source_evidence import SourceEvidence
from scripts.evaluate_maintenance import matches_case_claim


def test_member_authoring_has_original_code_and_its_resolved_declaration():
    archive = BytesIO()
    caller = 'LIB/QRPGLESRC/MAIN.RPGLE'
    target = 'LIB/QRPGLESRC/NEXT.RPGLE'
    with ZipFile(archive, 'w') as source:
        source.writestr(caller, "**free\ndcl-pr run extpgm('NEXT'); end-pr;\nif active; run(); endif;\n")
        source.writestr(target, '**free\nreturn;\n')
    discovery = discover(archive.getvalue())
    evidence = SourceEvidence(archive.getvalue(), discovery)
    contexts = list(contexts_for('A3', discovery, [], '', ['programs', 'rules', 'overview'], 'direct', evidence))
    program = next(context for context in contexts if caller in context.scope)
    assert {'programs', 'rules'} <= set(program.sections)
    assert {row['path'] for row in program.evidence if row.get('source')} == {caller, target}
    assert any('if active' in row['source'] for row in program.evidence if row['path'] == caller)
    assert sum(context.sections == ['overview'] for context in contexts) == 1
    overview = next(context for context in contexts if context.sections == ['overview'])
    assert {row['path'] for row in overview.evidence} >= {caller, target}


def test_evaluator_rejects_keyword_hidden_in_metadata_wrong_owner_and_contradictory_outcome():
    case = {'narrative_terms': ['stock', 'reject'], 'required_sections': ['rules'],
            'forbidden_terms': ['updates inventory']}
    claim = {'section': 'rules', 'text': 'This branch logs the outcome.', 'feature': 'Stock reject'}
    assert not matches_case_claim(claim, case)
    assert not matches_case_claim({**claim, 'section': 'programs', 'text': 'Reject when stock is unavailable.'}, case)
    assert not matches_case_claim({**claim, 'text': 'Reject for stock and updates inventory.'}, case)
    assert matches_case_claim({**claim, 'text': 'Reject when stock is unavailable.'}, case)


def test_protected_constant_is_redacted_in_model_evidence_and_narrative(monkeypatch):
    monkeypatch.setenv('IBMI_PROTECTED_LITERALS', '["X", "token fixture 17"]')
    sql = ["exec sql insert into TARGET values (:row,", "'X', 'Y', 'token fixture 17');"]
    projected = list(redact_lines(sql, structural=True))
    assert len(projected) == 2 and ':row' in projected[0] and "'Y'" in projected[1]
    assert "'X'" not in projected[1] and 'token fixture 17' not in projected[1]
    assert redact_text('Sets X and XCODE together.') == 'Sets [protected literal redacted] and XCODE together.'


def test_writable_rpg_interface_preserves_assignment_evidence_without_assuming_output_only():
    _, contracts, _ = member_declarations({'kind': 'RPGLE', 'member': 'UPDATE'}, [
        '**free', 'dcl-pi *n;', '  context char(9) const;', '  result char(4);', 'end-pi;',
        "if context = 'A'; result = 'DONE'; endif;", 'return;',
    ], [])
    supplied, result = contracts[0]['parameters']
    assert supplied['direction'] == 'Input'
    assert result['direction'] is None
    assert result['observed_writes'] == [6]


def test_a_reviewed_direct_span_does_not_prove_a_different_branch_is_documented():
    archive = BytesIO()
    path = 'LIB/QRPGLESRC/SETUP.RPGLE'
    with ZipFile(archive, 'w') as source:
        source.writestr(path, '**free\nif ready; work(); endif;\nif blocked; stop(); endif;\n')
    discovery = discover(archive.getvalue())
    evidence = SourceEvidence(archive.getvalue(), discovery)
    key = evidence.spans(path)[0]['id']
    entry = {'id': 'X', 'section': 'programs', 'evidence': [key], 'semantic_review': 'supported',
             'detail': {'purpose': 'Work when ready.', 'steps': ['Dispatch work.'],
                        'evidence_locations': [{'evidence_id': key, 'start': 2, 'end': 2, 'role': 'direct'}]}}
    row = coverage_ledger(discovery, evidence, [entry])[0]
    assert row['walkthrough_claims'] == ['X']
    assert not row['structurally_complete'] and {gap['line'] for gap in row['unresolved_locations']} == {3}
    candidate = {'id': 'A1-1', 'section': 'rules', 'evidence': [key], 'certainty': 'observed',
                 'detail': {'evidence_locations': [{'evidence_id': key, 'start': 3, 'end': 3, 'role': 'direct'}]}}
    kept, = preserve_precise_analysis_rules([], [{'claims': [candidate]}], evidence, ['rules'])
    assert 'id' not in kept and kept['detail']['evidence_locations'][0]['start'] == 3
    assert not preserve_precise_analysis_rules([kept], [{'claims': [candidate]}], evidence, ['rules'])


def test_same_reviewed_branch_links_a_business_rule_and_a_technical_processing_block():
    path = 'LIB/Q/WORKER.RPGLE'
    detail = {'branches': [{'condition': 'available < quantity', 'action': 'return', 'outcome': 'NOSTOCK'}]}
    program = {'id': 'P', 'section': 'programs', 'heading': 'Stock worker', 'semantic_review': 'supported', 'detail': detail}
    rule = {'id': 'R', 'section': 'rules', 'heading': 'Stock availability', 'semantic_review': 'supported', 'detail': detail}
    ref = {'path': path, 'sha256': 'same', 'verification': 'verified snapshot',
           'locations': [{'role': 'direct', 'start': 9, 'end': 9}]}
    traces = [{'claim_id': row['id'], 'section': row['section'], 'evidence': [ref]} for row in (program, rule)]
    features = [{'id': 'business', 'units': [], 'rules': ['R']}, {'id': 'technical', 'units': ['P'], 'rules': []}]
    inventory = {path: {'kind': 'RPGLE'}}
    assert feature_associations(features, traces, inventory, [program, rule])[0]['source'][0]['start'] == 9
    different = {**rule, 'detail': {'branches': [{**detail['branches'][0], 'condition': 'available > quantity'}]}}
    assert not feature_associations(features, traces, inventory, [program, different])


def test_nested_cobol_copy_preserves_signature_and_source_link():
    archive = BytesIO()
    entry = 'LIB/QCBLSRC/TEST.CBL'
    included = 'LIB/QCBLSRC/LEAF.CPY'
    with ZipFile(archive, 'w') as source:
        source.writestr(entry, 'PROGRAM-ID. TEST.\nLINKAGE SECTION.\nCOPY OUTER.\nPROCEDURE DIVISION USING FIELD-A.\nGOBACK.\n')
        source.writestr('LIB/QCBLSRC/OUTER.CPY', 'COPY LEAF.\n')
        source.writestr(included, '01 FIELD-A PIC X(10).\n')
    raw = archive.getvalue()
    discovery = discover(raw)
    snapshot = SourceEvidence(raw, discovery)
    doc = assemble({'name': 'Nested include fixture'}, discovery, {'claims': [], 'gaps': []},
                   {'issues': [], 'gaps': []}, snapshot=snapshot)
    package(doc, snapshot)
    member = next(row for row in doc['maintenance']['members'] if row['path'] == entry)
    parameter, = member['contracts'][0]['parameters']
    assert parameter['declaration_path'] == included
    assert parameter['type'] == 'PIC X(10)'


def test_external_procedure_binding_is_a_source_candidate_with_export_evidence():
    archive = BytesIO()
    caller = 'LIB/QRPGLESRC/REPORT.RPGLE'
    binder = 'LIB/QSRVSRC/LEDGER.BND'
    with ZipFile(archive, 'w') as source:
        source.writestr(caller, "**free\ndcl-pr check extproc('CHECK_AMT'); end-pr;\ncheck();\n")
        source.writestr(binder, "STRPGMEXP PGMLVL(*CURRENT)\nEXPORT SYMBOL('CHECK_AMT')\nENDPGMEXP\n")
    raw = archive.getvalue()
    discovery = discover(raw)
    edges = reconcile_edges(discovery, [], SourceEvidence(raw, discovery))
    binding, = [edge for edge in edges if edge['category'] == 'external procedure prototype']
    assert (binding['path'], binding['resolved'], binding['start']) == (caller, binder, 2)
    assert binding['declaration'] == {'path': binder, 'line': 2}
    assert binding['resolution'] == 'runtime binding unverified'
    assert not any(edge['category'] == 'program invocation' for edge in edges)
