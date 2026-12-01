terraform {
  required_version = "~> 1.13.0"
  backend "azurerm" {}
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "= 4.79.0"
    }
    azapi = {
      source  = "Azure/azapi"
      version = "= 2.9.0"
    }
  }
}

provider "azurerm" {
  features {}
  storage_use_azuread = true
}

provider "azapi" {}

data "azurerm_client_config" "current" {}
