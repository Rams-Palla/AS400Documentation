locals {
  tenant         = data.azurerm_client_config.current.tenant_id
  host           = "func-${local.name}"
  image          = azurerm_container_registry.main.login_server
  model_endpoint = "https://${azurerm_cognitive_account.foundry.custom_subdomain_name}.services.ai.azure.com"
  direct_model_settings = {
    AZURE_OPENAI_ENDPOINT          = local.model_endpoint
    AZURE_OPENAI_DEPLOYMENT        = azurerm_cognitive_deployment.primary.name
    AZURE_OPENAI_REVIEW_DEPLOYMENT = try(azurerm_cognitive_deployment.review[0].name, "")
  }
  common = {
    APP_MODE                              = "azure"
    AGENT_RUNTIME                         = "direct"
    ARTIFACT_ACCOUNT                      = azurerm_storage_account.main["art"].name
    APPLICATIONINSIGHTS_CONNECTION_STRING = azurerm_application_insights.main.connection_string
  }

}

resource "azurerm_container_app_environment" "main" {
  name                           = "cae-${local.name}"
  location                       = var.location
  resource_group_name            = azurerm_resource_group.main.name
  log_analytics_workspace_id     = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id       = var.network == null ? null : var.network.apps_subnet_id
  internal_load_balancer_enabled = var.network != null
  tags                           = local.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  lifecycle {
    precondition {
      condition     = var.environment != "prod" || var.network != null
      error_message = "Production requires the approved private network configuration."
    }
  }
}

resource "azurerm_container_app_job" "processor" {
  name                         = "job-${local.name}"
  location                     = var.location
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 1200
  replica_retry_limit          = 0
  tags                         = local.tags
  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.service["processor"].id]
  }
  registry {
    server   = local.image
    identity = azurerm_user_assigned_identity.service["processor"].id
  }
  template {
    container {
      name   = "processor"
      image  = "${local.image}/as400-processor:${var.image_tag}"
      cpu    = 1.0
      memory = "2Gi"
      dynamic "env" {
        for_each = nonsensitive(merge(local.common, { AZURE_CLIENT_ID = azurerm_user_assigned_identity.service["processor"].client_id }))
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }
  depends_on = [azurerm_role_assignment.registry, azurerm_private_endpoint.data]
}

resource "azurerm_role_definition" "job_operator" {
  name        = "AS400 job operator ${local.name}"
  scope       = azurerm_resource_group.main.id
  description = "Start and observe the AS400 documentation processing job."
  permissions {
    actions = [
      "Microsoft.App/jobs/read",
      "Microsoft.App/jobs/start/action",
      "Microsoft.App/jobs/executions/read",
    ]
  }
  assignable_scopes = [azurerm_resource_group.main.id]
}

resource "azurerm_role_assignment" "job_operator" {
  scope                            = azurerm_container_app_job.processor.id
  role_definition_id               = azurerm_role_definition.job_operator.role_definition_resource_id
  principal_id                     = azurerm_user_assigned_identity.service["workflow"].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_service_plan" "functions" {
  name                = "plan-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  os_type             = "Linux"
  sku_name            = "EP1"
  tags                = local.tags
}

resource "azurerm_linux_function_app" "workflow" {
  name                                           = local.host
  location                                       = var.location
  resource_group_name                            = azurerm_resource_group.main.name
  service_plan_id                                = azurerm_service_plan.functions.id
  storage_account_name                           = azurerm_storage_account.main["flow"].name
  storage_uses_managed_identity                  = true
  builtin_logging_enabled                        = false
  https_only                                     = true
  public_network_access_enabled                  = var.network == null
  virtual_network_subnet_id                      = var.network == null ? null : var.network.functions_subnet_id
  ftp_publish_basic_authentication_enabled       = false
  webdeploy_publish_basic_authentication_enabled = false
  tags                                           = local.tags
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.service["workflow"].id]
  }
  site_config {
    ftps_state                                    = "Disabled"
    vnet_route_all_enabled                        = var.network != null
    container_registry_use_managed_identity       = true
    container_registry_managed_identity_client_id = azurerm_user_assigned_identity.service["workflow"].client_id
    app_scale_limit                               = var.max_functions_instances
    application_stack {
      docker {
        registry_url = "https://${local.image}"
        image_name   = "as400-workflow"
        image_tag    = var.image_tag
      }
    }
  }
  app_settings = merge(local.common, {
    AZURE_CLIENT_ID                                    = azurerm_user_assigned_identity.service["workflow"].client_id
    ENTRA_TENANT_ID                                    = local.tenant
    AzureWebJobsStorage__credential                    = "managedidentity"
    AzureWebJobsStorage__clientId                      = azurerm_user_assigned_identity.service["workflow"].client_id
    WEBSITES_ENABLE_APP_SERVICE_STORAGE                = "false"
    WORKFLOW_AUDIENCE                                  = var.workflow_audience
    WORKFLOW_CALLER_CLIENT_ID                          = var.operator_client_id
    PROCESSING_JOB_ID                                  = azurerm_container_app_job.processor.id
    FOUNDRY_TPM_PER_LANE                               = tostring(var.tpm_per_lane)
    FOUNDRY_INPUT_USD_PER_M                            = var.model_rates.input_usd_per_m
    FOUNDRY_OUTPUT_USD_PER_M                           = var.model_rates.output_usd_per_m
    FOUNDRY_REVIEW_INPUT_USD_PER_M                     = var.model_rates.review_input_usd_per_m
    FOUNDRY_REVIEW_OUTPUT_USD_PER_M                    = var.model_rates.review_output_usd_per_m
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT = "false"
  }, local.direct_model_settings)
  depends_on = [
    azurerm_role_assignment.registry,
    azurerm_role_assignment.durable,
    azurerm_role_assignment.direct_model_user,
    azurerm_role_assignment.job_operator,
    azurerm_private_endpoint.data,
  ]
}

resource "azapi_update_resource" "workflow_vnet_image_pull" {
  count       = var.network == null ? 0 : 1
  type        = "Microsoft.Web/sites@2024-11-01"
  resource_id = azurerm_linux_function_app.workflow.id
  body        = { properties = { vnetImagePullEnabled = true } }
}
