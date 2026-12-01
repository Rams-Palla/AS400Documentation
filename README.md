# AS400 Documentation CLI

The CLI snapshots an approved IBM i source export, generates technical documentation, and stops at a version-specific SME review gate. The approved output is searchable HTML, JSON, and a ZIP with Doxygen reference pages and Graphviz diagrams. The core handles multiple IBM i domains. CLMAPP is the supplied synthetic benchmark.

## Local POC

Use Python 3.12. Install Doxygen and Graphviz for the complete documentation package. Set `DOXYGEN_PATH` and `GRAPHVIZ_DOT` if they are outside PATH.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
$env:APP_MODE = 'local'
$env:APP_DATA = '.runtime/headless'
.\.venv\Scripts\python.exe -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name 'CLMAPP'
```

To use a local or mapped folder, pass its root in place of the ZIP. The CLI preserves relative member paths and the export manifest in the snapshot. It reports the project ID, run status, current revision, and artifact keys. Use the project ID in subsequent commands.

```powershell
$project = '<project-id-from-run>'
.\.venv\Scripts\python.exe -m app.cli status $project
.\.venv\Scripts\python.exe -m app.cli export $project draft-v1.zip --draft 1
.\.venv\Scripts\python.exe -m app.cli approve $project --revision 1
.\.venv\Scripts\python.exe -m app.cli publish $project
.\.venv\Scripts\python.exe -m app.cli serve $project --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The viewer serves one selected bundle on loopback. To preview a draft, launch `serve` with `--draft <revision>`. Restart the viewer after publishing a new version to switch the displayed bundle.

## Structured review and refinement

Provide feedback as a JSON file with a `draft_revision` and one or more items. Identify the section, give a comment, and choose `agent` or `engineering`. You can include a claim ID, source path and line, HTML fragment, and attachments relative to the feedback file. Use a required restart phase on engineering items. The CLI returns an ID for each item. [Example packet](samples/clmapp-review.json)

```powershell
.\.venv\Scripts\python.exe -m app.cli feedback $project review.json
.\.venv\Scripts\python.exe -m app.cli rerun $project --automatic --item '<agent-item-id>'
.\.venv\Scripts\python.exe -m app.cli attachment $project review-copy.pdf '<engineering-item-id>'
.\.venv\Scripts\python.exe -m app.cli address $project '<engineering-item-id>' --change-ref '<commit, work item, or review record>'
.\.venv\Scripts\python.exe -m app.cli rerun $project --phase discovery --item '<engineering-item-id>'
```

Engineers can change the versioned [blueprints](blueprints), [IBM i parser](app/discovery.py), or [assembly engine](app/assembly.py), then record the change and regenerate. Open engineering items and fixes without a regenerated draft block approval. A manual rerun can also accept a comment via `--comment`. The run preserves earlier drafts for comparison.

## Validated CLMAPP walkthrough

With the renderers configured, generate a synthetic example that submits inventory feedback, reruns Discovery, approves v2, and publishes the ZIP:

```powershell
.\.venv\Scripts\python.exe -m scripts.headless_demo
$demoProject = (Get-Content samples/execution-results.json -Raw | ConvertFrom-Json).project_id
.\.venv\Scripts\python.exe -m app.cli serve $demoProject
```

- [Generated CLMAPP release ZIP](samples/clmapp-documentation.zip)
- [Structured CLMAPP documentation](samples/clmapp-documentation.json)
- [Validation report](samples/validation.md)
- [Revised architecture](docs/architecture.md)
- [SSH staging and Azure target](docs/azure.md)

## Enable Foundry Hosted Agents

Install `requirements-azure.txt`. For a CLI POC with local state, copy `config/.env.example` to `config/.env`. Keep `APP_MODE=local` and set `AGENT_RUNTIME=foundry`, `FOUNDRY_PROJECT_ENDPOINT`, and `FOUNDRY_AGENT_RELEASE`. Use the project and release where A1–A4 and Rework are already deployed as Hosted Agents. Sign in with `az login --tenant <tenant-id>` using an identity with **Foundry Agent Consumer** access to that project. The deterministic showcase requires only the core requirements and uses zero Azure model calls. [Configuration and deployment](docs/azure.md)

