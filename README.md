# AS400 Documentation CLI

The CLI snapshots an approved IBM i source export, generates technical documentation, and stops at a version-specific SME review gate. The approved output is searchable HTML, JSON, and a ZIP with Doxygen reference pages and Graphviz diagrams. The core handles multiple IBM i domains. CLMAPP is the supplied synthetic benchmark.

## Local POC

Use Python 3.12. Install Doxygen and Graphviz for the complete documentation package. Set `DOXYGEN_PATH` and `GRAPHVIZ_DOT` if they are outside PATH.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:APP_MODE = 'local'
$env:APP_DATA = '.runtime/headless'
.\.venv\Scripts\python.exe -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name 'CLMAPP'
```

To use a local or mapped folder, pass its root in place of the ZIP. The CLI preserves relative member paths and the export manifest in the snapshot. It prints the project and run IDs as soon as the run is registered. Use the project ID with `status` in a second terminal while the run is processing. The original command writes its JSON report to standard output when it reaches a review gate, a terminal state, or its wait limit.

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

## Enable Azure model execution

The four code-first MAF agents call Azure OpenAI directly. In new direct-mode runs, A1 and A2 interpret original source spans, and A4 checks the authored claims against those spans. To enable them locally, copy the settings from `config/.env.example`, set the model endpoint and deployment names, and sign in with Azure CLI or set a local API key. Run `python -m app.cli check-model` before selecting your ZIP. Local deterministic mode remains available for testing. [Azure setup and verification](docs/azure.md#direct-azure-openai)

