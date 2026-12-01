#!/usr/bin/env bash
set -euo pipefail
: "${servicePrincipalId:?Use an Azure DevOps workload identity federation connection}"
: "${idToken:?Azure DevOps did not supply a federation token}"
: "${tenantId:?Azure DevOps did not supply a tenant ID}"
export ARM_USE_OIDC=true ARM_USE_AZUREAD=true ARM_CLIENT_ID="$servicePrincipalId" ARM_OIDC_TOKEN="$idToken"
export ARM_TENANT_ID="$tenantId" ARM_SUBSCRIPTION_ID="$AZURE_SUBSCRIPTION_ID" TF_VAR_environment="$TARGET_ENV"
export TF_IN_AUTOMATION=true
if [[ -n "${PIPELINE_WORKSPACE:-}" ]]; then
  export PATH="$PIPELINE_WORKSPACE/bin:$PATH"
fi
plan_dir="$PIPELINE_WORKSPACE/as400-plan"
terraform -chdir=infra init -input=false \
  -backend-config="storage_account_name=$STATE_ACCOUNT" \
  -backend-config="container_name=$STATE_CONTAINER" \
  -backend-config="key=as400-$TARGET_ENV.tfstate" \
  -backend-config="use_azuread_auth=true" -backend-config="use_oidc=true"

case "${1:-}" in
  plan)
    mkdir -p "$plan_dir"
    optional=(TF_VAR_network)
    for name in "${optional[@]}"; do
      if [[ "${!name:-}" == '$('* || -z "${!name:-}" ]]; then unset "$name"; fi
    done
    tag="$REQUESTED_TAG"
    if [[ "$tag" == latest-build ]]; then tag="build-$BUILD_BUILDID"; fi
    export TF_VAR_image_tag="$tag"
    registry="${TF_VAR_prefix}${TARGET_ENV}acr"
    if ! az acr show --name "$registry" --only-show-errors >/dev/null 2>&1; then
      targets=(-target=azapi_update_resource.registry_arm_auth)
      if [[ -n "${TF_VAR_network:-}" && "$TF_VAR_network" != null ]]; then
        targets+=('-target=azurerm_private_endpoint.data["registry"]')
      fi
      terraform -chdir=infra apply -input=false -auto-approve "${targets[@]}"
    fi
    hostname="$(az acr show --name "$registry" --query loginServer -o tsv --only-show-errors)"
    az acr login --name "$registry" --only-show-errors
    for component in workflow processing hosted-agent; do
      repository="as400-$component"
      image="$hostname/$repository:$tag"
      if ! az acr repository show --name "$registry" --image "$repository:$tag" --only-show-errors >/dev/null 2>&1; then
        if [[ "$REQUESTED_TAG" != latest-build ]]; then
          printf 'Rollback image missing: %s\n' "$image" >&2
          exit 1
        fi
        docker build --pull -f "docker/$component.Dockerfile" -t "$image" .
        docker push "$image"
        az acr repository update --name "$registry" --image "$repository:$tag" --write-enabled false --only-show-errors >/dev/null
      fi
    done
    terraform -chdir=infra plan -input=false -out="$plan_dir/environment.tfplan"
    terraform -chdir=infra show -no-color "$plan_dir/environment.tfplan" > "$plan_dir/plan.txt"
    printf '%s\n' "$tag" > "$plan_dir/image-tag.txt"
    ;;
  apply)
    terraform -chdir=infra apply -input=false "$plan_dir/environment.tfplan"
    registry="$(terraform -chdir=infra output -raw registry)"
    release="$(terraform -chdir=infra output -raw hosted_agent_release)"
    python -m scripts.deploy_hosted_agents \
      --project-endpoint "$(terraform -chdir=infra output -raw foundry_project_endpoint)" \
      --release "$release" --image "$registry/as400-hosted-agent:$release" \
      --primary-model "$(terraform -chdir=infra output -raw agent_model_deployment)" \
      --review-model "$(terraform -chdir=infra output -raw review_model_deployment)"
    resource_group="$(terraform -chdir=infra output -raw resource_group)"
    workflow="$(terraform -chdir=infra output -raw workflow_name)"
    az functionapp show --resource-group "$resource_group" --name "$workflow" --query state -o tsv
    ;;
  *) printf 'Use plan or apply.\n' >&2; exit 2 ;;
esac
