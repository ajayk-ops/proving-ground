output "resource_group_name" {
  description = "Resource group holding the baseline."
  value       = azurerm_resource_group.main.name
}

output "storage_account_id" {
  description = "Resource ID of the evidence storage account."
  value       = azurerm_storage_account.data.id
}

output "audit_container_name" {
  description = "Name of the immutable audit container."
  value       = azurerm_storage_container.audit.name
}

output "key_vault_uri" {
  description = "Vault URI for applications (grant them RBAC roles; there are no access policies)."
  value       = azurerm_key_vault.main.vault_uri
}

output "log_analytics_workspace_id" {
  description = "Workspace receiving diagnostic logs."
  value       = azurerm_log_analytics_workspace.main.id
}

output "chaos_experiment_id" {
  description = "Chaos Studio experiment ID, or null when chaos_target_vm_id is unset."
  value       = one(azurerm_chaos_studio_experiment.vm_shutdown[*].id)
}
