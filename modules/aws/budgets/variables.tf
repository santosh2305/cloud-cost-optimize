# modules/aws/budgets/variables.tf

variable "environment" {
  type = string
}

variable "monthly_budget_usd" {
  description = "Total monthly budget for the AWS account in USD."
  type        = number
}

variable "ec2_monthly_budget_usd" {
  description = "Monthly budget for EC2 spend. Set null to skip."
  type        = number
  default     = null
}

variable "s3_monthly_budget_usd" {
  description = "Monthly budget for S3 spend. Set null to skip."
  type        = number
  default     = null
}

variable "rds_monthly_budget_usd" {
  description = "Monthly budget for RDS spend. Set null to skip."
  type        = number
  default     = null
}

variable "ri_utilisation_target_pct" {
  description = "Target RI utilisation percentage. Alert fires if utilisation drops below this."
  type        = number
  default     = 80
}

variable "alert_email_addresses" {
  description = "Email addresses to receive budget alerts. Each address gets an SNS subscription (requires email confirmation)."
  type        = list(string)
}

variable "common_tags" {
  type = map(string)
  default = {
    ManagedBy  = "terraform"
    Repository = "cloud-cost-optimizer"
    Module     = "aws/budgets"
  }
}
