# SSH staging and provisional Azure target

## Stage approved source on the operator VM or VDI

Use a scoped read-only account and an independently verified host key. The optional CLI staging command uses the platform OpenSSH client with a pinned known_hosts file. It downloads the specifically approved export directory to a fresh local folder, validates the resulting snapshot limits, and hands off the folder to the job. Use the existing mapped folder directly when the customer already provides a managed transfer route.

```text
python -m app.cli stage --host approved-export-host --user source-reader   --remote /exports/application --destination /mnt/staging/application   --identity /secure/ssh-key --known-hosts /secure/approved-known-hosts
python -m app.cli run /mnt/staging/application --name "IBM i Application"
```

On Windows, pass the corresponding local paths and PowerShell line continuation if needed. SSH keys live on the authorized operator machine under the customer's credential controls. If Key Vault is required, use the customer's approved retrieval procedure to expose the key to that machine. A directory copy uses the OpenSSH SFTP subsystem and standard recursive download behavior. Confirm server permissions, transfer completeness, read-only mount semantics, and path/network policies for each customer deployment. [OpenSSH SFTP](https://man.openbsd.org/sftp) · [OpenSSH host verification](https://man.openbsd.org/ssh_config#StrictHostKeyChecking)

## Headless Azure deployment

Terraform provisions the workflow Function App, processing job, separate artifact and Durable storage, ACR, Foundry, and monitoring. The operator VM/VDI and its source mount are supplied by the customer. For a private deployment, supply the approved subnets, endpoint zones, routing, and egress. Production requires a private-network configuration. Verify that the Foundry project and region support Hosted Agents and the selected registry network policy. [Hosted agent deployment requirements](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent)

1. Provision the environment-specific Terraform state account and configure the federated Azure DevOps connection and environment approval checks. Grant the deployment identity state access, resource and RBAC provisioning, and ACR push access.
2. Use the approved operator VM's user-assigned identity for `operator_client_id` and `operator_principal_id`. Terraform grants it Blob and Table access to stage runs and retrieve outputs. This identity is a trusted operator, with direct data-plane privileges. Restrict operating-system access to approved operators and SMEs and keep audit records.
3. Register the workflow API with a single-tenant Entra Application ID URI and the application role `Workflow.Invoke` for applications. Assign that role to the operator identity. The Function checks the tenant, audience, caller, and role. It attributes CLI decisions to the authenticated principal.
4. Configure the VM with `APP_MODE=azure`, `AZURE_CLIENT_ID`, `ARTIFACT_ACCOUNT`, `WORKFLOW_URL`, and `WORKFLOW_AUDIENCE` and install `requirements-azure.txt`. Use Terraform outputs for the artifact account and Function URL. The CLI stages source and submits decisions. Durable Functions owns phase execution and the approval gate.
5. Verify model availability and capacity. Terraform scopes the workflow identity to **Foundry Agent Consumer**, the deployment identity to **Foundry Project Manager**, and grants the Foundry project identity ACR pull access. The Azure pipeline builds the three images, applies the approved plan, and registers A1–A4 and Rework as five Hosted Agents using `scripts/deploy_hosted_agents.py`. Its registration step waits for every role's version to become active. Foundry issues each hosted agent its own runtime identity. [Hosted Agent permissions](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions)

### Configuration you supply

| Run mode | Values and authentication |
|---|---|
| Deterministic localhost | Use the defaults. Source ZIP or folder and the rendering tools are local inputs. |
| Local CLI with Azure-hosted agents | Set `AGENT_RUNTIME=foundry`, `FOUNDRY_PROJECT_ENDPOINT`, and `FOUNDRY_AGENT_RELEASE`. Use a signed-in Azure CLI account with Foundry Agent Consumer access. |
| Azure operator VM | Set `APP_MODE=azure`, `AZURE_CLIENT_ID`, `ARTIFACT_ACCOUNT`, `WORKFLOW_URL`, and `WORKFLOW_AUDIENCE`. Use the assigned VM managed identity. |

The deployment injects workflow, storage, project, model, and agent settings into the relevant services. The sample `config/.env.example` contains the operator-supplied runtime values. Azure authentication uses identity tokens and federation. For SSH intake, provide a path to the credential on the operator VM through your approved secret retrieval process. [Microsoft Foundry authentication](https://learn.microsoft.com/azure/foundry/concepts/authentication-authorization-foundry)

The local POC is independent of the pipeline. Live customer SSH/VDI access, Foundry Hosted Agent execution, Durable Functions recovery, the Container Apps job handoff, and private networking remain deployment acceptance checks.

