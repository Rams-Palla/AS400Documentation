# Enterprise IBM i semantic maintenance validation

The implementation uses the existing local CLI and four Microsoft Agent Framework roles. A1, A2 and A3 invoke `gpt-5-mini` and A4 invokes `gpt-5.1` through Azure OpenAI Responses. ZIP processing, IBM i discovery, citation checks, layout and publication remain deterministic. The new run uses a separate local store and leaves the earlier review bundles intact.

## Confirmed causes

- The previous source-first documentation planner stripped `source` when resolving original span IDs. A3 added raw source for some program requests, while other sections and oversized members often received claims or isolated snippets. The new planner provides the projected source for cited spans and groups executable source by member before application-level synthesis.
- The old overview and architecture selected the first few claims per section and appended fallback prose in source-first mode. This admitted setup material. The current source-first path samples executable behavior and boundary evidence separately, then requests synthesis after member authoring.
- In live overview synthesis, Azure returned 14 findings labeled `programs` for the `overview` request. The application rejected the wrong section. A3 now sends an enum for the assigned section and an enum of request-local citation IDs, then resolves valid IDs back to immutable source spans. A live verification returned 17 valid overview findings and 15 valid architecture findings with the corrected contract.
- The prior repair loop only revisited existing rejected claims. The new loop records source-derived open responsibilities and locations, prioritizes high-impact executable candidates, then submits newly authored material for A4 review. Direct citations and independent validation still apply.
- The earlier benchmark could combine a precise citation from one claim with narrative words from a different claim. It now joins the verdict, narrative, precise source coordinates and HTML anchor on the same finding. It can also require an actual function-to-rule-to-block association or targeted diagnostics.

## IMP-01 through IMP-20 closure matrix

Implementation status below describes the demonstrated behavior and any remaining gap. Release readiness depends on a separate semantic benchmark, an independent SME and, for native claims, IBM i evidence.

