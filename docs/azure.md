# Azure model execution and deployment

## Direct Azure OpenAI

The CLI and Durable Functions run the same Microsoft Agent Framework roles, prompts, structured schemas, and evidence lookup tool. In direct mode they call Azure OpenAI Responses v1 on the model resource. The workflow retains deterministic discovery, citation validation, the SME gate, versioned artifacts, and approval before publication. Direct mode removes per-role hosting, routing, and session permissions. Azure model access, network policies, quota, and the selected deployment still apply.

| Required setting | Where to find it |
|---|---|
| `AZURE_OPENAI_ENDPOINT` | Copy the parent resource endpoint from **Azure Portal → as-400-proj → Keys and Endpoint → Foundry** (or copy the OpenAI resource endpoint from the OpenAI tab). Example `https://as-400-proj.services.ai.azure.com`. The client adds `/openai/v1/`; the endpoint can already include that suffix. |
| `AZURE_OPENAI_DEPLOYMENT` | In Foundry **Build → Models**, copy the actual Azure OpenAI deployment name, such as `gpt-5-mini`. Use a deployment that supports the Responses API and structured outputs. |
| Microsoft Entra identity | Sign in with Azure CLI locally. Ask the administrator to grant **Cognitive Services OpenAI User** on the parent model resource **as-400-proj**. The Azure pipeline grants that role to the Durable Functions managed identity in direct mode. No API key is required. |

