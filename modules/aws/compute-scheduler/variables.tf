# modules/aws/compute-scheduler/variables.tf

variable "environment" {
  description = "Environment name. Used in Lambda function name and tags."
  type        = string
}

variable "stop_hour_utc" {
  description = "Hour (UTC, 24hr) to stop instances. Default: 19 (7pm UTC = 8pm CET / 9pm CEST)."
  type        = number
  default     = 19
  validation {
    condition     = var.stop_hour_utc >= 0 && var.stop_hour_utc <= 23
    error_message = "stop_hour_utc must be 0–23."
  }
}

variable "start_hour_utc" {
  description = "Hour (UTC, 24hr) to start instances. Default: 7 (7am UTC = 8am CET / 9am CEST)."
  type        = number
  default     = 7
  validation {
    condition     = var.start_hour_utc >= 0 && var.start_hour_utc <= 23
    error_message = "start_hour_utc must be 0–23."
  }
}

variable "active_days" {
  description = "EventBridge cron day expression. Default: MON-FRI (weekdays only)."
  type        = string
  default     = "MON-FRI"
}

variable "scheduler_enabled" {
  description = "Master switch for the scheduler. Set false to disable all rules without destroying resources."
  type        = bool
  default     = true
}

variable "common_tags" {
  description = "Tags applied to all resources."
  type        = map(string)
  default = {
    ManagedBy  = "terraform"
    Repository = "cloud-cost-optimizer"
    Module     = "aws/compute-scheduler"
  }
}
