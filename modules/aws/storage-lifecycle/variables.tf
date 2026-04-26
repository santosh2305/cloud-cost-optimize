# modules/aws/storage-lifecycle/variables.tf

variable "bucket_names" {
  description = "List of S3 bucket names to apply lifecycle policies to. Populate from storage_waste.py findings."
  type        = list(string)
}

variable "standard_ia_days" {
  description = "Days before transitioning objects to Standard-IA. Default 30."
  type        = number
  default     = 30
  validation {
    condition     = var.standard_ia_days >= 30
    error_message = "AWS requires minimum 30 days before Standard-IA transition."
  }
}

variable "glacier_ir_days" {
  description = "Days before transitioning to Glacier Instant Retrieval. Default 90."
  type        = number
  default     = 90
}

variable "enable_deep_archive" {
  description = "Whether to transition objects to Deep Archive (12hr retrieval). Suitable for compliance/audit data."
  type        = bool
  default     = false
}

variable "deep_archive_days" {
  description = "Days before transitioning to Glacier Deep Archive. Only used if enable_deep_archive = true."
  type        = number
  default     = 365
}

variable "expiration_days" {
  description = "Days after which objects are permanently deleted. Set null to never expire (default)."
  type        = number
  default     = null
}

variable "noncurrent_version_expiry_days" {
  description = "Days after which non-current object versions are deleted. Applies only if versioning is enabled."
  type        = number
  default     = 180
}
