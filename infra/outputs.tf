output "registry" {
  value = azurerm_container_registry.main.login_server
}

output "workflow_url" {
  value = "https://${azurerm_linux_function_app.workflow.default_hostname}"
}

output "workflow_name" {
  value = azurerm_linux_function_app.workflow.name
}

output "resource_group" {
  value = azurerm_resource_group.main.name
}

output "artifact_account" {
  value = azurerm_storage_account.main["art"].name
}

output "foundry_project_endpoint" {
  value = local.foundry_endpoint
}

output "hosted_agent_release" {
  value = var.image_tag
}

output "agent_model_deployment" {
  value = azurerm_cognitive_deployment.primary.name
}

output "review_model_deployment" {
  value = try(azurerm_cognitive_deployment.review[0].name, "")
}
