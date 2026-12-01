# Revised headless CLMAPP validation

The CLI processed the supplied synthetic export from a staged folder. It saved an immutable snapshot, produced draft v1, recorded section-specific review feedback, and selected Discovery for rework. After the CLI approval of v2, the workflow published that exact draft and the localhost viewer loaded it directly. A separate CLI regression ran the original ZIP and covered the engineering handoff, attachment retrieval, stale approval rejection, and publication.

| Check | Result |
|---|---|
| Backend, CLI, and Hosted Agent contract tests | 20 passed |
| Chromium documentation smoke | 15 contents links, citation navigation, Doxygen and three diagrams checked |
| Python quality checks | Passed |
| Terraform provider validation | Passed |
| Source inventory | 102 files |
| Scoped source members with cited analysis | 78 of 78 |
| Dependency-aware analysis groups prepared | 83 |
| Published version | v2 with 15 sections and 1,262 cited data points |
| Unresolved dependency candidates recorded | 21 |
| Published formats | Searchable HTML, Doxygen reference, Graphviz diagrams, JSON and ZIP |
| SSH transfer | Command contract verified with a test double. Staged-folder run verified with real files. |
| Model execution | Deterministic CLMAPP release. Microsoft Agent Server invoked MAF locally with intercepted model responses. |
| Foundry Hosted Agent protocol | Version registration, session creation, invocation and cleanup tested against intercepted Foundry responses. |
| Python dependency audit | No known vulnerabilities reported |

The localhost viewer is read-only. New runs and review decisions are operated from the CLI. Customer SSH and VM/VDI access, live Foundry registration and execution, and integrated Azure Durable Functions and Container Apps Jobs execution require an authorized environment.

[Execution record](execution-results.json) · [Test report](backend-tests.xml) · [Feedback packet](clmapp-review.json) · [Release ZIP](clmapp-documentation.zip)
