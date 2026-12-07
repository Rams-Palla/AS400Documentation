variable "location" {
  type    = string
  default = "eastus2"
}

variable "prefix" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{4,12}$", var.prefix))
    error_message = "Use 5 to 13 lowercase alphanumeric characters starting with a letter."
  }
}

variable "environment" {
  type = string
  validation {
    condition     = contains(["dev", "test", "prod"], var.environment)
    error_message = "Use dev, test or prod."
  }
}

variable "image_tag" {
  type    = string
  default = "bootstrap"
  validation {
    condition     = can(regex("^[a-z0-9]+(-[a-z0-9]+)*$", var.image_tag)) && length(var.image_tag) <= 44
    error_message = "Use a lowercase alphanumeric release tag with optional hyphens and up to 44 characters."
  }
}

variable "workflow_audience" {
  type        = string
  description = "The workflow Entra registration application ID URI."
}

variable "operator_client_id" {
  type        = string
  description = "Client ID of the approved operator VM user-assigned identity."
}

variable "operator_principal_id" {
  type        = string
  description = "Principal ID of the same operator VM identity."
}

variable "primary_model_version" {
  type    = string
  default = "2025-08-07"
}

variable "primary_model_sku" {
  type    = string
  default = "Standard"
}

variable "primary_model_capacity" {
  type    = number
  default = 50
}

variable "review_model_version" {
  type    = string
  default = "2025-11-13"
}

variable "review_model_capacity" {
  type    = number
  default = 50
}

variable "tpm_per_lane" {
  type    = number
  default = 18000
  validation {
    condition     = var.tpm_per_lane >= 3000
    error_message = "Set a per-worker token budget of at least 3000 TPM."
  }
}

variable "max_functions_instances" {
  type    = number
  default = 1
}

variable "model_rates" {
  type = object({
    input_usd_per_m         = optional(string, "")
    output_usd_per_m        = optional(string, "")
    review_input_usd_per_m  = optional(string, "")
    review_output_usd_per_m = optional(string, "")
  })
  default = {}
}

variable "network" {
  type = object({
    apps_subnet_id      = string
    functions_subnet_id = string
    endpoints_subnet_id = string
    dns_zone_ids        = map(string)
  })
  default = null
  validation {
    condition = var.network == null ? true : alltrue([
      for name in ["blob", "queue", "table", "file", "account", "sites", "registry"] :
      contains(keys(var.network.dns_zone_ids), name)
    ])
    error_message = "Private networking requires linked DNS zones for blob, queue, table, file, registry, Foundry account and Function sites."
  }
}

variable "monthly_budget_usd" {
  type    = number
  default = 0
}

variable "budget_start_date" {
  type    = string
  default = "2026-11-01T00:00:00Z"
}

variable "alert_emails" {
  type    = list(string)
  default = []
}
