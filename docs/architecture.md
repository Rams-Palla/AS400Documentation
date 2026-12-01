# Revised AS400 documentation architecture

This implementation follows the 30 November architecture revision and meeting recommendations. The internal POC prioritizes source-to-HTML generation, with CLI triggering and structured review. The customer target stages an approved export on a VM or VDI before ingestion. Staffing, scheduling, and customer rollout dates in the meeting are planning items.

```mermaid
flowchart LR
    SSH["Approved SSH/SFTP export"] --> Mapped["Read-only mapped VM/VDI folder"]
    ZIP["Local ZIP or folder"] --> CLI["CLI operator / job trigger"]
    Mapped --> CLI
    CLI --> Controller["Local checkpoints or Azure Durable Functions"]
    Controller --> Discovery["Deterministic inventory and dependency groups"]
    Discovery --> A1
    Discovery --> A2
    subgraph Foundry["Microsoft Foundry Hosted Agents in Azure"]
      A1["A1 Program Analyst"] --> A3["A3 Consolidated data points"]
      A2["A2 Data and Integration"] --> A3
      A3 --> A4["A4 Independent evidence review"]
    end
    A4 --> Assembly["Python + Golden Templates + Doxygen + Graphviz"]
    Assembly --> SME["Version-specific SME review"]
    SME -->|Approved| Release["Searchable HTML, JSON and ZIP"]
    SME -->|Structured items| Controller
```

## Source and agents

The CLI reads a local folder, a read-only mapped export folder, or a local ZIP and stores an immutable ZIP snapshot with a digest. Directory paths, manifest entries, member metadata and encodings flow through the same discovery code. Discovery records a source-centered analysis group with resolved direct dependency candidates for each eligible member. With Foundry enabled, A1 and A2 execute concurrently, each processing bounded contexts by member and related dependency. They share the deterministic evidence but apply different prompts and contracts.

A3 receives one bounded, merged application context with A1/A2 findings, evidence, gaps, and SME feedback. It emits structured data points. Validated upstream findings outside the model's selected coverage are carried into the consolidated artifact. A4 independently reviews that artifact. Python assembly applies the 15-section contract and generates traceability, coverage, and navigable output. Doxygen supplies the reference pages and Graphviz renders source-derived diagrams. The retained citation metric validates identifiers and line ranges. Runtime semantics still require SME or IBM i verification.

## Review and ownership

Feedback packets reference a draft revision and can contain multiple anchored items, line-numbered source references, and attachments. Agent items may be routed from the comment or assigned a restart phase by the operator. Engineering items require a change reference and regeneration from the required phase or earlier before approval. The feedback attachments are stored by digest and can be retrieved by an operator. Agents receive the structured text and references. Files stay in the evidence store.

The CLI is the local checkpoint controller. Its Windows/Linux lock limits concurrent local CLI workers per state directory. In Azure, Durable Functions owns workflow state and uses Container Apps Jobs for discovery and rendering. Durable activities invoke A1–A4 and the optional Rework planner through project-scoped Invocations endpoints. Each role is a separately registered Foundry Hosted Agent running MAF in the same versioned container image. Foundry owns agent execution, identity, and isolated sessions. The workflow pins the release for each run and uses a version-specific session per role. Evidence lookup reads the current invocation payload inside the hosted container. The workflow retains the authoritative approvals and versioned artifacts. [Foundry Managed Hosting](https://learn.microsoft.com/azure/foundry/how-to/develop/framework-hosted-agents) · [Hosted sessions](https://learn.microsoft.com/azure/foundry/agents/how-to/manage-hosted-sessions)

The loopback viewer reads one generated bundle for testing and review. The deployment pipeline builds the workflow, processing, and shared Hosted Agent images and registers the five role endpoints in the target Foundry project. Live workflow and hosting validation require an authorized Azure environment.

