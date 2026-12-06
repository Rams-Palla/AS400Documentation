# AS400 Documentation CLI — Complete Code Explanation

## SYSTEM OVERVIEW

This is an **automated documentation generator for IBM AS/400 (IBM i) mainframe systems**.
You give it old mainframe source code (RPG, COBOL, CL, SQL files) in a ZIP, and it automatically
produces a professional HTML documentation website with diagrams, traceability, and quality metrics.

---

## HOW ALL FILES CONNECT

```
YOU TYPE A COMMAND
        ↓
   app/cli.py          ← Front door. Reads your command.
        ↓
   app/intake.py       ← Validates & snapshots your ZIP/folder
        ↓
   app/workflow.py     ← The engine. Runs 7 phases in order.
        ↓
┌──────────────────────────────────────────────────────┐
│  Phase 1: ingestion  → intake.py validates ZIP       │
│  Phase 2: discovery  → discovery.py reads all code   │
│  Phase 3: analysis   → agents.py runs A1 + A2        │
│  Phase 4: documentation → agents.py runs A3          │
│  Phase 5: evidence   → agents.py runs A4             │
│  Phase 6: assembly   → assembly.py builds HTML+ZIP   │
│  Phase 7: publication → saves final release          │
└──────────────────────────────────────────────────────┘
        ↓
   app/store.py        ← Saves everything (SQLite or Azure)
        ↓
   app/viewer.py       ← Serves the HTML docs in browser
        ↓
   function_app.py     ← Azure cloud version of workflow.py
```

---

## THE COMPLETE FLOW — STEP BY STEP

```
1. You run:  python -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name CLMAPP
2. cli.py → intake.py: ZIP is validated and snapshotted
3. workflow.py creates a Project + Run in store.py (SQLite)
4. Phase INGESTION  — ZIP is opened, file count validated
5. Phase DISCOVERY  — discovery.py reads every source file, extracts facts
6. Phase ANALYSIS   — agents.py runs A1 + A2 in parallel
7. Phase DOCUMENTATION — agents.py runs A3, writes 15 sections
8. Phase EVIDENCE   — agents.py runs A4, validates every claim
9. Phase ASSEMBLY   — assembly.py builds HTML+ZIP bundle → STATUS: awaiting_review
10. You run: python -m app.cli approve <project-id> --revision 1
11. Phase PUBLICATION — approved bundle saved as a release
12. You run: python -m app.cli serve <project-id>
    → Opens http://127.0.0.1:8000 with the full docs
```

---

## KEY CONCEPTS QUICK REFERENCE

| Concept | Meaning |
|---------|---------|
| SHA-256 | Every file and artifact is fingerprinted — if anything changes, we know |
| SQLite | Lightweight local database; swaps to Azure Table Storage in cloud |
| 7 phases | Each phase has a clear input/output contract; failures retry up to 3 times |
| Claim | A documented statement backed by a source line number |
| Gate | A mandatory human review stop — assembly always requires SME approval |
| CCSID | IBM mainframe character encoding (like EBCDIC) |
| Agent lane | `agent` = AI fixes it; `engineering` = human must change code first |
| Deterministic | Pure rule-based, no AI cost, instant results |
| Direct | Azure OpenAI reads actual source code for richer analysis |

---

## FILE 1: `app/config.py` — Settings & Environment

**What it does:** Reads environment variables and configures the whole system before anything else runs.

```python
MODE = os.getenv("APP_MODE", "local")        # "local" or "azure"
AGENT_RUNTIME = os.getenv("AGENT_RUNTIME")   # "deterministic", "direct", "openai", "foundry"
DATA = Path(os.getenv("APP_DATA", ...))      # where to store files
MAX_ARCHIVE = 25 * 1024 * 1024              # 25 MB max ZIP
MAX_EXPANDED = 100 * 1024 * 1024            # 100 MB max unzipped
```

**Key functions:**

