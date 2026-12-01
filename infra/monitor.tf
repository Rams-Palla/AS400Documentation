resource "azurerm_monitor_action_group" "main" {
  count               = length(var.alert_emails) == 0 ? 0 : 1
  name                = "action-${local.name}"
  resource_group_name = azurerm_resource_group.main.name
  short_name          = "as400docs"
  dynamic "email_receiver" {
    for_each = toset(var.alert_emails)
    content {
      name          = "as400-${substr(sha256(email_receiver.value), 0, 8)}"
      email_address = email_receiver.value
    }
  }
}

resource "azurerm_monitor_metric_alert" "workflow_errors" {
  count               = length(var.alert_emails) == 0 ? 0 : 1
  name                = "workflow-exceptions-${local.name}"
  resource_group_name = azurerm_resource_group.main.name
  scopes              = [azurerm_application_insights.main.id]
  description         = "Azure Monitor detected application exceptions."
  severity            = 2
  frequency           = "PT5M"
  window_size         = "PT15M"
  criteria {
    metric_namespace = "microsoft.insights/components"
    metric_name      = "exceptions/count"
    aggregation      = "Count"
    operator         = "GreaterThan"
    threshold        = 0
  }
  action {
    action_group_id = azurerm_monitor_action_group.main[0].id
  }
}

resource "azurerm_consumption_budget_resource_group" "main" {
  count             = var.monthly_budget_usd > 0 && length(var.alert_emails) > 0 ? 1 : 0
  name              = "budget-${local.name}"
  resource_group_id = azurerm_resource_group.main.id
  amount            = var.monthly_budget_usd
  time_grain        = "Monthly"
  time_period {
    start_date = var.budget_start_date
  }
  notification {
    enabled        = true
    threshold      = 80
    operator       = "GreaterThan"
    contact_emails = var.alert_emails
  }
}
