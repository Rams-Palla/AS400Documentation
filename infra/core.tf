locals {
  name   = "${var.prefix}-${var.environment}"
  slug   = "${var.prefix}${var.environment}"
  actors = toset(["workflow", "processor"])
  tags   = { application = "as400-documentation", environment = var.environment }
}

resource "azurerm_resource_group" "main" {
  name     = "rg-${local.name}"
  location = var.location
  tags     = local.tags
}

resource "azurerm_container_registry" "main" {
  name                          = "${local.slug}acr"
  resource_group_name           = azurerm_resource_group.main.name
  location                      = var.location
  sku                           = var.network == null ? "Basic" : "Premium"
  admin_enabled                 = false
  public_network_access_enabled = var.network == null
  tags                          = local.tags
}

resource "azapi_update_resource" "registry_arm_auth" {
  type        = "Microsoft.ContainerRegistry/registries@2025-04-01"
  resource_id = azurerm_container_registry.main.id
  body = {
    properties = {
      policies = { azureADAuthenticationAsArmPolicy = { status = "enabled" } }
    }
  }
}

resource "azurerm_user_assigned_identity" "service" {
  for_each            = local.actors
  name                = "id-${local.name}-${each.key}"
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  tags                = local.tags
}

resource "azurerm_role_assignment" "registry" {
  for_each                         = local.actors
  scope                            = azurerm_container_registry.main.id
  role_definition_name             = "AcrPull"
  principal_id                     = azurerm_user_assigned_identity.service[each.key].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_storage_account" "main" {
  for_each                        = toset(["art", "flow"])
  name                            = "${local.slug}${each.key}"
  resource_group_name             = azurerm_resource_group.main.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  account_kind                    = "StorageV2"
  access_tier                     = "Hot"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  public_network_access_enabled   = var.network == null
  allow_nested_items_to_be_public = false
  tags                            = local.tags

  dynamic "blob_properties" {
    for_each = each.key == "art" ? [1] : []
    content {
      versioning_enabled = true
      delete_retention_policy {
        days = 14
      }
      container_delete_retention_policy {
        days = 14
      }
    }
  }
}

resource "azapi_resource" "artifacts" {
  type      = "Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01"
  name      = "artifacts"
  parent_id = "${azurerm_storage_account.main["art"].id}/blobServices/default"
  body      = { properties = { publicAccess = "None" } }
}

resource "azapi_resource" "projects" {
  type      = "Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01"
  name      = "projects"
  parent_id = "${azurerm_storage_account.main["art"].id}/tableServices/default"
  body      = { properties = {} }
}

resource "azurerm_role_assignment" "artifact_blobs" {
  for_each                         = local.actors
  scope                            = azapi_resource.artifacts.id
  role_definition_name             = "Storage Blob Data Contributor"
  principal_id                     = azurerm_user_assigned_identity.service[each.key].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_role_assignment" "artifact_tables" {
  for_each                         = local.actors
  scope                            = azapi_resource.projects.id
  role_definition_name             = each.key == "processor" ? "Storage Table Data Reader" : "Storage Table Data Contributor"
  principal_id                     = azurerm_user_assigned_identity.service[each.key].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_role_assignment" "operator_artifacts" {
  for_each = {
    blob  = { scope = azapi_resource.artifacts.id, role = "Storage Blob Data Contributor" }
    table = { scope = azapi_resource.projects.id, role = "Storage Table Data Contributor" }
  }
  scope                            = each.value.scope
  role_definition_name             = each.value.role
  principal_id                     = var.operator_principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_role_assignment" "durable" {
  for_each = toset([
    "Storage Blob Data Owner",
    "Storage Queue Data Contributor",
    "Storage Table Data Contributor",
  ])
  scope                            = azurerm_storage_account.main["flow"].id
  role_definition_name             = each.key
  principal_id                     = azurerm_user_assigned_identity.service["workflow"].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_log_analytics_workspace" "main" {
  name                = "law-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

resource "azurerm_application_insights" "main" {
  name                = "appi-${local.name}"
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  workspace_id        = azurerm_log_analytics_workspace.main.id
  application_type    = "web"
  tags                = local.tags
}

resource "azurerm_cognitive_account" "foundry" {
  name                          = "${local.name}-ai"
  custom_subdomain_name         = "${local.name}-ai"
  location                      = var.location
  resource_group_name           = azurerm_resource_group.main.name
  kind                          = "AIServices"
  sku_name                      = "S0"
  project_management_enabled    = true
  local_auth_enabled            = false
  public_network_access_enabled = var.network == null
  identity {
    type = "SystemAssigned"
  }
  tags = local.tags
}

resource "azurerm_cognitive_account_project" "main" {
  name                 = "as400-documentation"
  cognitive_account_id = azurerm_cognitive_account.foundry.id
  location             = var.location
  display_name         = "AS400 Documentation Studio"
  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_cognitive_deployment" "primary" {
  name                 = "gpt-5-mini"
  cognitive_account_id = azurerm_cognitive_account.foundry.id
  model {
    format  = "OpenAI"
    name    = "gpt-5-mini"
    version = var.primary_model_version
  }
  sku {
    name     = var.primary_model_sku
    capacity = var.primary_model_capacity
  }
}

resource "azurerm_cognitive_deployment" "review" {
  count                = var.review_model_version == "" ? 0 : 1
  name                 = "gpt-5.1"
  cognitive_account_id = azurerm_cognitive_account.foundry.id
  model {
    format  = "OpenAI"
    name    = "gpt-5.1"
    version = var.review_model_version
  }
  sku {
    name     = var.primary_model_sku
    capacity = var.review_model_capacity
  }
}

resource "azurerm_role_assignment" "hosted_agent_consumer" {
  scope                            = azurerm_cognitive_account_project.main.id
  role_definition_id               = "/subscriptions/${data.azurerm_client_config.current.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/eed3b665-ab3a-47b6-8f48-c9382fb1dad6"
  principal_id                     = azurerm_user_assigned_identity.service["workflow"].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_role_assignment" "hosted_image_pull" {
  scope                            = azurerm_container_registry.main.id
  role_definition_name             = "AcrPull"
  principal_id                     = azurerm_cognitive_account_project.main.identity[0].principal_id
  skip_service_principal_aad_check = true
  depends_on                       = [azapi_update_resource.registry_arm_auth]
}

resource "azurerm_role_assignment" "hosted_deployer" {
  scope              = azurerm_cognitive_account_project.main.id
  role_definition_id = "/subscriptions/${data.azurerm_client_config.current.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/eadc314b-1a2d-4efa-be10-5d325db5065e"
  principal_id       = data.azurerm_client_config.current.object_id
}

