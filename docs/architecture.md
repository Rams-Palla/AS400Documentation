# Revised AS400 documentation architecture

This implementation follows `AS400_Architecture_AI_First_Revision.pptx` and `Change in approach.docx`. The CLI POC generates source-backed HTML and supports structured review. The customer target stages an approved export on a VM or VDI before ingestion.

```mermaid
flowchart LR
    SSH["Approved SSH/SFTP export"] --> Mapped["Read-only mapped VM/VDI folder"]
    ZIP["Local ZIP or folder"] --> CLI["CLI operator / job trigger"]
    Mapped --> CLI
    CLI --> Controller["Local checkpoints or Azure Durable Functions"]
    Controller --> Discovery["Deterministic source inventory and preservation"]
    Discovery --> A1
    Discovery --> A2
    subgraph Roles["Microsoft Agent Framework roles"]
      A1["A1 Program Analyst"] --> A3["A3 Consolidated data points"]
      A2["A2 Data and Integration"] --> A3
      A3 --> A4["A4 Independent evidence review"]
    end
    Roles --> Model["Azure OpenAI Responses API"]
    A4 --> Assembly["Python + Golden Templates + Doxygen + Graphviz"]
    Assembly --> SME["Version-specific SME review"]
    SME -->|Approved| Release["Searchable HTML, JSON and ZIP"]
    SME -->|Structured items| Controller
```

## Source and agents

The CLI stores an immutable ZIP snapshot with a digest. Discovery indexes paths, manifest metadata, member encodings, line counts and hashes. A1 and A2 run concurrently and receive bounded original source spans, including members with no parser matches. Parser facts and related paths are supplementary hints. A1 focuses on program behavior, while A2 also examines DDS and discovers dependencies. A1, A2 and A4 can read a limited number of related spans by an exact export path or a unique member name.

A3 receives the assigned Golden Template and its illustrative sample for each section. It groups program descriptions and rules by business capability, consolidates related findings, and preserves observed, inferred and unresolved certainty. A4 compares draft claims with cited source spans. Python checks member hashes and ranges, excludes blocking claims, validates local links, and publishes cited source excerpts alongside the manual. The record catalog extracts explicit DDS and SQL declarations. Graphviz and the relationship tables consolidate reviewed dependencies and uniquely resolved declared references. Doxygen and HTML render the same 15-section contract. Runtime bindings and unknown record attributes remain gaps for SME review.

The interactive CLI calls the same local or Durable workflow actions as the separate commands. A revision-specific review gate precedes publication. Section rework uses an earlier authored artifact as its base, runs A3 for the selected section, and carries forward A4 findings for untouched claims when a prior review is available. Assembly and publication always operate on the complete revised document.

## Manager review coverage

| Requirements | Implementation and validation |
| --- | --- |
| IMP-01–08 | A1 identifies functional units and capability names. A3 writes named, evidence-linked paragraphs and rules. The HTML indexes features and links rule groups, technical units, and cited source lines. The simulated Responses integration exercises this navigation and section rework. |
| IMP-09–13 | The record catalog extracts DDS and SQL declarations. The graph consolidates evidence for directed relationships on unique nodes and retains cyclic and multi-hop connections. Tests cover same-name members across libraries and distinct SQL tables in one member. |
| IMP-14 | The SVG and accompanying relationship table use the consolidated graph. Visual comparison with the manager's referenced example requires that example. |
| IMP-15–18 | A3 uses the 15 versioned content contracts and illustrative examples, with an independently reviewed revision path for an individual authored section. The contracts are ready for SME review. |
| IMP-19–20 | The published HTML supports searching for features and fields, navigation to source excerpts, and inspection of section gaps, coverage, and validated links. |

For the same `sourcefiles.zip` digest as the earlier direct draft, the refreshed full local run published 15 sections with 62 record layouts, 334 field declarations, and 12,161 checked links. The earlier draft did not have structured functional indexes, record catalogs or consolidated relationship views. The refreshed local run verifies structural changes and the approval flow. Live model validation returned HTTP 401, so semantic comparison of two live runs remains pending.

New direct-mode runs use source-first analysis. Existing runs retain their original analysis input and can complete review or publication without recomputing earlier artifacts. Deterministic mode remains available for offline tests.

## Review and ownership

Feedback packets reference a draft revision and can contain multiple anchored items, line-numbered source references, and attachments. Agent items may be routed from the comment or assigned a restart phase by the operator. Engineering items require a change reference and regeneration from the required phase or earlier before approval. The feedback attachments are stored by digest and can be retrieved by an operator. Agents receive the structured text and references. Files stay in the evidence store.

The CLI is the local checkpoint controller. Its Windows/Linux lock limits concurrent local CLI workers per state directory. In Azure, Durable Functions owns workflow state and uses Container Apps Jobs for discovery and rendering. The workflow worker runs A1–A4 and sends structured inference requests directly to Azure OpenAI Responses with Entra authentication. Evidence lookup reads the current invocation payload. Workflow rules route clear feedback and can ask A3 to interpret ambiguous comments. Each workflow pins its runtime and model configuration and retains authoritative approvals and versioned artifacts. [Azure OpenAI Responses API](https://learn.microsoft.com/azure/foundry/openai/how-to/responses)

The loopback viewer reads one generated bundle for testing and review. The deployment pipeline builds the workflow and processing images. Live inference and Azure workflow validation require an authorized Azure environment.

