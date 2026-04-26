# modules/aws/storage-lifecycle/main.tf
#
# Applies S3 lifecycle policies to enforce storage tier transitions.
# Targets buckets tagged with: cost-optimizer:lifecycle = "managed"
#
# Lifecycle stages:
#   0–30 days:    Standard (no change)
#   30–90 days:   Standard-IA (infrequent access, ~46% cheaper)
#   90–365 days:  Glacier Instant Retrieval (cheaper, <ms retrieval)
#   365+ days:    Glacier Deep Archive (cheapest, 12hr retrieval, compliance tier)
#
# Also adds an abort-incomplete-multipart-uploads rule on all managed buckets
# to clean up orphaned upload parts (silently billed as Standard storage).

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "managed" {
  for_each = toset(var.bucket_names)

  bucket = each.value

  # Abort incomplete multipart uploads after 7 days
  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  # Standard → Standard-IA → Glacier IR → Deep Archive
  rule {
    id     = "tiered-storage-transitions"
    status = "Enabled"

    filter {
      # Apply to all objects (empty filter = all objects)
    }

    transition {
      days          = var.standard_ia_days
      storage_class = "STANDARD_IA"
    }

    transition {
      days          = var.glacier_ir_days
      storage_class = "GLACIER_IR"
    }

    dynamic "transition" {
      for_each = var.enable_deep_archive ? [1] : []
      content {
        days          = var.deep_archive_days
        storage_class = "DEEP_ARCHIVE"
      }
    }

    dynamic "expiration" {
      for_each = var.expiration_days != null ? [1] : []
      content {
        days = var.expiration_days
      }
    }
  }

  # Expire old non-current versions (if versioning is enabled)
  rule {
    id     = "expire-old-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_transition {
      noncurrent_days = 30
      storage_class   = "STANDARD_IA"
    }

    noncurrent_version_transition {
      noncurrent_days = 90
      storage_class   = "GLACIER_IR"
    }

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_version_expiry_days
    }
  }
}
