# Azure Chaos Studio: a service-direct VM shutdown experiment, created only when chaos_target_vm_id is set.
# Defining an experiment does not run it; starting it is a separate, deliberate action (portal, CLI or API).
# Resource shapes follow the azurerm_chaos_studio_* documentation; not applied or validated by the author.

locals {
  chaos_enabled = var.chaos_target_vm_id != null
}

resource "azurerm_chaos_studio_target" "vm" {
  count = local.chaos_enabled ? 1 : 0

  location           = azurerm_resource_group.main.location
  target_resource_id = var.chaos_target_vm_id
  target_type        = "Microsoft-VirtualMachine"
}

resource "azurerm_chaos_studio_capability" "vm_shutdown" {
  count = local.chaos_enabled ? 1 : 0

  chaos_studio_target_id = azurerm_chaos_studio_target.vm[0].id
  capability_type        = "Shutdown-1.0"
}

resource "azurerm_chaos_studio_experiment" "vm_shutdown" {
  count = local.chaos_enabled ? 1 : 0

  name                = "exp-${var.name_prefix}-${var.environment}-vm-shutdown"
  location            = azurerm_resource_group.main.location
  resource_group_name = azurerm_resource_group.main.name

  identity {
    type = "SystemAssigned"
  }

  selectors {
    name                    = "vm-selector"
    chaos_studio_target_ids = [azurerm_chaos_studio_target.vm[0].id]
  }

  steps {
    name = "shut-down-one-vm"

    branch {
      name = "branch-1"

      actions {
        urn           = azurerm_chaos_studio_capability.vm_shutdown[0].urn
        selector_name = "vm-selector"
        action_type   = "continuous"
        duration      = var.chaos_duration

        # Graceful shutdown: a failing instance should be handled by health probes, not by a power-cut.
        parameters = {
          abruptShutdown = "false"
        }
      }
    }
  }
}

# The experiment's managed identity needs rights on the target to inject the fault; scope is the one VM.
resource "azurerm_role_assignment" "chaos_vm_contributor" {
  count = local.chaos_enabled ? 1 : 0

  scope                = var.chaos_target_vm_id
  role_definition_name = "Virtual Machine Contributor"
  principal_id         = azurerm_chaos_studio_experiment.vm_shutdown[0].identity[0].principal_id
  principal_type       = "ServicePrincipal"
}