Use `APP_MODE=local` and `AGENT_RUNTIME=direct` in the ignored `config/.env`. The optional `AZURE_OPENAI_REVIEW_DEPLOYMENT` uses a separate deployment for A4 and otherwise shares the primary deployment. Both deployments can use the same Responses endpoint and resource credential. The client accepts the full `/openai/v1/responses` URL as well. Use network access approved for the resource when it is private. [Azure OpenAI Responses authentication](https://learn.microsoft.com/en-us/rest/api/microsoft-foundry/azureopenai/responses?view=rest-microsoft-foundry-v1#authentication)

Keep `gpt-5-mini` for the program, data, and documentation roles and `gpt-5.1` for evidence review where those deployments are available. Both support structured Responses output and a 400,000-token context window. Source size is handled by member and dependency grouping, section-sized authoring requests, and review batches. For a larger pilot, compare accuracy, unsupported claims, and quota consumption on an SME-labeled sample. Consider an approved deployment such as `gpt-5.2` only if that comparison identifies a reasoning deficit. [Azure model capabilities](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#azure-openai-models)

Claude remains a candidate for the same source-understanding benchmark. Its Foundry Messages API requires a compatible MAF provider and an approved deployment, region, and data-processing boundary. The current verification path uses the configured Azure OpenAI deployments. [MAF Anthropic provider](https://learn.microsoft.com/agent-framework/agents/providers/anthropic) · [Claude hosting options](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/claude-models-hosting-comparison)

For a workstation POC with key authentication enabled on the model resource, set `AZURE_OPENAI_API_KEY` in the local shell using a masked prompt. The CLI uses the key for that shell session. The deployed Azure workflow still uses managed identity.

```powershell
$key = Read-Host 'Azure OpenAI API key' -AsSecureString
$env:AZURE_OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', $key).Password
Remove-Variable key
.\.venv\Scripts\python.exe -m app.cli check-model
```

After the run, clear the shell variable with `Remove-Item Env:AZURE_OPENAI_API_KEY`.

Install Azure CLI separately from the application's Python virtual environment. Its Python package pins different Azure SDK versions. Put the standalone Azure CLI on PATH ahead of any CLI installed in the virtual environment. [Azure CLI for Windows](https://learn.microsoft.com/cli/azure/install-azure-cli-windows)

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
az login --tenant '<tenant ID>'
.\.venv\Scripts\python.exe -m app.cli check-model
.\.venv\Scripts\python.exe -m app.cli run sourcefiles.zip --name 'VALIDATIONRUN-DIRECT' --timeout 7200
$project = '<project ID printed by run>'
.\.venv\Scripts\python.exe -m app.cli status $project
.\.venv\Scripts\python.exe -m app.cli export $project direct-draft-v1.zip --draft 1
.\.venv\Scripts\python.exe -m app.cli approve $project --revision 1
.\.venv\Scripts\python.exe -m app.cli publish $project
.\.venv\Scripts\python.exe -m app.cli serve $project --port 8001
```

Start the ZIP run after `check-model` succeeds for A1–A4 and Rework. This check sends only a built-in fixture, validates structured responses, and requires nonzero token usage for every role. Confirm the new run's source hash, deployment names, positive request counts, and token totals under `quality.model_execution.roles` in `status` and `documentation.json`. Approve only after reviewing the exported draft. Use `status` to select the actual revision after a retry or rework.

The Azure pipeline builds the workflow and processing images and provisions the model deployment with Terraform. Historical Hosted Agent records and exported bundles remain readable. When upgrading an existing Azure environment, review the Terraform plan for removal of obsolete Hosted Agent role assignments and use a direct-capable image for rollback.

## Stage approved source on the operator VM or VDI

Use a scoped read-only account and an independently verified host key. The optional CLI staging command uses the platform OpenSSH client with a pinned known_hosts file. It downloads the specifically approved export directory to a fresh local folder, validates the resulting snapshot limits, and hands off the folder to the job. Use the existing mapped folder directly when the customer already provides a managed transfer route.

```text
python -m app.cli stage --host approved-export-host --user source-reader   --remote /exports/application --destination /mnt/staging/application   --identity /secure/ssh-key --known-hosts /secure/approved-known-hosts
python -m app.cli run /mnt/staging/application --name "IBM i Application"
```

On Windows, pass the corresponding local paths and PowerShell line continuation if needed. SSH keys live on the authorized operator machine under the customer's credential controls. If Key Vault is required, use the customer's approved retrieval procedure to expose the key to that machine. A directory copy uses the OpenSSH SFTP subsystem and standard recursive download behavior. Confirm server permissions, transfer completeness, read-only mount semantics, and path/network policies for each customer deployment. [OpenSSH SFTP](https://man.openbsd.org/sftp) · [OpenSSH host verification](https://man.openbsd.org/ssh_config#StrictHostKeyChecking)

## Headless Azure deployment

Terraform provisions the workflow Function App, processing job, separate artifact and Durable storage, ACR, Azure OpenAI models, and monitoring. The operator VM or VDI and its source mount are supplied by the customer. For private deployment, supply approved subnets, endpoint zones, routing, and egress. Production requires a private-network configuration.

1. Provision the environment-specific Terraform state account and configure the federated Azure DevOps connection and environment approval checks. Grant the deployment identity state access, resource and RBAC provisioning, and ACR push access.
2. Use the approved operator VM's user-assigned identity for `operator_client_id` and `operator_principal_id`. Terraform grants it Blob and Table access to stage runs and retrieve outputs. This identity is a trusted operator, with direct data-plane privileges. Restrict operating-system access to approved operators and SMEs and keep audit records.
3. Register the workflow API with a single-tenant Entra Application ID URI and the application role `Workflow.Invoke` for applications. Assign that role to the operator identity. The Function checks the tenant, audience, caller, and role. It attributes CLI decisions to the authenticated principal.
4. Configure the VM with `APP_MODE=azure`, `AZURE_CLIENT_ID`, `ARTIFACT_ACCOUNT`, `WORKFLOW_URL`, and `WORKFLOW_AUDIENCE` and install `requirements.txt`. Use Terraform outputs for the artifact account and Function URL. The CLI stages source and submits decisions. Durable Functions owns phase execution and the approval gate.
5. Verify model availability and capacity. Terraform grants the workflow managed identity **Cognitive Services OpenAI User** on the model resource.

### Configuration you supply

| Run mode | Values and authentication |
|---|---|
| Deterministic localhost | Use the defaults. Source ZIP or folder and the rendering tools are local inputs. |
| Local CLI with direct Azure models | Set `AGENT_RUNTIME=direct`, `AZURE_OPENAI_ENDPOINT`, and `AZURE_OPENAI_DEPLOYMENT`. Sign in as a user with Cognitive Services OpenAI User on the model resource. |
| Azure operator VM | Set `APP_MODE=azure`, `AZURE_CLIENT_ID`, `ARTIFACT_ACCOUNT`, `WORKFLOW_URL`, and `WORKFLOW_AUDIENCE`. Use the assigned VM managed identity. |

The deployment injects workflow, storage, and model settings into the relevant services. The sample `config/.env.example` contains the workstation direct-runtime values. Azure authentication uses identity tokens and federation. For SSH intake, provide a path to the credential on the operator VM through your approved secret retrieval process. [Microsoft Foundry authentication](https://learn.microsoft.com/azure/foundry/concepts/authentication-authorization-foundry)

Live customer SSH/VDI access, Durable Functions recovery, the Container Apps job handoff, and private networking remain deployment acceptance checks.
