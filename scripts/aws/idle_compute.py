"""
scripts/aws/idle_compute.py

Detects EC2 instances with sustained low CPU and/or network utilisation,
indicating idle or massively oversized instances.

Detection logic:
  - Queries CloudWatch for CPUUtilization and NetworkIn over the lookback period
  - Flags instances where avg CPU < cpu_threshold AND avg NetworkIn < network_threshold_mb_hr
  - Enriches with instance type, pricing estimate, and tags

Safe to run in production — read-only (CloudWatch + EC2 describe calls only).

Usage:
    python scripts/aws/idle_compute.py \
        --region eu-west-1 \
        --lookback-days 14 \
        --cpu-threshold 5.0 \
        --network-threshold-mb 5.0 \
        --output findings/aws-idle-compute.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

import boto3
from botocore.exceptions import ClientError

# Allow running from repo root
sys.path.insert(0, "scripts")
from common.models import Cloud, Finding, FindingsReport, Severity, WasteCategory

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# EC2 on-demand pricing (eu-west-1, Linux, approximate).
# In production, use the AWS Price List API instead of this static map.
# ---------------------------------------------------------------------------
EC2_HOURLY_PRICE_USD = {
    "t3.micro":    0.0116,
    "t3.small":    0.0232,
    "t3.medium":   0.0464,
    "t3.large":    0.0928,
    "t3.xlarge":   0.1856,
    "t3.2xlarge":  0.3712,
    "m5.large":    0.111,
    "m5.xlarge":   0.222,
    "m5.2xlarge":  0.444,
    "m5.4xlarge":  0.888,
    "m5.8xlarge":  1.776,
    "m5.12xlarge": 2.664,
    "r5.large":    0.148,
    "r5.xlarge":   0.296,
    "r5.2xlarge":  0.592,
    "r5.4xlarge":  1.184,
    "c5.large":    0.097,
    "c5.xlarge":   0.194,
    "c5.2xlarge":  0.388,
    "c5.4xlarge":  0.776,
}

HOURS_PER_MONTH = 730


def get_metric_average(
    cw_client,
    instance_id: str,
    metric_name: str,
    namespace: str,
    start_time: datetime,
    end_time: datetime,
    period_seconds: int = 86400,  # Daily data points
    stat: str = "Average",
) -> Optional[float]:
    """Return the average of a CloudWatch metric over the time window, or None if no data."""
    try:
        response = cw_client.get_metric_statistics(
            Namespace=namespace,
            MetricName=metric_name,
            Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
            StartTime=start_time,
            EndTime=end_time,
            Period=period_seconds,
            Statistics=[stat],
        )
        datapoints = response.get("Datapoints", [])
        if not datapoints:
            return None
        return sum(d[stat] for d in datapoints) / len(datapoints)
    except ClientError as e:
        logger.warning(f"CloudWatch error for {instance_id}/{metric_name}: {e}")
        return None


def estimate_monthly_cost(instance_type: str) -> float:
    """Estimate monthly on-demand cost for an instance type."""
    hourly = EC2_HOURLY_PRICE_USD.get(instance_type)
    if hourly is None:
        # Unknown type — use a conservative estimate
        logger.debug(f"No price data for {instance_type}, using default $0.10/hr")
        hourly = 0.10
    return hourly * HOURS_PER_MONTH


def detect_idle_compute(
    region: str,
    lookback_days: int = 14,
    cpu_threshold: float = 5.0,
    network_threshold_mb_hr: float = 5.0,
    profile: Optional[str] = None,
) -> FindingsReport:
    """
    Main detection function. Returns a FindingsReport with all idle EC2 findings.

    Args:
        region: AWS region to scan
        lookback_days: How many days of CloudWatch history to analyse
        cpu_threshold: Flag instances with avg CPU below this percentage
        network_threshold_mb_hr: Flag instances with avg NetworkIn below this MB/hr
        profile: AWS CLI profile name (optional)
    """
    session = boto3.Session(profile_name=profile, region_name=region)
    ec2 = session.client("ec2")
    cw = session.client("cloudwatch")
    sts = session.client("sts")

    account_id = sts.get_caller_identity()["Account"]
    report = FindingsReport()

    end_time = datetime.now(timezone.utc)
    start_time = end_time - timedelta(days=lookback_days)

    logger.info(f"Scanning EC2 instances in {region} (account {account_id})")
    logger.info(f"Lookback: {lookback_days} days | CPU threshold: {cpu_threshold}% | Network threshold: {network_threshold_mb_hr} MB/hr")

    # Get all running instances
    paginator = ec2.get_paginator("describe_instances")
    instances = []
    for page in paginator.paginate(
        Filters=[{"Name": "instance-state-name", "Values": ["running"]}]
    ):
        for reservation in page["Reservations"]:
            instances.extend(reservation["Instances"])

    logger.info(f"Found {len(instances)} running instances")

    for instance in instances:
        instance_id = instance["InstanceId"]
        instance_type = instance["InstanceType"]
        launch_time = instance.get("LaunchTime")
        tags = {t["Key"]: t["Value"] for t in instance.get("Tags", [])}
        name = tags.get("Name", instance_id)

        # Skip instances that haven't been running long enough for meaningful data
        if launch_time and (end_time - launch_time.replace(tzinfo=timezone.utc)).days < 3:
            logger.debug(f"Skipping {instance_id} — launched < 3 days ago")
            continue

        avg_cpu = get_metric_average(
            cw, instance_id, "CPUUtilization", "AWS/EC2", start_time, end_time
        )
        avg_network_in_bytes = get_metric_average(
            cw, instance_id, "NetworkIn", "AWS/EC2", start_time, end_time
        )

        if avg_cpu is None:
            logger.debug(f"No CPU data for {instance_id} — skipping")
            continue

        avg_network_mb_hr = (
            (avg_network_in_bytes / (1024 * 1024)) / 24
            if avg_network_in_bytes is not None
            else None
        )

        is_idle_cpu = avg_cpu < cpu_threshold
        is_idle_network = (
            avg_network_mb_hr is not None and avg_network_mb_hr < network_threshold_mb_hr
        )

        if not (is_idle_cpu and is_idle_network):
            continue

        monthly_cost = estimate_monthly_cost(instance_type)
        # If idle, the full monthly cost is waste (we flag stopping, not rightsizing here)
        monthly_waste = monthly_cost

        severity = Finding.severity_from_monthly_waste(monthly_waste)

        finding = Finding(
            cloud=Cloud.AWS,
            category=WasteCategory.IDLE_COMPUTE,
            severity=severity,
            resource_id=instance_id,
            resource_name=name,
            resource_type=f"ec2/{instance_type}",
            region=region,
            account_id=account_id,
            estimated_monthly_waste_usd=round(monthly_waste, 2),
            evidence={
                "avg_cpu_percent": round(avg_cpu, 2),
                "avg_network_in_mb_hr": round(avg_network_mb_hr, 2) if avg_network_mb_hr else None,
                "lookback_days": lookback_days,
                "cpu_threshold": cpu_threshold,
                "network_threshold_mb_hr": network_threshold_mb_hr,
                "launch_time": launch_time.isoformat() if launch_time else None,
            },
            remediation_effort="low",
            remediation_action=(
                f"Stop instance during off-hours using compute-scheduler module. "
                f"If permanently idle, terminate after confirming with workload owner."
            ),
            remediation_terraform_module="modules/aws/compute-scheduler",
            auto_remediable=False,  # Always requires human confirmation before stop/terminate
            tags=tags,
        )

        report.add(finding)
        logger.info(
            f"  IDLE: {instance_id} ({name}) | {instance_type} | "
            f"CPU: {avg_cpu:.1f}% | Net: {avg_network_mb_hr:.1f} MB/hr | "
            f"Est. waste: ${monthly_waste:.0f}/mo"
        )

    logger.info(
        f"Detection complete. Found {len(report.findings)} idle instances. "
        f"Total estimated waste: ${report.total_monthly_waste():.0f}/month"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description="Detect idle EC2 instances")
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--lookback-days", type=int, default=14)
    parser.add_argument("--cpu-threshold", type=float, default=5.0)
    parser.add_argument("--network-threshold-mb", type=float, default=5.0)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--output", default="findings/aws-idle-compute.json")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    report = detect_idle_compute(
        region=args.region,
        lookback_days=args.lookback_days,
        cpu_threshold=args.cpu_threshold,
        network_threshold_mb_hr=args.network_threshold_mb,
        profile=args.profile,
    )

    report.save(args.output)
    print(f"\nFindings saved to: {args.output}")
    print(f"Total findings: {len(report.findings)}")
    print(f"Estimated monthly waste: ${report.total_monthly_waste():,.0f}")


if __name__ == "__main__":
    main()
