"""
scripts/aws/ri_coverage.py

Analyses Reserved Instance and Savings Plan coverage across the AWS organisation.

Identifies:
  1. On-demand spend that could be covered by existing unused RIs/SPs
  2. Instance families with high on-demand spend that would benefit from new commitments
  3. RI expiry — reservations expiring in the next 60 days with no renewal plan
  4. Wasteful RIs — reserved capacity with < 50% utilisation

Requires Cost Explorer access (management account or delegated billing account).
Read-only.

Usage:
    python scripts/aws/ri_coverage.py \
        --lookback-days 30 \
        --coverage-target 80 \
        --output findings/aws-ri-coverage.json
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, "scripts")
from common.models import Cloud, Finding, FindingsReport, Severity, WasteCategory

logger = logging.getLogger(__name__)


def get_savings_plan_coverage(
    ce_client,
    start: str,
    end: str,
    coverage_target: float,
) -> list[dict]:
    """
    Get Savings Plan coverage by service. Returns services below coverage_target%.
    """
    try:
        response = ce_client.get_savings_plan_coverage(
            TimePeriod={"Start": start, "End": end},
            Granularity="MONTHLY",
            GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
        )
        low_coverage = []
        for group in response.get("SavingsPlansCoverages", []):
            for item in group.get("Coverage", []):
                coverage_pct = float(
                    item.get("CoveragePercentage", {}).get("CoveragePercentage", 0) or 0
                )
                on_demand_cost = float(
                    item.get("OnDemandCost", {}).get("Amount", 0) or 0
                )
                if coverage_pct < coverage_target and on_demand_cost > 100:
                    low_coverage.append({
                        "service": group.get("Attributes", {}).get("SERVICE", "Unknown"),
                        "coverage_pct": round(coverage_pct, 1),
                        "on_demand_cost_usd": round(on_demand_cost, 2),
                        "period_start": start,
                    })
        return low_coverage
    except ClientError as e:
        logger.warning(f"Could not get Savings Plan coverage: {e}")
        return []


def get_ri_coverage(
    ce_client,
    start: str,
    end: str,
    coverage_target: float,
) -> list[dict]:
    """Get RI coverage by instance type family. Returns families below coverage_target%."""
    try:
        response = ce_client.get_reservation_coverage(
            TimePeriod={"Start": start, "End": end},
            Granularity="MONTHLY",
            GroupBy=[
                {"Type": "DIMENSION", "Key": "INSTANCE_TYPE_FAMILY"},
                {"Type": "DIMENSION", "Key": "REGION"},
            ],
        )
        low_coverage = []
        for group in response.get("CoveragesByTime", []):
            for item in group.get("Groups", []):
                attrs = item.get("Attributes", {})
                coverage_pct = float(
                    item.get("Coverage", {}).get("CoverageHours", {}).get("CoverageHoursPercentage", 0) or 0
                )
                on_demand_hours = float(
                    item.get("Coverage", {}).get("CoverageHours", {}).get("OnDemandHours", 0) or 0
                )
                on_demand_cost = float(
                    item.get("Coverage", {}).get("CoverageCost", {}).get("OnDemandCost", 0) or 0
                )
                if coverage_pct < coverage_target and on_demand_cost > 200:
                    low_coverage.append({
                        "instance_family": attrs.get("INSTANCE_TYPE_FAMILY", "Unknown"),
                        "region": attrs.get("REGION", "Unknown"),
                        "coverage_pct": round(coverage_pct, 1),
                        "on_demand_hours": round(on_demand_hours, 0),
                        "on_demand_cost_usd": round(on_demand_cost, 2),
                    })
        return low_coverage
    except ClientError as e:
        logger.warning(f"Could not get RI coverage: {e}")
        return []


def get_expiring_reservations(ec2_client, days_ahead: int = 60) -> list[dict]:
    """Find RIs expiring within days_ahead days."""
    expiring = []
    cutoff = datetime.now(timezone.utc) + timedelta(days=days_ahead)

    try:
        paginator = ec2_client.get_paginator("describe_reserved_instances")
        for page in paginator.paginate(
            Filters=[{"Name": "state", "Values": ["active"]}]
        ):
            for ri in page["ReservedInstances"]:
                end = ri.get("End")
                if end and end.replace(tzinfo=timezone.utc) <= cutoff:
                    expiring.append({
                        "reserved_instance_id": ri["ReservedInstancesId"],
                        "instance_type": ri["InstanceType"],
                        "instance_count": ri["InstanceCount"],
                        "end_date": end.isoformat(),
                        "fixed_price": ri.get("FixedPrice", 0),
                        "usage_price": ri.get("UsagePrice", 0),
                    })
    except ClientError as e:
        logger.warning(f"Could not get reserved instances: {e}")

    return expiring


def get_underutilised_reservations(ce_client, start: str, end: str) -> list[dict]:
    """Find RIs with < 50% utilisation — paying for unused capacity."""
    try:
        response = ce_client.get_reservation_utilization(
            TimePeriod={"Start": start, "End": end},
            Granularity="MONTHLY",
            GroupBy=[{"Type": "DIMENSION", "Key": "SUBSCRIPTION_ID"}],
        )
        underutilised = []
        for group in response.get("UtilizationsByTime", []):
            for item in group.get("Groups", []):
                util_pct = float(
                    item.get("Utilization", {}).get("UtilizationPercentage", 100) or 100
                )
                unused_cost = float(
                    item.get("Utilization", {}).get("UnusedAmortizedUpfrontFeeForBillingPeriod", 0) or 0
                ) + float(
                    item.get("Utilization", {}).get("UnusedRecurringFee", 0) or 0
                )
                if util_pct < 50 and unused_cost > 50:
                    underutilised.append({
                        "subscription_id": item.get("Attributes", {}).get("SUBSCRIPTION_ID", "Unknown"),
                        "utilisation_pct": round(util_pct, 1),
                        "unused_cost_usd": round(unused_cost, 2),
                    })
        return underutilised
    except ClientError as e:
        logger.warning(f"Could not get RI utilisation: {e}")
        return []


def detect_ri_coverage(
    lookback_days: int = 30,
    coverage_target: float = 80.0,
    expiry_warning_days: int = 60,
    profile: Optional[str] = None,
    region: str = "eu-west-1",
) -> FindingsReport:
    """Main detection function for RI/SP coverage gaps."""
    session = boto3.Session(profile_name=profile, region_name=region)
    ce = session.client("ce", region_name="us-east-1")  # Cost Explorer is global
    ec2 = session.client("ec2", region_name=region)
    sts = session.client("sts")

    account_id = sts.get_caller_identity()["Account"]
    report = FindingsReport()

    end_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    logger.info(f"Analysing RI/SP coverage for account {account_id}")
    logger.info(f"Period: {start_date} → {end_date} | Coverage target: {coverage_target}%")

    # -----------------------------------------------------------------------
    # Check 1: Savings Plan coverage gaps
    # -----------------------------------------------------------------------
    sp_gaps = get_savings_plan_coverage(ce, start_date, end_date, coverage_target)
    for gap in sp_gaps:
        # Estimate savings: SP discount is typically 20–40% vs on-demand
        potential_saving = gap["on_demand_cost_usd"] * 0.25  # Conservative 25% discount
        report.add(Finding(
            cloud=Cloud.AWS,
            category=WasteCategory.SAVINGS_PLAN_GAP,
            severity=Finding.severity_from_monthly_waste(potential_saving),
            resource_id=f"savings-plan-gap-{gap['service'].lower().replace(' ', '-')}",
            resource_name=f"Savings Plan gap — {gap['service']}",
            resource_type="savings-plan/coverage",
            region=region,
            account_id=account_id,
            estimated_monthly_waste_usd=round(potential_saving, 2),
            evidence=gap,
            remediation_effort="medium",
            remediation_action=(
                f"Purchase a Compute Savings Plan covering {gap['service']}. "
                f"Current on-demand spend: ${gap['on_demand_cost_usd']:.0f}/month at {gap['coverage_pct']}% coverage. "
                f"Target: {coverage_target}% coverage. See modules/aws/ri-coverage for analysis."
            ),
            remediation_terraform_module="modules/aws/ri-coverage",
            auto_remediable=False,
        ))
        logger.info(f"  SP GAP: {gap['service']} | Coverage: {gap['coverage_pct']}% | Est. saving: ${potential_saving:.0f}/mo")

    # -----------------------------------------------------------------------
    # Check 2: RI coverage gaps by instance family
    # -----------------------------------------------------------------------
    ri_gaps = get_ri_coverage(ce, start_date, end_date, coverage_target)
    for gap in ri_gaps:
        potential_saving = gap["on_demand_cost_usd"] * 0.30  # RI typically 30–40% cheaper
        report.add(Finding(
            cloud=Cloud.AWS,
            category=WasteCategory.RI_COVERAGE_GAP,
            severity=Finding.severity_from_monthly_waste(potential_saving),
            resource_id=f"ri-gap-{gap['instance_family']}-{gap['region']}",
            resource_name=f"RI gap — {gap['instance_family']} in {gap['region']}",
            resource_type="reserved-instance/coverage",
            region=gap["region"],
            account_id=account_id,
            estimated_monthly_waste_usd=round(potential_saving, 2),
            evidence=gap,
            remediation_effort="medium",
            remediation_action=(
                f"Purchase Reserved Instances for {gap['instance_family']} family in {gap['region']}. "
                f"On-demand hours: {gap['on_demand_hours']:.0f}/month at {gap['coverage_pct']}% RI coverage."
            ),
            remediation_terraform_module="modules/aws/ri-coverage",
            auto_remediable=False,
        ))
        logger.info(f"  RI GAP: {gap['instance_family']} ({gap['region']}) | Coverage: {gap['coverage_pct']}% | Est. saving: ${potential_saving:.0f}/mo")

    # -----------------------------------------------------------------------
    # Check 3: Expiring reservations
    # -----------------------------------------------------------------------
    expiring = get_expiring_reservations(ec2, days_ahead=expiry_warning_days)
    for ri in expiring:
        report.add(Finding(
            cloud=Cloud.AWS,
            category=WasteCategory.RI_COVERAGE_GAP,
            severity=Severity.HIGH,  # Always high — missing renewal means unexpected cost spike
            resource_id=ri["reserved_instance_id"],
            resource_name=f"Expiring RI — {ri['instance_type']} x{ri['instance_count']}",
            resource_type="reserved-instance/expiring",
            region=region,
            account_id=account_id,
            estimated_monthly_waste_usd=0,  # Not waste yet — but will become on-demand cost
            evidence=ri,
            remediation_effort="medium",
            remediation_action=(
                f"Reserved Instance {ri['reserved_instance_id']} expires {ri['end_date']}. "
                f"Evaluate whether to renew, convert to Savings Plan, or downsize. "
                f"Action required before expiry to avoid reverting to on-demand pricing."
            ),
            auto_remediable=False,
            notes=f"Expires in < {expiry_warning_days} days. Reverting to on-demand will increase costs immediately.",
        ))
        logger.info(f"  EXPIRING RI: {ri['reserved_instance_id']} | {ri['instance_type']} x{ri['instance_count']} | Expires: {ri['end_date']}")

    # -----------------------------------------------------------------------
    # Check 4: Underutilised reservations
    # -----------------------------------------------------------------------
    underutilised = get_underutilised_reservations(ce, start_date, end_date)
    for ri in underutilised:
        report.add(Finding(
            cloud=Cloud.AWS,
            category=WasteCategory.RI_COVERAGE_GAP,
            severity=Finding.severity_from_monthly_waste(ri["unused_cost_usd"]),
            resource_id=ri["subscription_id"],
            resource_name=f"Underutilised RI — {ri['subscription_id']}",
            resource_type="reserved-instance/underutilised",
            region=region,
            account_id=account_id,
            estimated_monthly_waste_usd=round(ri["unused_cost_usd"], 2),
            evidence=ri,
            remediation_effort="medium",
            remediation_action=(
                f"RI utilisation is {ri['utilisation_pct']}%. "
                f"Options: (1) Modify RI to match actual instance types in use, "
                f"(2) List on RI Marketplace if convertible, "
                f"(3) Consolidate workloads to use reserved capacity."
            ),
            auto_remediable=False,
        ))
        logger.info(f"  UNDERUTILISED RI: {ri['subscription_id']} | Utilisation: {ri['utilisation_pct']}% | Unused cost: ${ri['unused_cost_usd']:.0f}/mo")

    logger.info(
        f"RI/SP analysis complete. Found {len(report.findings)} findings. "
        f"Total estimated waste/opportunity: ${report.total_monthly_waste():.0f}/month"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description="Analyse RI and Savings Plan coverage")
    parser.add_argument("--lookback-days", type=int, default=30)
    parser.add_argument("--coverage-target", type=float, default=80.0,
                        help="Target RI/SP coverage percentage (default: 80)")
    parser.add_argument("--expiry-warning-days", type=int, default=60)
    parser.add_argument("--region", default="eu-west-1")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--output", default="findings/aws-ri-coverage.json")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    report = detect_ri_coverage(
        lookback_days=args.lookback_days,
        coverage_target=args.coverage_target,
        expiry_warning_days=args.expiry_warning_days,
        profile=args.profile,
        region=args.region,
    )

    report.save(args.output)
    print(f"\nFindings saved to: {args.output}")
    print(f"Total findings: {len(report.findings)}")
    print(f"Total estimated opportunity: ${report.total_monthly_waste():,.0f}/month")


if __name__ == "__main__":
    main()
