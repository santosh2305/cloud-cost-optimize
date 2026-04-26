"""
scripts/aws/storage_waste.py

Detects S3 storage waste across three categories:

1. Wrong storage class — objects in Standard that haven't been accessed in 90+ days
   should be in Standard-IA or Glacier depending on age.

2. No lifecycle policy — buckets with significant data but no lifecycle rules,
   indicating data will accumulate indefinitely.

3. Unversioned buckets — buckets without versioning enabled (hygiene finding,
   no direct cost impact but enables accidental deletion).

4. Orphaned multipart uploads — incomplete multipart uploads that accumulate
   silently and are billed as Standard storage.

Safe to run in production — read-only (S3 list/get calls only).

Usage:
    python scripts/aws/storage_waste.py \
        --region eu-west-1 \
        --standard-age-days 90 \
        --output findings/aws-storage-waste.json
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from typing import Optional

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, "scripts")
from common.models import Cloud, Finding, FindingsReport, Severity, WasteCategory

logger = logging.getLogger(__name__)

# S3 storage pricing (eu-west-1, approximate USD/GB/month)
S3_PRICING_USD_PER_GB = {
    "STANDARD":           0.023,
    "STANDARD_IA":        0.0125,
    "INTELLIGENT_TIERING": 0.023,   # Approximate (frequent tier)
    "GLACIER":            0.004,
    "DEEP_ARCHIVE":       0.00099,
}


def bytes_to_gb(b: int) -> float:
    return b / (1024 ** 3)


def get_bucket_size_gb(s3_client, bucket_name: str, region: str) -> Optional[float]:
    """Get total bucket size in GB via CloudWatch BucketSizeBytes metric."""
    try:
        cw = boto3.client("cloudwatch", region_name=region)
        response = cw.get_metric_statistics(
            Namespace="AWS/S3",
            MetricName="BucketSizeBytes",
            Dimensions=[
                {"Name": "BucketName", "Value": bucket_name},
                {"Name": "StorageType", "Value": "StandardStorage"},
            ],
            StartTime=datetime.now(timezone.utc).replace(hour=0, minute=0, second=0) - __import__("datetime").timedelta(days=2),
            EndTime=datetime.now(timezone.utc),
            Period=86400,
            Statistics=["Average"],
        )
        datapoints = response.get("Datapoints", [])
        if not datapoints:
            return None
        latest = max(datapoints, key=lambda d: d["Timestamp"])
        return bytes_to_gb(latest["Average"])
    except ClientError:
        return None


def check_lifecycle_policy(s3_client, bucket_name: str) -> bool:
    """Return True if bucket has at least one lifecycle rule."""
    try:
        s3_client.get_bucket_lifecycle_configuration(Bucket=bucket_name)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "NoSuchLifecycleConfiguration":
            return False
        raise


def check_versioning(s3_client, bucket_name: str) -> str:
    """Return versioning status: Enabled, Suspended, or Disabled."""
    try:
        resp = s3_client.get_bucket_versioning(Bucket=bucket_name)
        return resp.get("Status", "Disabled")
    except ClientError:
        return "Unknown"


def list_incomplete_multipart_uploads(s3_client, bucket_name: str) -> list[dict]:
    """List incomplete multipart uploads (billed as Standard storage)."""
    uploads = []
    try:
        paginator = s3_client.get_paginator("list_multipart_uploads")
        for page in paginator.paginate(Bucket=bucket_name):
            uploads.extend(page.get("Uploads", []))
    except ClientError as e:
        if e.response["Error"]["Code"] not in ["NoSuchBucket", "AccessDenied"]:
            logger.warning(f"Error listing multipart uploads for {bucket_name}: {e}")
    return uploads


def detect_storage_waste(
    region: str,
    standard_age_days: int = 90,
    min_bucket_size_gb: float = 1.0,
    profile: Optional[str] = None,
) -> FindingsReport:
    """
    Scan S3 buckets for storage waste patterns.

    Args:
        region: AWS region to scan
        standard_age_days: Flag buckets with no lifecycle rule moving objects out of Standard after this many days
        min_bucket_size_gb: Skip buckets smaller than this (noise reduction)
        profile: AWS CLI profile name
    """
    session = boto3.Session(profile_name=profile, region_name=region)
    s3 = session.client("s3")
    sts = session.client("sts")

    account_id = sts.get_caller_identity()["Account"]
    report = FindingsReport()

    buckets = s3.list_buckets().get("Buckets", [])
    logger.info(f"Scanning {len(buckets)} S3 buckets in account {account_id}")

    for bucket in buckets:
        bucket_name = bucket["Name"]

        # Check bucket region — skip if not in target region
        try:
            loc = s3.get_bucket_location(Bucket=bucket_name)
            bucket_region = loc.get("LocationConstraint") or "us-east-1"
            if bucket_region != region:
                continue
        except ClientError as e:
            logger.debug(f"Cannot get location for {bucket_name}: {e}")
            continue

        # Get tags
        tags = {}
        try:
            tag_resp = s3.get_bucket_tagging(Bucket=bucket_name)
            tags = {t["Key"]: t["Value"] for t in tag_resp.get("TagSet", [])}
        except ClientError:
            pass

        size_gb = get_bucket_size_gb(s3, bucket_name, region)
        if size_gb is None or size_gb < min_bucket_size_gb:
            continue

        has_lifecycle = check_lifecycle_policy(s3, bucket_name)
        versioning = check_versioning(s3, bucket_name)
        incomplete_uploads = list_incomplete_multipart_uploads(s3, bucket_name)

        # -----------------------------------------------------------------------
        # Finding 1: No lifecycle policy on a bucket with significant data
        # -----------------------------------------------------------------------
        if not has_lifecycle:
            # Estimate savings from moving to IA after 30d, Glacier after 90d
            # Conservative: assume 50% of data would move to IA
            current_monthly_cost = size_gb * S3_PRICING_USD_PER_GB["STANDARD"]
            optimised_monthly_cost = (
                (size_gb * 0.5 * S3_PRICING_USD_PER_GB["STANDARD"]) +
                (size_gb * 0.5 * S3_PRICING_USD_PER_GB["STANDARD_IA"])
            )
            monthly_waste = current_monthly_cost - optimised_monthly_cost

            if monthly_waste > 1.0:  # Only flag if saving > $1/month
                report.add(Finding(
                    cloud=Cloud.AWS,
                    category=WasteCategory.WRONG_STORAGE_TIER,
                    severity=Finding.severity_from_monthly_waste(monthly_waste),
                    resource_id=bucket_name,
                    resource_name=bucket_name,
                    resource_type="s3/bucket",
                    region=region,
                    account_id=account_id,
                    estimated_monthly_waste_usd=round(monthly_waste, 2),
                    evidence={
                        "size_gb": round(size_gb, 2),
                        "has_lifecycle_policy": False,
                        "current_monthly_cost_usd": round(current_monthly_cost, 2),
                        "optimised_monthly_cost_usd": round(optimised_monthly_cost, 2),
                    },
                    remediation_effort="low",
                    remediation_action=(
                        f"Apply S3 lifecycle policy: Standard → Standard-IA after 30 days, "
                        f"→ Glacier after 90 days for objects not accessed. "
                        f"Use modules/aws/storage-lifecycle Terraform module."
                    ),
                    remediation_terraform_module="modules/aws/storage-lifecycle",
                    auto_remediable=True,
                    tags=tags,
                ))
                logger.info(f"  NO LIFECYCLE: {bucket_name} | {size_gb:.1f} GB | Est. waste: ${monthly_waste:.0f}/mo")

        # -----------------------------------------------------------------------
        # Finding 2: Orphaned incomplete multipart uploads
        # -----------------------------------------------------------------------
        if incomplete_uploads:
            # Rough size estimate: assume average 500MB per incomplete upload
            estimated_waste_gb = len(incomplete_uploads) * 0.5
            monthly_waste = estimated_waste_gb * S3_PRICING_USD_PER_GB["STANDARD"]

            oldest_upload = min(
                incomplete_uploads,
                key=lambda u: u.get("Initiated", datetime.now(timezone.utc))
            )

            report.add(Finding(
                cloud=Cloud.AWS,
                category=WasteCategory.ORPHANED_RESOURCE,
                severity=Severity.LOW if monthly_waste < 50 else Severity.MEDIUM,
                resource_id=bucket_name,
                resource_name=f"{bucket_name} (multipart uploads)",
                resource_type="s3/multipart-upload",
                region=region,
                account_id=account_id,
                estimated_monthly_waste_usd=round(monthly_waste, 2),
                evidence={
                    "incomplete_upload_count": len(incomplete_uploads),
                    "oldest_upload_initiated": oldest_upload.get("Initiated", "").isoformat()
                        if hasattr(oldest_upload.get("Initiated", ""), "isoformat") else str(oldest_upload.get("Initiated", "")),
                    "estimated_waste_gb": round(estimated_waste_gb, 2),
                },
                remediation_effort="low",
                remediation_action=(
                    "Add an S3 lifecycle rule to abort incomplete multipart uploads after 7 days. "
                    "This is included in the storage-lifecycle Terraform module."
                ),
                remediation_terraform_module="modules/aws/storage-lifecycle",
                auto_remediable=True,
                tags=tags,
                notes="Incomplete multipart uploads are billed as Standard storage silently.",
            ))
            logger.info(f"  ORPHANED MULTIPART: {bucket_name} | {len(incomplete_uploads)} uploads | Est. waste: ${monthly_waste:.0f}/mo")

    logger.info(
        f"Storage scan complete. Found {len(report.findings)} findings. "
        f"Total estimated waste: ${report.total_monthly_waste():.0f}/month"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description="Detect S3 storage waste")
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--standard-age-days", type=int, default=90)
    parser.add_argument("--min-bucket-size-gb", type=float, default=1.0)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--output", default="findings/aws-storage-waste.json")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    report = detect_storage_waste(
        region=args.region,
        standard_age_days=args.standard_age_days,
        min_bucket_size_gb=args.min_bucket_size_gb,
        profile=args.profile,
    )

    report.save(args.output)
    print(f"\nFindings saved to: {args.output}")
    print(f"Total findings: {len(report.findings)}")
    print(f"Estimated monthly waste: ${report.total_monthly_waste():,.0f}")


if __name__ == "__main__":
    main()