| Item | Objective | Implementation and verification | Status and remaining evidence |
|---|---|---|---|
| IMP-01 | Canonical application functionality | `agents.py` synthesizes program findings and source context. `catalog.py` gives preference to supported application-level aliases and keeps untyped capabilities unresolved. | Partially Implemented. Full taxonomy and equivalence across independent applications still require validation. |
| IMP-02 | Application overview | `agents.py` runs a separate synthesis on diverse executable and boundary evidence. It excludes raw fallback prose from overview and architecture. | Implemented for the new source-first workflow. Overview semantic completeness remains an independent review item. |
| IMP-03 | Complete program walkthroughs | `agents.py`, `completeness.py` and `assembly.py` schedule executable source, consolidate large members, record responsibilities and render remaining gaps beside program behavior. | Partially Implemented. A walkthrough counts as complete only when supported findings cover its source-derived responsibilities and locations. Whole-program correctness also requires a reference review. |
| IMP-04 | Rule completeness | `agents.py`, A1/A3 tasks and `completeness.py` use original program chunks, exact branch locations and reanalysis to recover omissions. | Partially Implemented. Automated scenarios measure selected behaviors. Zero critical omissions requires an independent rule register. |
| IMP-05 | Lifecycle | A3 can author guards, actions and resulting states. `developer.py` and `assembly.py` render reviewed transitions and observed calls. | Partially Implemented. Cross-program order and deployment behavior need independent source analysis or runtime evidence. |
| IMP-06 | Troubleshooting | `developer.py` joins supported precise branches and reviewed rule/block associations. It distinguishes repeated codes and shows corroborated guidance. | Partially Implemented. Branches without documented diagnostics and source-backed recovery remain gaps. |
| IMP-07 | Valid semantic navigation | `catalog.py` requires reviewed explicit titles, compatible canonical scope and direct evidence on both ends for call-linked associations. The evaluator checks exact navigation when configured. | Implemented for supported precise ranges and uniquely associated call-linked units. Benchmark attainment is reported separately. |
| IMP-08 | Evidence policy | `manual.py`, `source_evidence.py` and `evidence_review.py` preserve allowed SQL structure, apply a protected literal list, and fingerprint the policy for cache reuse. | Implemented for the configured literal and SQL projection controls. Tenant data classification and customer approval require deployment policy and designated reviewers. |
| IMP-09 | Logical data model | `developer.py` stores a compound predicate with every participating entity and comparison, with supporting lines and unverified runtime status. | Partially Implemented. Native record-level and cross-program inferred data relationships are incomplete. |
| IMP-10 | Dependency resolution | `catalog.py` and `manual.py` reconcile source file and object type for supported build members. Analysis and A4 receive originating and target evidence. | Partially Implemented. Service-program bindings and changing runtime library lists remain limited to available declaration evidence. Precision and recall require independent reference data. |
| IMP-11 | End-to-end lineage | Existing SQL bindings are retained. A2/A3 can author ordered lineage, and `assembly.py` renders independently reviewed transformation chains beside the field dictionary. | Partially Implemented. Complete RPG/COBOL cross-program transformations and runtime schema correspondence are not established. |
| IMP-12 | Interface semantics | `maintenance.py` preserves arity and declaration attributes and adds observed free-form RPG parameter writes without asserting output-only behavior. | Implemented for supported declarations and directly observed writes. Native ABI, caller aliasing and conversion still require verification. |
| IMP-13 | Batch recovery | A3 receives application boundaries, call sites and operations evidence. Existing job, transaction, counter and reconciliation views remain. | Partially Implemented. Source alone cannot establish native escape propagation, journaling and recovery safety. |
| IMP-14 | Interactive documentation | Existing screen field attributes and call traversal remain. Member-block authoring uses the actual source and reports the available behavior. | Partially Implemented. Complete menus, navigation and 5250 execution require fixture or native verification. |
| IMP-15 | Security | A1/A2 prompts keep authorization logic separate from deployment settings. A4 reviews relationships and rejects unsupported native authority. | Partially Implemented. Actual object authorities and job attributes require runtime evidence, and not all authorization paths have independent review. |
| IMP-16 | Inventory and architecture | Deterministic inventory is preserved. New boundary synthesis supplements component graphs and resolved build references. | Implemented for the archived inventory and evidence-backed architecture from source. Deployed topology remains unverified. |
| IMP-17 | Risk consolidation | Existing risk grouping, links and individual finding retention preserved. | Implemented for generated risk records. |
| IMP-18 | Coverage-driven evidence review | `completeness.py` and `agents.py` account for missing responsibilities, run bounded repair rounds, and send each new candidate to A4. `evidence_review.py` retains corroborating context in split reviews and checkpoints results. | Implemented for missing or previously rejected program material within the configured repair budget. Open omissions and performance are measured on the draft. |
| IMP-19 | Independent quality validation | `assembly.py` emits separate member and program ledgers. `evaluate_maintenance.py` requires aligned narrative and precise evidence and can test relationships and diagnostics. | Partially Implemented. Automated scenario checks are available. Independent semantic accuracy, native execution and final approval require external evidence. |
| IMP-20 | Semantic ownership and deduplication | A3 owning templates, primary-member authoring, canonical labels and application synthesis reduce repeat descriptions. Assembly deduplicates equivalent formatting while preserving distinct structured outcomes and citations. | Partially Implemented. Full paraphrase equivalence and unresolved cross-section conflicts still require an independent review. |

## Execution and evidence

