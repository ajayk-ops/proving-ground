variable "subscription_id" {
  description = "Azure subscription to deploy into. Leave null to use the ARM_SUBSCRIPTION_ID environment variable."
  type        = string
  default     = null
}

variable "name_prefix" {
  description = "Short lowercase workload name used in resource names (storage account names allow only a-z and 0-9)."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9]{3,12}$", var.name_prefix))
    error_message = "name_prefix must be 3-12 characters of lowercase letters and digits."
  }
}

variable "environment" {
  description = "Deployment environment. Drives names and the env tag."
  type        = string

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be one of: dev, staging, prod."
  }
}

variable "location" {
  description = "Primary Azure region. Must support the chosen storage redundancy (GZRS needs availability-zone regions)."
  type        = string
  default     = "eastus2"
}

# ---- required tags --------------------------------------------------------------------------------------

variable "cost_center" {
  description = "Cost center code for chargeback, e.g. cc-4821."
  type        = string

  validation {
    condition     = can(regex("^cc-[0-9]{4}$", var.cost_center))
    error_message = "cost_center must look like cc-1234."
  }
}

variable "owner" {
  description = "Owning team (a team name, not a person)."
  type        = string

  validation {
    condition     = length(trimspace(var.owner)) > 0
    error_message = "owner must not be empty."
  }
}

variable "tier" {
  description = "Service criticality, 0 (critical) to 3 (best effort). Matches metadata.tier in service.yaml."
  type        = number

  validation {
    condition     = contains([0, 1, 2, 3], var.tier)
    error_message = "tier must be 0, 1, 2 or 3."
  }
}

variable "data_classification" {
  description = "Highest classification of data stored here."
  type        = string

  validation {
    condition     = contains(["public", "internal", "confidential", "restricted"], var.data_classification)
    error_message = "data_classification must be one of: public, internal, confidential, restricted."
  }
}

variable "extra_tags" {
  description = "Additional tags. The five required tags always win on conflict."
  type        = map(string)
  default     = {}
}

# ---- storage --------------------------------------------------------------------------------------------------------

variable "storage_replication_type" {
  description = "Redundancy for the evidence account. Locally-redundant and non-zonal geo options are refused on purpose."
  type        = string
  default     = "GZRS"

  validation {
    condition     = contains(["ZRS", "GZRS", "RAGZRS"], var.storage_replication_type)
    error_message = "storage_replication_type must be ZRS, GZRS or RAGZRS (zone-redundant at minimum)."
  }
}

variable "soft_delete_days" {
  description = "Retention for soft-deleted blobs and containers."
  type        = number
  default     = 30

  validation {
    condition     = var.soft_delete_days >= 1 && var.soft_delete_days <= 365
    error_message = "soft_delete_days must be between 1 and 365."
  }
}

variable "immutability_period_days" {
  description = "Time-based retention (WORM) on the audit container."
  type        = number
  default     = 90

  validation {
    condition     = var.immutability_period_days >= 1 && var.immutability_period_days <= 146000
    error_message = "immutability_period_days must be between 1 and 146000."
  }
}

variable "immutability_locked" {
  description = "Lock the immutability policy. IRREVERSIBLE: a locked policy cannot be removed and also blocks deleting the container and its storage account. Default false; set true deliberately in production."
  type        = bool
  default     = false
}

variable "allowed_ip_ranges" {
  description = "Public CIDR ranges allowed through the storage and Key Vault firewalls (everything else is denied). Single addresses must be given without a /32."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for r in var.allowed_ip_ranges : can(cidrhost(r, 0)) || can(regex("^[0-9]{1,3}(\\.[0-9]{1,3}){3}$", r))])
    error_message = "Every entry in allowed_ip_ranges must be a CIDR block or a single IPv4 address."
  }
}

# ---- observability --------------------------------------------------------------------------------------------------------

variable "log_retention_days" {
  description = "Log Analytics retention."
  type        = number
  default     = 90

  validation {
    condition     = var.log_retention_days >= 30 && var.log_retention_days <= 730
    error_message = "log_retention_days must be between 30 and 730."
  }
}

variable "log_daily_quota_gb" {
  description = "Daily ingestion cap in GB; protects the bill from a logging loop."
  type        = number
  default     = 5

  validation {
    condition     = var.log_daily_quota_gb >= 1
    error_message = "log_daily_quota_gb must be at least 1."
  }
}

# ---- chaos ------------------------------------------------------------------------------------------------------------------------

variable "chaos_target_vm_id" {
  description = "Resource ID of a VM to register with Azure Chaos Studio. Null (default) creates no chaos resources."
  type        = string
  default     = null
}

variable "chaos_duration" {
  description = "ISO 8601 duration of the VM shutdown fault."
  type        = string
  default     = "PT10M"

  validation {
    condition     = can(regex("^PT([0-9]+H)?([0-9]+M)?([0-9]+S)?$", var.chaos_duration)) && var.chaos_duration != "PT"
    error_message = "chaos_duration must be an ISO 8601 time duration such as PT10M."
  }
}
