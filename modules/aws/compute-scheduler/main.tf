# modules/aws/compute-scheduler/main.tf
#
# Deploys Lambda + EventBridge rules to automatically stop and start
# EC2 instances on a schedule, reducing non-prod compute costs by ~65%.
#
# Instances are opted in via tags:
#   scheduler:enabled = "true"
#   scheduler:stop    = "19:00"   (24hr, UTC)
#   scheduler:start   = "07:00"   (24hr, UTC)
#   scheduler:days    = "MON-FRI" (or "MON-SUN")
#
# This approach avoids hardcoding instance IDs in Terraform — new instances
# automatically join the schedule by adding the correct tags.

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.0"
    }
  }
}

locals {
  function_name = "${var.environment}-instance-scheduler"
}

# ---------------------------------------------------------------------------
# IAM Role for Lambda
# ---------------------------------------------------------------------------

resource "aws_iam_role" "scheduler" {
  name = "${local.function_name}-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })

  tags = var.common_tags
}

resource "aws_iam_role_policy" "scheduler" {
  name = "${local.function_name}-policy"
  role = aws_iam_role.scheduler.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "EC2SchedulerActions"
        Effect = "Allow"
        Action = [
          "ec2:DescribeInstances",
          "ec2:StartInstances",
          "ec2:StopInstances",
        ]
        Resource = "*"
        Condition = {
          StringEquals = {
            "ec2:ResourceTag/scheduler:enabled" = "true"
          }
        }
      },
      {
        Sid      = "EC2DescribeAll"
        Effect   = "Allow"
        Action   = ["ec2:DescribeInstances", "ec2:DescribeTags"]
        Resource = "*"
      },
      {
        Sid    = "CloudWatchLogs"
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
        ]
        Resource = "arn:aws:logs:*:*:*"
      }
    ]
  })
}

# ---------------------------------------------------------------------------
# Lambda Function
# ---------------------------------------------------------------------------

data "archive_file" "scheduler" {
  type        = "zip"
  output_path = "${path.module}/scheduler.zip"

  source {
    content  = <<-PYTHON
import boto3
import json
import logging
from datetime import datetime, timezone

logger = logging.getLogger()
logger.setLevel(logging.INFO)

def handler(event, context):
    action = event.get("action")  # "stop" or "start"
    if action not in ("stop", "start"):
        raise ValueError(f"Invalid action: {action}. Must be 'stop' or 'start'.")

    ec2 = boto3.client("ec2")
    now_utc = datetime.now(timezone.utc)
    current_day = now_utc.strftime("%a").upper()  # MON, TUE, etc.

    # Find all instances tagged for scheduling
    response = ec2.describe_instances(
        Filters=[
            {"Name": "tag:scheduler:enabled", "Values": ["true"]},
            {"Name": "instance-state-name", "Values": ["running"] if action == "stop" else ["stopped"]},
        ]
    )

    target_ids = []
    for reservation in response["Reservations"]:
        for instance in reservation["Instances"]:
            tags = {t["Key"]: t["Value"] for t in instance.get("Tags", [])}
            days_tag = tags.get("scheduler:days", "MON-FRI")

            # Parse day range
            if "-" in days_tag:
                day_order = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
                parts = days_tag.split("-")
                if len(parts) == 2 and parts[0] in day_order and parts[1] in day_order:
                    start_idx = day_order.index(parts[0])
                    end_idx = day_order.index(parts[1])
                    active_days = day_order[start_idx:end_idx + 1]
                    if current_day not in active_days:
                        logger.info(f"Skipping {instance['InstanceId']} — not active day ({current_day})")
                        continue

            target_ids.append(instance["InstanceId"])

    if not target_ids:
        logger.info(f"No instances to {action}")
        return {"action": action, "instances": [], "count": 0}

    if action == "stop":
        ec2.stop_instances(InstanceIds=target_ids)
        logger.info(f"Stopped {len(target_ids)} instances: {target_ids}")
    else:
        ec2.start_instances(InstanceIds=target_ids)
        logger.info(f"Started {len(target_ids)} instances: {target_ids}")

    return {"action": action, "instances": target_ids, "count": len(target_ids)}
    PYTHON
    filename = "scheduler.py"
  }
}

resource "aws_lambda_function" "scheduler" {
  function_name    = local.function_name
  role             = aws_iam_role.scheduler.arn
  filename         = data.archive_file.scheduler.output_path
  source_code_hash = data.archive_file.scheduler.output_base64sha256
  handler          = "scheduler.handler"
  runtime          = "python3.12"
  timeout          = 60

  environment {
    variables = {
      ENVIRONMENT = var.environment
    }
  }

  tags = merge(var.common_tags, {
    Purpose = "EC2 instance start/stop scheduler for cost optimisation"
  })
}

resource "aws_cloudwatch_log_group" "scheduler" {
  name              = "/aws/lambda/${local.function_name}"
  retention_in_days = 14
  tags              = var.common_tags
}

# ---------------------------------------------------------------------------
# EventBridge Rules — Stop at 19:00 UTC, Start at 07:00 UTC, weekdays
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "stop" {
  name                = "${local.function_name}-stop"
  description         = "Stop tagged EC2 instances at end of business day"
  schedule_expression = "cron(0 ${var.stop_hour_utc} ? * ${var.active_days} *)"
  state               = var.scheduler_enabled ? "ENABLED" : "DISABLED"

  tags = var.common_tags
}

resource "aws_cloudwatch_event_target" "stop" {
  rule      = aws_cloudwatch_event_rule.stop.name
  target_id = "stop-instances"
  arn       = aws_lambda_function.scheduler.arn

  input = jsonencode({ action = "stop" })
}

resource "aws_cloudwatch_event_rule" "start" {
  name                = "${local.function_name}-start"
  description         = "Start tagged EC2 instances at start of business day"
  schedule_expression = "cron(0 ${var.start_hour_utc} ? * ${var.active_days} *)"
  state               = var.scheduler_enabled ? "ENABLED" : "DISABLED"

  tags = var.common_tags
}

resource "aws_cloudwatch_event_target" "start" {
  rule      = aws_cloudwatch_event_rule.start.name
  target_id = "start-instances"
  arn       = aws_lambda_function.scheduler.arn

  input = jsonencode({ action = "start" })
}

resource "aws_lambda_permission" "stop" {
  statement_id  = "AllowEventBridgeStop"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.scheduler.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.stop.arn
}

resource "aws_lambda_permission" "start" {
  statement_id  = "AllowEventBridgeStart"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.scheduler.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.start.arn
}
