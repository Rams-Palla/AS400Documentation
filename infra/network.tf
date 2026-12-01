locals {
  private_targets = {
    artifacts_blob  = { resource = azurerm_storage_account.main["art"].id, group = "blob" }
    artifacts_table = { resource = azurerm_storage_account.main["art"].id, group = "table" }
    workflow_blob   = { resource = azurerm_storage_account.main["flow"].id, group = "blob" }
    workflow_table  = { resource = azurerm_storage_account.main["flow"].id, group = "table" }
    workflow_queue  = { resource = azurerm_storage_account.main["flow"].id, group = "queue" }
    workflow_file   = { resource = azurerm_storage_account.main["flow"].id, group = "file" }
    foundry         = { resource = azurerm_cognitive_account.foundry.id, group = "account" }
    registry        = { resource = azurerm_container_registry.main.id, group = "registry" }
  }
}

resource "azurerm_private_endpoint" "data" {
  for_each            = var.network == null ? {} : local.private_targets
  name                = "pep-${local.name}-${each.key}"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  subnet_id           = var.network.endpoints_subnet_id
  private_service_connection {
    name                           = each.key
    private_connection_resource_id = each.value.resource
    subresource_names              = [each.value.group]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "private-dns"
    private_dns_zone_ids = [var.network.dns_zone_ids[each.value.group]]
  }
}

resource "azurerm_private_endpoint" "workflow" {
  count               = var.network == null ? 0 : 1
  name                = "pep-${local.name}-functions"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  subnet_id           = var.network.endpoints_subnet_id
  private_service_connection {
    name                           = "functions"
    private_connection_resource_id = azurerm_linux_function_app.workflow.id
    subresource_names              = ["sites"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "private-dns"
    private_dns_zone_ids = [var.network.dns_zone_ids["sites"]]
  }
}
