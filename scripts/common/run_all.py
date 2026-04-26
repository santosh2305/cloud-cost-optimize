"""
scripts/common/run_all.py

Orchestrates all detection scripts and merges findings into a single report.

Usage:
    # AWS only
    python scripts/common/run_all.py --cloud aws --aws-region eu-west-1

    # Azure only
    python scripts/common/run_all.py --cloud azure --azure-subscription-id <sub-id>

    # Both clouds
    python scripts/common/run_all.py --cloud all \
        --aws-region eu-west-1 \
        --azure-subscription-id <sub-id>
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime

sys.path.insert(0, "scripts")

logger = logging.getLogger(__name__)


def run_aws_checks(
    region: str,
    profile: str | None,
    output_dir: str,
    cpu_threshold: float,
    network_threshold_mb: float,
    lookback_days: int,
) -> list:
    from aws.idle_compute import detect_idle_compute
    from aws.storage_waste import detect_storage_waste
    from aws.ri_coverage import detect_ri_coverage

    all_findings = []

    logger.info("=== Running AWS: Idle Compute check ===")
    r = detect_idle_compute(
        region=region,
        lookback_days=lookback_days,
        cpu_threshold=cpu_threshold,
        network_threshold_mb_hr=network_threshold_mb,
        profile=profile,
    )
    r.save(os.path.join(output_dir, "aws-idle-compute.json"))
    all_findings.extend(r.findings)

    logger.info("=== Running AWS: Storage Waste check ===")
    r = detect_storage_waste(region=region, profile=profile)
    r.save(os.path.join(output_dir, "aws-storage-waste.json"))
    all_findings.extend(r.findings)

    logger.info("=== Running AWS: RI/SP Coverage check ===")
    r = detect_ri_coverage(region=region, profile=profile)
    r.save(os.path.join(output_dir, "aws-ri-coverage.json"))
    all_findings.extend(r.findings)

    return all_findings


def run_azure_checks(
    subscription_id: str,
    output_dir: str,
    cpu_threshold: float,
    network_threshold_mb: float,
    lookback_days: int,
) -> list:
    from azure.idle_compute import detect_idle_compute

    all_findings = []

    logger.info("=== Running Azure: Idle Compute check ===")
    r = detect_idle_compute(
        subscription_id=subscription_id,
        lookback_days=lookback_days,
        cpu_threshold=cpu_threshold,
        network_threshold_mb_hr=network_threshold_mb,
    )
    r.save(os.path.join(output_dir, "azure-idle-compute.json"))
    all_findings.extend(r.findings)

    return all_findings


def main():
    parser = argparse.ArgumentParser(description="Run all cloud cost detection checks")
    parser.add_argument("--cloud", choices=["aws", "azure", "all"], required=True)
    parser.add_argument("--aws-region", default="eu-west-1")
    parser.add_argument("--aws-profile", default=None)
    parser.add_argument("--azure-subscription-id", default=None)
    parser.add_argument("--lookback-days", type=int, default=14)
    parser.add_argument("--cpu-threshold", type=float, default=5.0)
    parser.add_argument("--network-threshold-mb", type=float, default=5.0)
    parser.add_argument("--output-dir", default=None,
                        help="Output directory (default: findings/YYYY-MM-DD)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    run_date = datetime.utcnow().strftime("%Y-%m-%d")
    output_dir = args.output_dir or os.path.join("findings", run_date)
    os.makedirs(output_dir, exist_ok=True)

    logger.info(f"Output directory: {output_dir}")

    all_findings = []

    if args.cloud in ("aws", "all"):
        all_findings.extend(run_aws_checks(
            region=args.aws_region,
            profile=args.aws_profile,
            output_dir=output_dir,
            cpu_threshold=args.cpu_threshold,
            network_threshold_mb=args.network_threshold_mb,
            lookback_days=args.lookback_days,
        ))

    if args.cloud in ("azure", "all"):
        if not args.azure_subscription_id:
            logger.error("--azure-subscription-id required for Azure checks")
            sys.exit(1)
        all_findings.extend(run_azure_checks(
            subscription_id=args.azure_subscription_id,
            output_dir=output_dir,
            cpu_threshold=args.cpu_threshold,
            network_threshold_mb=args.network_threshold_mb,
            lookback_days=args.lookback_days,
        ))

    total_waste = sum(f.estimated_monthly_waste_usd for f in all_findings)

    print(f"\n{'='*60}")
    print(f"SCAN COMPLETE")
    print(f"{'='*60}")
    print(f"Findings:              {len(all_findings)}")
    print(f"Est. monthly waste:    ${total_waste:,.0f}")
    print(f"Est. annual waste:     ${total_waste * 12:,.0f}")
    print(f"Output directory:      {output_dir}")
    print(f"")
    print(f"Next step: Generate report")
    print(f"  python scripts/common/reporter.py --input {output_dir} --output {output_dir}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
