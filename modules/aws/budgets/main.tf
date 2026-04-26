# modules/aws/budgets/main.tf
#
# Creates AWS Budgets with SNS alerts for cost governance.
# Deploys three budget types:
#   1. Account-level monthly budget with threshold alerts
#   2. Per-service budgets for top spenders (EC2, S3, RDS)
#   3. RI utilisation budget — alerts if RI utilisation drops below target

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

# ---------------------------------------------------------------------------
# SNS Topic for budget alerts
# ---------------------------------------------------------------------------

resource "aws_sns_topic" "budget_alerts" {
  name = "${var.environment}-budget-alerts"
  tags = var.common_tags
}

resource "aws_sns_topic_subscription" "email" {
  for_each = toset(var.alert_email_addresses)

  topic_arn = aws_sns_topic.budget_alerts.arn
  protocol  = "email"
  endpoint  = each.value
}

# ---------------------------------------------------------------------------
# Account-level monthly budget
# ---------------------------------------------------------------------------

resource "aws_budgets_budget" "account_monthly" {
  name         = "${var.environment}-account-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_sns_topic_arns  = [aws_sns_topic.budget_alerts.arn]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_sns_topic_arns  = [aws_sns_topic.budget_alerts.arn]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 110
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_sns_topic_arns  = [aws_sns_topic.budget_alerts.arn]
  }
}

# ---------------------------------------------------------------------------
# Per-service budgets
# ---------------------------------------------------------------------------

locals {
  service_budgets = {
    EC2 = {
      service_name = "Amazon Elastic Compute Cloud - Compute"
      budget_usd   = var.ec2_monthly_budget_usd
    }
    S3 = {
      service_name = "Amazon Simple Storage Service"
      budget_usd   = var.s3_monthly_budget_usd
    }
    RDS = {
      service_name = "Amazon Relational Database Service"
      budget_usd   = var.rds_monthly_budget_usd
    }
  }
}

resource "aws_budgets_budget" "per_service" {
  for_each = { for k, v in local.service_budgets : k => v if v.budget_usd != null }

  name         = "${var.environment}-${lower(each.key)}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(each.value.budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "Service"
    values = [each.value.service_name]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 90
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.budget_alerts.arn]
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "FORECASTED"
    subscriber_sns_topic_arns = [aws_sns_topic.budget_alerts.arn]
  }
}

# ---------------------------------------------------------------------------
# RI Utilisation budget — alert if utilisation drops below target
# ---------------------------------------------------------------------------

resource "aws_budgets_budget" "ri_utilisation" {
  name        = "${var.environment}-ri-utilisation"
  budget_type = "RI_UTILIZATION"
  limit_amount = tostring(var.ri_utilisation_target_pct)
  limit_unit   = "PERCENTAGE"
  time_unit    = "MONTHLY"

  cost_types {
    include_credit             = false
    include_discount           = false
    include_other_subscription = false
    include_recurring          = false
    include_refund             = false
    include_subscription       = true
    include_support            = false
    include_tax                = false
    include_upfront            = false
    use_blended                = false
  }

  notification {
    comparison_operator       = "LESS_THAN"
    threshold                 = var.ri_utilisation_target_pct
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.budget_alerts.arn]
  }
}
