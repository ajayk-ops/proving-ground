# azure-baseline: a resilient, auditable Azure foundation

Terraform for the shared pieces a production workload needs before any application code: resource group, enforced tags,
a zone-redundant evidence store with an immutable container, a recoverable Key Vault, and a Log Analytics workspace that
receives audit logs from both. An optional Azure Chaos Studio experiment lets you rehearse losing a VM.

## What it builds

| Resource | Resilience / security property |
|---|---|
| `azurerm_resource_group` | Five required tags (`cost-center`, `owner`, `env`, `tier`, `data-classification`) validated and merged last so callers cannot override them. Provider refuses to delete a non-empty group. |
| `azurerm_storage_account` | `GZRS` by default (variable only allows `ZRS`/`GZRS`/`RAGZRS`), TLS 1.2 only, HTTPS only, no public blob access, shared keys off (Entra ID only), blob versioning + change feed, soft delete for blobs and containers, firewall default `Deny`. |
| `azurerm_storage_container` + `..._immutability_policy` | "Immutable vault": time-based WORM retention (90 days default) on `audit-evidence`. Ships **unlocked**, see below. |
| `azurerm_key_vault` | RBAC authorization, purge protection, 90-day soft delete, firewall default `Deny`. |
| `azurerm_log_analytics_workspace` | 90-day retention, daily ingestion cap, local (key) auth off. |
| `azurerm_monitor_diagnostic_setting` x2 | Key Vault audit + metrics and Blob read/write/delete logs flow to the workspace. |
| `azurerm_chaos_studio_*` (optional) | VM `Shutdown-1.0` experiment, created only when `chaos_target_vm_id` is set. Defining it does not run it. |

## Use

```bash
cd infra/terraform/azure-baseline
cp terraform.tfvars.example terraform.tfvars      # edit; the file is git-ignored
export ARM_SUBSCRIPTION_ID=<your subscription>    # or set subscription_id
terraform init && terraform plan
```

OpenTofu works the same way (`tofu init && tofu plan`). Resource names must be globally unique for the storage account and
Key Vault: pick a distinctive `name_prefix`.

## Decisions worth knowing

- **Immutability is unlocked by default.** A *locked* policy cannot be removed, can only be extended, and also prevents
  deleting the container and its storage account. Set `immutability_locked = true` only for production, after the retention
  period is agreed. Until then the policy is protective but reversible.
- **Purge protection is irreversible** once enabled on a vault. It is what turns "deleted by mistake" into "recoverable".
- **Public endpoints stay on, behind a deny-by-default firewall** (`allowed_ip_ranges`). Private endpoints are the stronger
  design and are not modelled here (see `examples/shop-api/after/GAPS.md`).
- Replication below zone-redundant is refused by variable validation. Choosing `LRS` for evidence you must be able to prove
  is a decision to make by editing the module, not by accident.

## Verification status (be skeptical of anything stronger)

| Check | Result |
|---|---|
| HCL syntax of every `.tf` file | Parsed with the `python-hcl2` library: **passes**. |
| Formatting | Indentation and `=` alignment checked with an ad-hoc script. `terraform fmt` / `tofu fmt` were **not run** (no binary available; downloading one was not authorised). |
| `terraform validate` / `tofu validate` | **Not run.** Needs the binary and the azurerm provider download. |
| `terraform plan` / `apply` | **Not run.** No Azure subscription involved. |
| Resource and argument names | Checked by reading the azurerm provider documentation (`main` branch), including `rbac_authorization_enabled`, `enabled_log`/`enabled_metric`, `storage_account_id` on containers and the `azurerm_chaos_studio_*` resources. Provider behaviour not exercised. |
| Chaos Studio role assignment (Virtual Machine Contributor) | From Azure's fault-library guidance, **unverified** here (learn.microsoft.com was not reachable). |

Run `terraform fmt -check` and `terraform validate` before trusting this module.
