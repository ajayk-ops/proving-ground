data "azurerm_client_config" "current" {}

locals {
  # Required tags are merged last so a caller cannot override them via extra_tags.
  tags = merge(var.extra_tags, {
    "cost-center"         = var.cost_center
    "owner"               = var.owner
    "env"                 = var.environment
    "tier"                = tostring(var.tier)
    "data-classification" = var.data_classification
  })

  resource_group_name  = "rg-${var.name_prefix}-${var.environment}"
  storage_account_name = "st${var.name_prefix}${var.environment}"
  key_vault_name       = "kv-${var.name_prefix}-${var.environment}"
  workspace_name       = "law-${var.name_prefix}-${var.environment}"
}

resource "azurerm_resource_group" "main" {
  name     = local.resource_group_name
  location = var.location
  tags     = local.tags
}

# ---- observability sink ---------------------------------------------------------------------------------------------------

resource "azurerm_log_analytics_workspace" "main" {
  name                = local.workspace_name
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "PerGB2018"
  retention_in_days   = var.log_retention_days
  daily_quota_gb      = var.log_daily_quota_gb

  # Entra ID only: no workspace shared keys to leak.
  local_authentication_enabled = false

  tags = local.tags
}

# ---- storage: durable, versioned, tamper-evident evidence store ------------------------------------------------

resource "azurerm_storage_account" "data" {
  name                     = local.storage_account_name
  location                 = azurerm_resource_group.main.location
  resource_group_name      = azurerm_resource_group.main.name
  account_tier             = "Standard"
  account_kind             = "StorageV2"
  account_replication_type = var.storage_replication_type
  access_tier              = "Hot"

  min_tls_version                  = "TLS1_2"
  https_traffic_only_enabled       = true
  allow_nested_items_to_be_public  = false
  shared_access_key_enabled        = false
  default_to_oauth_authentication  = true
  cross_tenant_replication_enabled = false

  # "Enabled from selected networks": the firewall below denies everything not listed.
  public_network_access_enabled = true

  blob_properties {
    versioning_enabled  = true
    change_feed_enabled = true

    delete_retention_policy {
      days = var.soft_delete_days
    }

    container_delete_retention_policy {
      days = var.soft_delete_days
    }
  }

  network_rules {
    default_action = "Deny"
    bypass         = ["AzureServices", "Logging", "Metrics"]
    ip_rules       = var.allowed_ip_ranges
  }

  tags = local.tags
}

resource "azurerm_storage_container" "audit" {
  name                  = "audit-evidence"
  storage_account_id    = azurerm_storage_account.data.id
  container_access_type = "private"
}

# "Immutable vault" pattern: once written, blobs cannot be modified or deleted until the retention
# period ends, even by an account owner. Ships UNLOCKED (see var.immutability_locked).
resource "azurerm_storage_container_immutability_policy" "audit" {
  storage_container_resource_manager_id = azurerm_storage_container.audit.id
  immutability_period_in_days           = var.immutability_period_days
  locked                                = var.immutability_locked
  protected_append_writes_enabled       = true
}

# ---- secrets ---------------------------------------------------------------------------------------------------------------------

resource "azurerm_key_vault" "main" {
  name                = local.key_vault_name
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name
  tenant_id           = data.azurerm_client_config.current.tenant_id
  sku_name            = "standard"

  # Authorization through Azure RBAC, not per-vault access policies.
  rbac_authorization_enabled = true

  # Purge protection is irreversible once enabled, and is what makes deletion recoverable.
  purge_protection_enabled   = true
  soft_delete_retention_days = 90

  public_network_access_enabled = true

  network_acls {
    default_action = "Deny"
    bypass         = "AzureServices"
    ip_rules       = var.allowed_ip_ranges
  }

  tags = local.tags
}

# ---- diagnostics: audit trail for every data-plane touch -----------------------------------------------------------

resource "azurerm_monitor_diagnostic_setting" "key_vault" {
  name                       = "diag-${local.key_vault_name}"
  target_resource_id         = azurerm_key_vault.main.id
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id

  enabled_log {
    category_group = "audit"
  }

  enabled_metric {
    category = "AllMetrics"
  }
}

resource "azurerm_monitor_diagnostic_setting" "storage_blob" {
  name                       = "diag-${local.storage_account_name}-blob"
  target_resource_id         = "${azurerm_storage_account.data.id}/blobServices/default"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id

  enabled_log {
    category = "StorageRead"
  }

  enabled_log {
    category = "StorageWrite"
  }

  enabled_log {
    category = "StorageDelete"
  }

  enabled_metric {
    category = "Transaction"
  }
}