- `required(*names)` — checks that required env vars exist, raises error if missing
- `credential()` — picks the right Azure login:
  - On your laptop → `AzureCliCredential` (uses `az login`)
  - In Azure cloud → `ManagedIdentityCredential` (uses the VM's identity)
- `instrument()` — connects to Azure Application Insights for monitoring

**Non-technical:** It's the settings panel. Before the app does anything, it reads this file to know
where to save data, which AI engine to use, and how to connect to Azure.

---

## FILE 2: `app/cli.py` — The Command Line Interface

**What it does:** This is the entry point — every command you type goes through here.

### Available Commands

| Command | What it does |
|---------|-------------|
| `run` | Start a new documentation run from a ZIP or folder |
| `status` | Check current project status |
| `approve` | Approve a draft (requires `--revision`) |
| `publish` | Publish the approved draft as a release |
| `feedback` | Submit structured SME feedback (requires a JSON file) |
| `rerun` | Restart from a phase (`--phase` or `--automatic`) |
| `address` | Mark engineering feedback as fixed (`--change-ref`) |
| `export` | Download the documentation ZIP |
| `serve` | Start the local web viewer |
| `attachment` | Download a feedback attachment |
| `stage` | Transfer source via SSH/SFTP |
| `list` | List all projects |
| `check-model` | Verify Azure OpenAI is working |

### Key Functions

**`main()`** — The real entry point. Routes each command to the right function.

**`start()`** — Handles the `run` command:
1. Calls `snapshot()` from intake.py to validate and copy the ZIP
2. Creates a new project in the store (or reuses existing with `--project`)
3. Calls `add_source()` to store the ZIP
4. Calls `add_run()` to create a new run record
5. Calls `dispatch()` to start processing
6. Calls `wait_run()` to wait for completion

**`local_worker()`** — Uses a file lock (`cli-worker.lock`) so only one terminal can process at a time.
On Windows uses `msvcrt.locking`, on Linux uses `fcntl.flock`.

**`wait_run()`** — Polls every 2 seconds (Azure mode) or calls `local_tick()` in a loop (local mode)
until the run reaches a terminal state or the timeout expires.

**`decision()`** — Handles all human commands (`approve`, `feedback`, `rerun`, `address`, `cancel`, `publish`).
Validates the command, builds a payload, and calls `command()` from workflow.py.

**`show()`** — Prints the full project status as formatted JSON — project ID, name, run status,
phase, artifacts, quality metrics, history.

**Non-technical:** It's the remote control. You press buttons (type commands), it tells the engine
what to do and shows you the result.

---

## FILE 3: `app/intake.py` — Source Snapshot Creator

**What it does:** Takes your ZIP file or folder and creates a safe, locked copy before processing.

### Key Functions

**`snapshot()`**
- If you pass a **folder**: walks all files using `staged_files()`, packages them into a new ZIP in memory
- If you pass a **ZIP file**: reads it directly
- Calls `unpack()` to validate the ZIP is safe
- Returns: `(filename, zip_bytes, origin)` where origin is `"zip"` or `"mapped folder"`

**`staged_files()`** — Safely reads a folder:
- Rejects symlinks and reparse points (Windows junctions)
- Checks file count ≤ 4000 and total size ≤ 100 MB
- Reads each file and verifies it didn't change mid-read (checks `mtime` before and after)
- Yields `(relative_path, file_bytes)` pairs

**`regular()`** — Checks that a file/folder is a real regular file, not a symlink or Windows reparse point.

**Non-technical:** Like a photocopier with a security scanner. It makes a locked, tamper-proof copy
of your source code and rejects anything suspicious (symlinks, encrypted files, oversized archives).

---

## FILE 4: `app/discovery.py` — The IBM i Source Code Parser

**What it does:** The most complex file. Reads every source file and extracts structured facts about the code.

### Constants

**`KINDS` dictionary** — maps file extensions to IBM i types:

| Extension | IBM i Type |
|-----------|-----------|
| `.rpgle` | RPGLE (Modern RPG program) |
| `.pf` | Physical file (database table) |
| `.lf` | Logical file (database view) |
| `.cl` / `.clle` | CL (Control Language script) |
| `.cbl` | COBOL program |
| `.sql` | Db2 SQL script |
| `.dspf` | Display file (screen definition) |
| `.cpy` | Copybook (shared data structures) |

**`PATTERNS`** — 12 regex patterns that find dependencies:

| Pattern | Finds |
|---------|-------|
| `program call` | `CALL`, `CALLP`, `EXTPGM` — one program calling another |
| `copybook` | `/COPY`, `/INCLUDE` — shared code includes |
| `file declaration` | `DCL-F` — file opens |
| `SQL read` | `FROM`, `JOIN` — SQL SELECT statements |
| `SQL insert` | `INSERT INTO` — SQL inserts |
| `SQL update` | `UPDATE ... SET` — SQL updates |
| `SQL delete` | `DELETE FROM` — SQL deletes |
| `logical file base` | `PFILE`, `JFILE` — physical file references |
| `build member` | `SRCMBR`, `MODULE` — build references |

**`SIGNALS`** — 5 regex patterns that detect code characteristics:

| Signal | Detects |
|--------|---------|
| `logic` | IF/WHEN/SELECT/EXEC SQL COMMIT — decision points |
| `batch` | SBMJOB/ADDJOBSCDE — job scheduling |
| `interface` | DCL-PI/DCL-PR/LINKAGE SECTION — program interfaces |
| `configuration` | CHGCURLIB/ADDLIBLE/USRPRF — authority settings |
| `screen` | EXFMT/READC/CF01 — screen interactions |

### Key Functions

**`unpack()`** — Safely opens a ZIP file:
- Checks size ≤ 25 MB, file count ≤ 4000, expanded size ≤ 100 MB
- Rejects: path traversal (`../`), backslashes, colons, symlinks, encrypted files
- Returns a dictionary of `{path: bytes}`

**`manifest()`** — Reads `source_members.csv` or `manifest.csv` files inside the ZIP.
These are IBM i export manifests containing metadata like CCSID, library name, source type.

**`decode()`** — Handles IBM i character encoding (EBCDIC/CCSID):
- Checks filename for encoding hints like `_cp037` or `_ccsid500`
- Checks the manifest for CCSID metadata
- Tries multiple codecs: `utf-8-sig`, `cp1252`, `cp037` (EBCDIC), `cp500`
- Handles fixed-width records (IBM i files often have fixed 80 or 92 character lines)
- Returns `(text_content, codec_used, ccsid)`

**`classify()`** — Determines what type of IBM i member a file is based on file extension,
path location, and manifest metadata.

**`scan()`** — The heart of discovery. For each source file:
1. Classifies it (what type is it?)
2. Decodes it (what encoding?)
3. Extracts "facts" — every meaningful line with category, path, line numbers, statement, and target

For DDS files: extracts record names, key fields, select/omit criteria
For RPG/RPGLE: extracts prototype declarations, program calls, branch rules (IF/WHEN conditions)
For COBOL: extracts WHEN branches and their actions
For Copybooks: extracts PIC/DCL-PR/DCL-DS (data structure definitions)

**`discover()`** — Orchestrates everything:
1. Calls `unpack()` to get all files
2. Calls `manifest()` to get metadata
3. Runs `scan()` on all files **in parallel** (6 threads via `ThreadPoolExecutor`)
4. Builds `by_name` index (member name → list of files with that name)
5. Resolves dependencies — for each fact with a target, finds which file in the export matches:
   - `"export candidate"` = exactly one match found
   - `"ambiguous"` = multiple matches
   - `"unresolved"` = no match (the called program isn't in the export)
6. Detects duplicate files by SHA-256 hash
7. Returns: `{inventory, facts, edges, gaps, analysis_groups, counts, archive_sha256}`

**`analysis_groups()`** — Groups source members for analysis: each primary member (program/file)
with its related members (files it depends on).

**Non-technical:** Like a detective reading every page of old code and writing notes:
"Line 45: this program calls CLMRPT. Line 67: this reads from CLMFILE. Line 89: this is a batch job."
It handles the old IBM character encodings that mainframes use.

---

## FILE 5: `app/store.py` — The Data Storage Layer

**What it does:** Saves and retrieves all data. Has two implementations that share the same interface.

### Helper Functions

**`digest(data)`** — SHA-256 hash of any bytes. Used as a content-addressable key —
if two files have the same hash, they're identical.

**`encode(value)`** — Converts Python objects to compact JSON bytes (no spaces, no ASCII escaping).

**`Conflict` class** — A custom exception for business rule violations
(e.g., "can't approve a run that isn't awaiting review"). Extends `ValueError`.

### `LocalStore` class (for local/laptop use)

- Uses **SQLite** (`projects.db`) for project metadata
  - `PRAGMA journal_mode=WAL` — Write-Ahead Logging for better concurrent access
  - One table: `project(id TEXT PRIMARY KEY, body TEXT)` — stores the entire project as JSON
- Uses **flat files** in `blobs/` folder for binary data (ZIPs, JSON artifacts)
- `edit()` — uses `BEGIN IMMEDIATE` transaction to prevent race conditions
- `put()` — writes files atomically: writes to a temp file first, then renames

### `AzureStore` class (for cloud use)

- Uses **Azure Table Storage** for project metadata (fast key-value lookups)
- Uses **Azure Blob Storage** for binary data
- `edit()` — uses **optimistic concurrency** with ETags: reads the current version,
  tries to update, retries up to 8 times if another process changed it first
- `put()` — ignores `ResourceExistsError` (content-addressable: same hash = same content)

### `get_store()` function

Returns `AzureStore()` if `MODE == "azure"`, otherwise `LocalStore(DATA)`.
Cached with `@lru_cache` so only one instance exists per process.

**Non-technical:** It's the filing cabinet. Locally it's a SQLite database + files on disk.
In Azure it's cloud storage. The code that uses it doesn't need to know which one —
they have the same interface.

---

## FILE 6: `app/workflow.py` — The Workflow Engine

**What it does:** Manages the entire lifecycle of a documentation run through 7 phases.
This is the brain of the system.

### Constants

```python
PHASES = ["ingestion", "discovery", "analysis", "documentation",
          "evidence", "assembly", "publication"]
DEFAULT_GATES = ["assembly"]  # always stop here for human review
MAX_ATTEMPTS = 3              # retry failed phases up to 3 times
```

### Data Structures

**A project contains:**
- `id`, `name`, `description`, `created`, `created_by`
- `source` — the current source ZIP metadata
- `runs` — list of all run attempts
- `releases` — list of published documentation versions

**A run contains:**
- `id`, `status`, `phase` (index into PHASES), `revision`, `attempt`
- `artifacts` — output of each completed phase
- `versions` — history of all phase outputs
- `approvals` — which phases have been approved
- `feedback` — SME feedback text per phase
- `history` — audit log of every event
- `quality` — quality metrics from assembly
- `gates` — which phases require human review

### Run Status Flow

```
queued → running → awaiting_review → awaiting_publication → published
                ↘ failed
                ↘ cancelled
                ↘ dispatch_failed
```

### Key Functions

**`new_project()`** — Creates a new project dict with a UUID.

**`current(project)`** — Returns the last run (the active one).

**`add_source()`** — Stores the ZIP in the blob store, records its SHA-256, updates the project.
Rejects if a run is still active.

**`add_run()`** — Creates a new run record. Validates that no active run exists.
Sets `analysis_input` to `"source-v1"` (direct mode) or `"facts-v1"` (deterministic mode).

**`start_step()`** — Transitions a run from `"queued"` to `"running"`.
Records the phase start in history. Returns a task dict: `{project_id, run_id, phase, revision, attempt}`.

**`execute(store, task, agent=None)`** — Runs one phase:

| Phase | What it does |
|-------|-------------|
| `ingestion` | Validates the ZIP, counts files |
| `discovery` | Calls `discover()` from discovery.py |
| `analysis` | Calls `run_agent("A1")` and `run_agent("A2")` |
| `documentation` | Calls `run_agent("A3")` |
| `evidence` | Calls `run_agent("A4")` |
| `assembly` | Calls `assemble()` + `package()`, stores the ZIP bundle |
| `publication` | Copies the approved bundle to a permanent release key |

**`commit(store, task, output=None, error=None)`** — Saves the phase result:
- On error: increments attempt count, sets status to `"queued"` (retry) or `"failed"` (max attempts)
- On success: saves the artifact, advances phase or sets `"awaiting_review"`
- If `publication`: adds to `releases`, sets status to `"published"`

**`command()`** — Handles human decisions:

| Action | What it does |
|--------|-------------|
| `record_feedback` | Stores structured SME feedback on the run |
| `address_feedback` | Marks engineering feedback as addressed with a change reference |
| `cancel` | Cancels the run |
| `approve` | Approves the current phase, advances to next phase |
| `publish` | Triggers the publication phase |
| `retry` | Increments revision, resets attempt count after a failure |
| `rerun` | Rolls back to a previous phase, clears artifacts, increments revision |

**`local_tick()`** — The local processing loop:
- Finds queued runs
- Calls `start_step()` to begin a phase
- For `analysis` phase: runs A1 and A2 in parallel using `ThreadPoolExecutor`
- Calls `execute()` to run the phase
- Calls `commit()` to save the result
- On error: exponential backoff (`2^attempt / 4` seconds, max 2 seconds)

**Non-technical:** It's the assembly line manager. It knows which step comes next, handles errors
with retries, stops the line when a human needs to check the work, and keeps a complete audit trail.

---

## FILE 7: `app/agents.py` — The AI Analysis Engine

**What it does:** Runs 4 AI agents that interpret discovered facts and write documentation claims.

### The 4 Agents

| Agent | Role | Sections it covers |
|-------|------|--------------------|
| A1 | Analyzes programs, logic, batch jobs | programs, rules, batch, security |
| A2 | Analyzes data structures, SQL, dependencies | structures, database, interfaces, screens, dependencies |
| A3 | Authors the full documentation | All 15 sections |
| A4 | Reviews/validates claims against source evidence | quality, traceability |

### Data Models (Pydantic)

**`Claim`** — a single documentation statement:
```python
section: str         # which of the 15 sections (e.g., "programs", "database")
text: str            # the actual statement
evidence: list[str]  # list of fact IDs that support this claim
```

**`SourceClaim`** — same as Claim but with `certainty`: `"observed"`, `"inferred"`, or `"unresolved"`

**`Dependency`** — a program-to-program or program-to-file dependency:
```python
target: str           # what is being called/referenced
category: str         # "program call", "SQL read", etc.
target_path: str      # path in the export if found
certainty: str        # "observed", "inferred", "unresolved"
evidence: list[str]   # source span IDs
```

**`ReviewIssue`** — a problem found by A4:
```python
claim_id: str    # which claim has the problem
severity: str    # "blocking" (removes the claim) or "review" (flags it)
reason: str      # explanation
```

**`AgentContext`** — what gets sent to each agent:
```python
evidence: list[dict]   # the facts/source spans to analyze
claims: list[dict]     # existing claims (for A3 and A4)
feedback: str          # SME feedback text
sections: list[str]    # which sections to produce
scope: str             # which file/area this batch covers
```

### Key Functions

**`blueprint(agent_id)`** — Loads an agent's instructions from the `blueprints/` folder:
- `persona.json` — agent's role, sections, version, allowed tools
- `task.md` — detailed task instructions
- `rules.md` — rules all agents must follow
- `ibmi/skills.md` — IBM i domain knowledge
- `tools.json` — available tool definitions

**`local_analysis()`** — Deterministic mode (no AI). Converts facts directly into claims using rules:
- A1: takes `logic`, `batch`, `program`, `configuration` facts → creates claims
- A2: takes `structure`, `database`, `SQL*`, `screen`, `program call` facts → creates claims
- If SME feedback provided: sorts claims to prioritize mentioned members and topics

**`local_author()`** — Combines A1 and A2 outputs into a draft:
- Deduplicates claims
- Adds inventory claims for every source member
- Adds risk claims for unresolved dependencies

**`local_review()`** — Validates claims without AI:
- Checks every claim has valid evidence IDs
- Checks that `rules`/`batch`/`screens` claims have appropriate evidence types
- Reports sections with no claims as gaps

**`remote_analysis()`** — Azure OpenAI direct mode:
- Rate limiting: calculates token estimate, sleeps to stay under `FOUNDRY_TPM_PER_LANE` tokens/minute
- Caching: fingerprints each batch, skips if already cached
- Retry on structured output failure: if A2 returns invalid JSON, splits the batch in half and retries
- Validates output: only keeps claims whose evidence IDs are in the input batch
- Tracks token usage and estimates cost

**`run_agent()`** — Main entry point for running any agent:
1. Loads the agent's blueprint
2. Picks the runtime: `direct`, `openai`, or deterministic
3. Builds contexts using `contexts_for()`
4. Runs the agent
5. Validates output: filters claims to only those in the agent's assigned sections
6. Assigns IDs: `A1-00001`, `A1-00002`, etc.
7. Records metrics: duration, token counts, cost

**`contexts_for()`** — Prepares input batches for each agent:
- A1/A2 (deterministic): groups facts by `analysis_groups`
- A1/A2 (direct): groups actual source code spans by file
- A3: creates a consolidated context from A1+A2 outputs
- A4: batches claims with their evidence for review

**Non-technical:** A1 and A2 are two analysts reading the code from different angles.
A3 is the technical writer who turns their notes into documentation.
A4 is the quality reviewer who checks every statement is backed by actual source code lines.

---

## FILE 8: `app/assembly.py` — The Documentation Builder

**What it does:** Takes all AI-generated claims and builds the final HTML documentation package.

### The `assemble()` function

Combines everything into a structured document:
1. Filters out claims blocked by A4 review issues (severity = `"blocking"`)
2. Validates every claim's evidence: checks that referenced fact IDs exist and line numbers
   are within the file's actual line count
3. Builds `traces` — traceability records linking each claim to its source file + line numbers + SHA-256
4. Calculates quality metrics:
   - `coverage_percent` — what % of scoped source members have at least one analyzed claim
   - `verified_citations_percent` — 100% if any claims exist (all citations are validated)
   - `quality_score` — what % of candidate claims survived citation and review checks
5. Builds 15 documentation sections, each with status `"available"` or `"insufficient evidence"`

### The `package()` function

Creates the final ZIP bundle:
1. **Graphviz diagrams**: for `architecture`, `database`, `batch` sections:
   - Calls `dot_source()` to generate `.dot` graph definition
   - Runs `dot -Tsvg` to render SVG diagrams
2. **Doxygen reference**: if Doxygen is installed:
   - Creates markdown pages for each section
   - Writes a `Doxyfile` configuration
   - Runs `doxygen Doxyfile` to generate HTML reference pages
3. **HTML page**: calls `render_page()` to build the main `index.html`
4. **Section JSONs**: saves each section as `sections/{id}.json`
5. **Full JSON**: saves `documentation.json` with everything
6. Packages all assets into a ZIP with deflate compression

### The `render_page()` function

Builds the searchable HTML page:
- Left navigation sidebar with links to all 15 sections
- Table of contents
- Each section with its claims, evidence links, and diagrams
- Special rendering for `inventory` (table), `dependencies` (table),
  `traceability` (table), `quality` (metrics table), `risks` (gap list)
- JavaScript search box that filters all items in real-time
- Every claim links back to its source evidence (file + line range)

### The `dot_source()` function

Generates Graphviz `.dot` files for dependency diagrams:
- `architecture` section: shows program-to-program calls
- `database` section: shows logical file → physical file relationships
- `batch` section: shows CL job → program calls
- Limits to 85 edges to keep diagrams readable

### CSS and JavaScript (inline in the file)

- `STYLE` — the complete CSS for the documentation website (responsive, clean design)
- `JS` — the search functionality (filters all `[data-search]` elements in real-time)

**Non-technical:** Like a publishing house. Takes all the research notes and turns them into
a polished, searchable website with architecture diagrams and a Doxygen reference manual.

---

## FILE 9: `app/source_evidence.py` — Source Span Resolver

**What it does:** When running in `direct` mode (Azure OpenAI reads actual source code),
this provides bounded, read-only access to the original source files.

### The `SourceEvidence` class

**`__init__()`:**
- Verifies the archive SHA-256 matches the discovery fingerprint (tamper detection)
- Unpacks the archive
- Builds indexes: `paths` (path → inventory row), `ids` (SHA-256 prefix → path),
  `members` (member name → paths)

**`_spans(path)`** — Breaks a source file into overlapping spans for AI consumption:
- Decodes the file (handles EBCDIC/CCSID)
- Groups lines into spans of max 12 lines or 1600 bytes
- Each span gets a unique ID: `S{file_hash_prefix}-{span_number}`
- Very long lines are split into column-based spans
- Returns a tuple of span records (cached with `@lru_cache`)

**`resolve(key)`** — Given an evidence ID like `S3f2a1b...-5`, finds the actual source span.
Used by assembly.py to validate that AI-generated evidence IDs are real.

**`read(member, line)`** — Given a member name and line number, returns the source span
containing that line. Used by the `read_source` tool that AI agents can call.

**`index()`** — Returns all paths that have content (non-empty files).

**Non-technical:** It's the library card catalog for source code. When the AI says
"I found this in file X at line 45", this module verifies that's a real location
and retrieves the actual code.

---

## FILE 10: `app/direct.py` — Azure OpenAI Connection

**What it does:** Connects to Azure OpenAI using the Responses API (MAF — Multi-Agent Framework).

### Constants

```python
ROLES = ("A1", "A2", "A3", "A4")   # approved agent roles
RUNTIME = "Azure OpenAI Responses API (MAF)"
SCOPE = "https://cognitiveservices.azure.com/.default"
```

### The `direct_settings()` function

Reads and validates Azure OpenAI configuration:
- `AZURE_OPENAI_ENDPOINT` — must be HTTPS, must end in `.openai.azure.com` or `.services.ai.azure.com`
- `AZURE_OPENAI_DEPLOYMENT` — the primary model deployment name
- `AZURE_OPENAI_REVIEW_DEPLOYMENT` — optional separate deployment for A4

### The `DirectAgent` class

An async context manager that manages a connection to Azure OpenAI:
- `__aenter__()` — authenticates (API key locally, Azure identity in cloud), creates the OpenAI client
- `__aexit__()` — cleans up the connection
- `invoke(payload, sources=None)` — sends a request to the agent via `run_role()`,
  handles errors and returns an `InvocationResult`

### The `check_model()` function

Verifies all 4 agents work with a live test:
- Creates a tiny synthetic RPGLE file with one IF statement
- Runs all 4 agents against it
- Returns token counts and model names for each role
- Used by the `check-model` CLI command

**Non-technical:** It's the phone line to Azure OpenAI. It handles authentication,
connection management, and error handling when talking to the AI models.

---

## FILE 11: `app/agent_runner.py` — MAF Agent Execution

**What it does:** Runs individual AI agent invocations using the agent_framework library.

### The `make_agent()` function

Creates an agent with its tools:
- `lookup_evidence` tool — lets the AI look up a specific evidence record by ID
- `read_source` tool — lets the AI read actual source code by member name and line number
  (limited to 4 reads per invocation to control costs)
- For feedback routing: uses A3 with a special `rework.md` task

### The `run_role()` function

Executes one agent invocation:
1. Validates the input payload
2. Creates the agent with `make_agent()`
3. Runs the agent with a 140-second timeout
4. If the response fails Pydantic validation: retries once with a more explicit prompt
5. If it fails again: raises `OutputValidationFailed`
6. Returns an `InvocationResult` with the data, token counts, and any source reads

**Non-technical:** It's the actual phone call to the AI. It sends the question, waits for the answer,
validates the answer is in the right format, and retries once if not.

---

## FILE 12: `app/review.py` — SME Feedback Handler

**What it does:** Manages structured feedback from Subject Matter Experts.

### Data Models

**`FeedbackItem`** — one piece of feedback:
```python
section: str        # which documentation section (must be a valid section ID)
comment: str        # the feedback text (1-600 characters)
lane: str           # "agent" (AI can fix) or "engineering" (human must fix)
claim_id: str       # optional: which specific claim
source_path: str    # optional: which source file
source_line: int    # optional: which line number
anchor: str         # optional: HTML fragment like "#rules"
phase: str          # required for engineering: which phase to restart from
```

**`FeedbackPacket`** — a collection of feedback items targeting a specific draft revision:
```python
draft_revision: int          # which draft this feedback targets
items: list[FeedbackItem]    # 1-20 feedback items
```

### Key Functions

**`read_packet()`** — Reads a feedback JSON file:
- Validates all references against the actual document (claim IDs, source paths, line numbers)
- Uploads attachments to the store
- Returns a validated feedback record with generated IDs

**`feedback_item()`** — Looks up a specific feedback item by ID across all feedback packets.

**`feedback_text()`** — Converts feedback items to a text string for the AI agents.

**`approval_ready()`** — Checks that all engineering feedback has been addressed AND
a new draft was generated after the fix before allowing approval.

### Two Feedback Lanes

| Lane | Who fixes it | How |
|------|-------------|-----|
| `agent` | AI automatically | Run `rerun --automatic --item <id>` |
| `engineering` | Human must change code/config | Run `address --change-ref`, then `rerun --phase` |

**Non-technical:** It's the review form system. SMEs fill out structured feedback,
and the system tracks whether each issue was properly fixed before sign-off.

---

## FILE 13: `app/rework.py` — Automatic Phase Recommender

**What it does:** When an SME submits feedback for automatic rework, this figures out
which phase to restart from.

### How it works

Uses keyword matching (`SIGNALS` dictionary) to detect what the feedback is about:

| Keywords in feedback | Restart phase |
|---------------------|--------------|
| "inventory", "encoding", "CCSID", "manifest" | `discovery` |
| "business rules", "call chain", "data flow" | `analysis` |
| "rewrite", "missing section", "executive summary" | `documentation` |
| "citation", "traceability", "unsupported claims" | `evidence` |
| "html", "doxygen", "broken links", "zip package" | `assembly` |

If keywords don't match, falls back to Azure OpenAI (A3 agent) to interpret the feedback.

### Key Functions

**`explicit_phases()`** — Checks if the feedback explicitly says "rerun from discovery" etc.

**`local_plan()`** — Rule-based phase selection using keyword matching.

**`direct_plan()`** — AI-based phase selection using A3 agent when rules don't match.

**`recommend()`** — Main entry point. Returns the phase + reason for the restart.

**Non-technical:** Like a smart triage nurse — reads the complaint and decides
which department needs to handle it.

---

## FILE 14: `app/viewer.py` — The Local Web Server

**What it does:** Serves the documentation ZIP as a local website.

### The `serve_bundle()` function

1. Reads the ZIP into memory, extracts all files into a dictionary
2. Starts a Python `ThreadingHTTPServer` on `127.0.0.1:{port}`
3. Serves files by URL path (e.g., `/index.html`, `/sections/programs.json`)
4. Returns 404 for unknown paths
5. Sets security headers on every response:
   - `Content-Security-Policy` — prevents XSS attacks
   - `X-Content-Type-Options: nosniff` — prevents MIME sniffing
   - `Cache-Control: no-store` — prevents caching of sensitive docs

**Non-technical:** It's a mini web server built into the tool. Run `serve`,
open your browser, and read the docs at http://127.0.0.1:8000.

---

## FILE 15: `app/integrations.py` — Azure Workflow Connector

**What it does:** Sends HTTP requests to the Azure Durable Functions workflow in cloud mode.

### Key Functions

**`workload_identity()`** — Gets the Azure credential (cached).

**`bearer(scope)`** — Gets a Bearer token for the given Azure scope.

**`workflow_request(operation, payload)`** — Posts to the Azure Functions endpoint:
- `operation = "start"` → starts a new documentation run
- `operation = "command"` → sends a human decision (approve, rerun, etc.)
- Uses `WORKFLOW_URL` and `WORKFLOW_AUDIENCE` environment variables
- 25-second timeout

**Non-technical:** It's the messenger between the CLI on your laptop and the
Azure cloud workflow running in the background.

---

## FILE 16: `app/telemetry.py` — Metrics & Monitoring

**What it does:** Records metrics to Azure Application Insights via OpenTelemetry.

### The `record()` function

```python
record("discovery.files", len(result["inventory"]))
record("documentation.coverage", quality["coverage_percent"], unit="%")
record("agent.model_runs", 1, {"agent": agent_id}, kind="counter")
record("workflow.phase_duration", output["duration_ms"], {"phase": phase}, unit="ms")
```

- Only records if `APPLICATIONINSIGHTS_CONNECTION_STRING` is set
- Supports `histogram` (default) and `counter` kinds
- All metrics are prefixed with `as400.`

**Non-technical:** It's the dashboard feed. Every important event (phase completed,
agent ran, coverage calculated) gets recorded so you can monitor the system in Azure.

---

## FILE 17: `app/stage.py` — SSH/SFTP Source Transfer

**What it does:** Transfers source code from a remote IBM i system via SFTP.

### The `stage()` function

1. Validates the SSH hostname, username, port, and remote path
2. Verifies the SSH identity file and known_hosts file exist
3. Creates a temporary workspace directory
4. Runs `sftp` with strict security settings:
   - `StrictHostKeyChecking=yes` — rejects unknown hosts
   - `IdentitiesOnly=yes` — only uses the specified key
   - `BatchMode=yes` — no interactive prompts
   - `ClearAllForwardings=yes` — no port forwarding
5. Calls `snapshot()` to validate the downloaded files
6. Moves the result to the destination directory

**Non-technical:** It's the secure file transfer tool. It downloads source code from
the IBM i mainframe to your local machine using SSH, with strict security controls.

---

## FILE 18: `function_app.py` — Azure Durable Functions (Cloud Workflow)

**What it does:** The cloud version of the workflow engine. Runs on Azure Functions
using Durable Functions for long-running orchestration.

### Architecture

```
HTTP POST /api/control/start
        ↓
control() function
        ↓
documentation_orchestrator() ← Durable orchestrator (long-running)
        ↓
┌─────────────────────────────────────────────────────┐
│  next_task()       ← checks what phase to run next  │
│  perform_phase()   ← runs a single phase             │
│  launch_processor()← starts a container job (heavy) │
│  probe_processor() ← polls the container job        │
│  record_phase()    ← saves the phase result         │
│  apply_decision()  ← applies a human command        │
└─────────────────────────────────────────────────────┘
```

### Key Functions

**`control()`** — HTTP endpoint that receives CLI commands:
- `POST /api/control/start` → starts a new orchestration
- `POST /api/control/command` → sends a decision event to a running orchestration
- Validates the caller's identity with `workflow_principal()`

**`documentation_orchestrator()`** — The Durable orchestrator:
- Runs in a loop, processing one phase at a time
- Can receive `portal_decision` events at any time (approve, rerun, etc.)
- For heavy phases (analysis, documentation, evidence): launches a container job
  via `launch_processor()` and polls it every 10 seconds
- For light phases: runs them directly as activities
- For `analysis`: runs A1 and A2 in parallel using `context.task_all()`
- Waits up to 23 minutes for a container job before timing out
- Waits up to 12 hours at a review gate before timing out

**`next_task()`** — Checks the store to see what phase to run next.

**`perform_phase()`** — Runs a single phase by calling `execute()` from workflow.py.

**`launch_processor()`** — Starts an Azure Container Job for heavy AI phases.

**`probe_processor()`** — Polls the container job for completion.

**`record_phase()`** — Saves the phase result by calling `commit()` from workflow.py.

**`apply_decision()`** — Applies a human command by calling `command()` from workflow.py.

**Non-technical:** This is the cloud version of the workflow engine. Instead of running
everything in one Python process, it uses Azure's serverless infrastructure to run
each phase as a separate job, handle failures, and wait for human decisions.

---

## FILE 19: `scripts/headless_demo.py` — The Automated Demo Script

**What it does:** Runs the full end-to-end demo automatically without any human interaction.

### What it does step by step

1. Runs `cli run` on `AS400_CLMAPP_Synthetic_Source.zip`
2. Asserts the run reaches `awaiting_review`
3. Writes a feedback JSON file targeting the `inventory` section
4. Runs `cli feedback` to submit the feedback
5. Runs `cli rerun --automatic --item <id>` to trigger automatic rework
6. Asserts the revision incremented to 2 and discovery was rerun
7. Runs `cli approve --revision 2`
8. Runs `cli publish`
9. Reads the published ZIP and verifies it has 15 sections
10. Saves outputs to `samples/`:
    - `clmapp-documentation.zip` — the full documentation bundle
    - `clmapp-documentation.json` — the structured JSON
    - `execution-results.json` — project ID, run ID, quality metrics, history

**Non-technical:** It's the "press one button and see the whole system work" demo script.
It exercises every feature: run, feedback, automatic rework, approval, and publication.

---

## FILE 20: `blueprints/` folder — Agent Instructions

**What it does:** Contains the "brain" instructions for each AI agent.

### Structure

```
blueprints/
├── agents/
│   ├── A1/
│   │   ├── persona.json   ← A1's role, sections, version, allowed tools
│   │   └── task.md        ← detailed instructions for A1
│   ├── A2/
│   │   ├── persona.json
│   │   └── task.md
│   ├── A3/
│   │   ├── persona.json
│   │   ├── task.md
│   │   └── rework.md      ← special instructions for feedback routing
│   └── A4/
│       ├── persona.json
│       └── task.md
├── golden/
│   ├── sections.json      ← the 15 documentation section definitions
│   ├── schema.json        ← JSON schema for the documentation output
│   └── *.md               ← template descriptions for each section
├── ibmi/
│   ├── patterns.json      ← v2.1 modernization candidate patterns
│   └── skills.md          ← IBM i domain knowledge for all agents
├── lifecycle.json         ← schema versioning
├── rules.md               ← rules all agents must follow
└── tools.json             ← available tool definitions
```

### The 15 Documentation Sections

| Section ID | Title |
|-----------|-------|
| `overview` | Executive Overview |
| `architecture` | System Architecture |
| `programs` | Program Inventory |
| `rules` | Business Rules |
| `database` | Database Design |
| `structures` | Data Structures |
| `batch` | Batch Processing |
| `interfaces` | External Interfaces |
| `screens` | Screen Definitions |
| `dependencies` | Dependencies |
| `security` | Security & Authority |
| `risks` | Risks & Gaps |
| `inventory` | Source Inventory |
| `traceability` | Traceability |
| `quality` | Quality Metrics |

**Non-technical:** Like a job description and training manual for each AI agent.
The agents read these files to know what they're supposed to do and how to do it.

---

## INFRASTRUCTURE FILES

### `infra/` — Terraform Infrastructure as Code

| File | Purpose |
|------|---------|
| `core.tf` | Storage accounts, Function App, Container Registry |
| `services.tf` | Azure Container Jobs for heavy AI processing |
| `network.tf` | VNet, private endpoints, DNS zones |
| `monitor.tf` | Application Insights, Log Analytics |
| `variables.tf` | Input variables (resource group, location, etc.) |
| `outputs.tf` | Output values (URLs, account names) |
| `versions.tf` | Terraform and provider version constraints |

### `docker/` — Container Images

| File | Purpose |
|------|---------|
| `processing.Dockerfile` | Container for running AI phases (has Doxygen + Graphviz) |
| `workflow.Dockerfile` | Container for the Azure Functions workflow host |

### `azure-pipelines.yml` — CI/CD Pipeline

Defines the Azure DevOps pipeline that:
- Runs tests
- Builds Docker images
- Deploys to Azure

---

## SAMPLE FILES

| File | Purpose |
|------|---------|
| `samples/AS400_CLMAPP_Synthetic_Source.zip` | Synthetic benchmark source code |
| `samples/clmapp-review.json` | Example feedback packet |
| `samples/clmapp-documentation.zip` | Pre-generated documentation bundle |
| `samples/clmapp-documentation.json` | Pre-generated structured JSON |
| `samples/execution-results.json` | Demo run results |
| `samples/validation.md` | Validation report |

---

## COMMON QUESTIONS & ANSWERS FOR YOUR DEMO

**Q: What happens if a phase fails?**
A: It retries automatically up to 3 times with exponential backoff. After 3 failures,
the run status becomes `"failed"` and you can use `retry` to start a new revision.

**Q: Can two people run this at the same time?**
A: Locally, no — the `cli-worker.lock` file prevents it. In Azure, yes — the Durable
Functions orchestrator handles concurrent runs for different projects.

**Q: How does the system know if a claim is valid?**
A: Every claim must reference at least one evidence ID. The assembly phase checks that
every evidence ID exists in the discovery output and that the line numbers are within
the actual file's line count. A4 also reviews claims for evidence type mismatches.

**Q: What is a "revision"?**
A: Every time you rerun from a phase, the revision number increments. This lets you
compare draft v1 vs draft v2 and keeps a full history of all attempts.

**Q: What's the difference between deterministic and direct mode?**
A: Deterministic uses pure regex/rule-based analysis — instant, no AI cost, good for testing.
Direct mode sends the actual source code to Azure OpenAI for semantic understanding —
slower and costs tokens, but produces richer, more accurate documentation.

**Q: How does traceability work?**
A: Every claim in the documentation links back to the exact source file and line numbers
that support it. The traceability section shows a table of all claim-to-evidence mappings,
and each evidence record includes the SHA-256 hash of the source file for integrity.

**Q: What is CCSID and why does it matter?**
A: CCSID (Coded Character Set Identifier) is IBM's character encoding system for mainframes.
IBM i uses EBCDIC encoding (e.g., CCSID 37 or 500) instead of ASCII/UTF-8. The discovery
module automatically detects and converts these encodings so the source code can be read.

**Q: What happens at the review gate?**
A: After the assembly phase completes, the run stops at `awaiting_review`. A human must
inspect the documentation and either approve it (moving to publication) or submit feedback
and request a rerun. This ensures no documentation is published without human sign-off.