- Run `python -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name 'Enterprise Semantic Maintenance' --timeout 21600` with `APP_MODE=local`, `AGENT_RUNTIME=direct` and the approved Azure endpoint configured. Use a distinct `APP_DATA` for a clean comparison. The existing commands to export, serve, approve and publish remain available.
- The default per-member source text budget is 14,000 encoded bytes, plus bounded related source and context. Read-only evidence lookup remains bounded. Set `IBMI_SEMANTIC_CONTEXT_BYTES` between 6,400 and 48,000. Independent A3 primary authoring batches share the configured token pacing between two lanes by default. `IBMI_AUTHOR_CONCURRENCY` accepts `1` or `2`. Omission recovery defaults to 16 A3 work items across two rounds, with independent A4 review. It can be adjusted using `IBMI_OMISSION_REPAIR_REQUESTS` and `IBMI_OMISSION_REPAIR_ROUNDS`.
- `IBMI_SQL_EVIDENCE_POLICY=conservative` masks INSERT values. `IBMI_PROTECTED_LITERALS` is an optional JSON list of single-line strings matched at identifier boundaries. These controls complement source approval and data classification. They do not discover every customer-specific secret or determine whether a submission is authorized. Configure protected values securely.
- Use `python -m scripts.evaluate_maintenance <draft.zip> <source.zip> tests/fixtures/maintenance-scenarios.json --baseline <earlier.zip> --output <report.json>`. Compare runs using the same evaluator version and reference set. Historical scores from the looser evaluator are not directly comparable.
- The primary synthetic benchmark contains 102 archive members and 25 executable members. The independently named validation runs cover a representative renamed application slice and a separate warehouse fixture. These benchmarks do not establish native IBM i execution or enterprise-scale capacity.
- Resource limits remain 25 MiB compressed, 100 MiB expanded, and 4,000 archive files. Data fixtures are excluded from agent source lookup. Binding directories, job overrides, deployment authorities, native 5250, runtime CCSID conversion and actual commitment control require native evidence. Model calls use bounded contexts, project-scoped artifact/cache paths, retry checkpoints and provider-side rate limits.

## Benchmark checkpoints

The strengthened evaluator confirmed the original 85.2% and port 8019 60.5% member coverage baselines with the same source hash. On the current scenario checks the two earlier bundles pass 0/20 and 2/20, respectively. The historical 9/20 for port 8019 used looser checks and remains a separate measurement.

The warehouse fixture reached draft review with calls from all four roles. Its first draft passed 0/2 checks because the cited ranges were too broad. After reauthoring and independent A4 review from the same Azure analysis checkpoint, it passed both cases, retained seven precise rule-to-block links, and passed the structural walkthrough check for its one executable member.

The seven-member renamed slice also reached draft review with all four roles. Its recheck documented all seven members by the member citation metric and identified the renamed reserve decision. It passed 0/2 exact maintenance checks. Related evidence covered multiple guard lines, the insert semantics needed qualification, and the single program walkthrough did not pass review. The fixture demonstrates that seeing the renamed behavior and producing a complete maintenance walkthrough are separate checks.

## Original benchmark result

Run `8482173f87f842ea9c812ea311b4b06b` used the unchanged synthetic ZIP. One A3 request timed out and recovered through the existing checkpoint retry. Draft v1 assembled in 2 hours 58 minutes. Scoped overview and architecture revisions reused saved analysis and produced Draft v3 in 3 hours 20 minutes total. Draft v3 awaits SME review and is served on port 8020.

| Metric | Earlier baseline | Port 8019 baseline | Port 8020 Draft v3 |
|---|---:|---:|---:|
| Documented eligible members | 69/81 | 49/81 | 79/81 |
| Member documentation coverage | 85.2% | 60.5% | 97.5% |
| Authored program walkthroughs | 11/25 | 10/25 | 12/25 |
| Source-derived program responsibility check | Unavailable | Unavailable | 1/25 |
| Feature associations | 9 | 0 | 1 |
| Retained rule findings | 11 | 8 | 17 |
| Same-version automated maintenance scenarios | 0/20 | 2/20 | 1/20 |

Draft v3 includes 3 retained overview findings, 10 retained architecture findings and 20,917 validated internal links. The export contains 297 manifest-verified assets, all 15 sections and 102 inventory records. The HTML, manifest and coverage ledgers served on port 8020 match the exported ZIP byte for byte. A1, A2 and A3 recorded 45, 91 and 95 initial successful Azure responses using `gpt-5-mini`. A4 recorded 91 initial requests using `gpt-5.1`. The report records the later review and repair separately. The final automated regression suite passed 55 tests.

The source-level benchmark revealed unresolved business-rule, exact evidence, and program walkthrough gaps despite the increase in member coverage. None of the five source-ranked critical candidates passed all responsibility checks. Independent semantic accuracy, native IBM i verification and SME approval remain outstanding.
