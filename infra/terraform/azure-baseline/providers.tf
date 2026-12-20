provider "azurerm" {
  # azurerm 4.x requires a subscription. Null falls back to the ARM_SUBSCRIPTION_ID environment variable,
  # so no subscription id has to be committed.
  subscription_id = var.subscription_id

  # Use Entra ID (not account keys) for storage data-plane calls; the account has shared keys disabled.
  storage_use_azuread = true

  features {
    key_vault {
      # A destroyed vault stays recoverable; purge protection is on, so purging is impossible anyway.
      purge_soft_delete_on_destroy    = false
      recover_soft_deleted_key_vaults = true
    }
    resource_group {
      # Refuse to delete a resource group that still contains resources the plan does not know about.
      prevent_deletion_if_contains_resources = true
    }
  }
}
