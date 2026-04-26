"""
scripts/common/reporter.py

Converts raw findings JSON into:
  1. CSV — machine-readable, suitable for spreadsheet review
  2. Executive summary Markdown — suitable for leadership / FinOps review

Usage:
    python scripts/common/reporter.py \
        --input findings/2024-06-01/ \
        --output findings/2024-06-01/
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import logging
import os
from datetime import datetime

from models import Cloud, FindingsReport, Severity, WasteCategory

logger = logging.getLogger(__name__)


SEVERITY_ORDER = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
    Severity.INFO: 4,
}

CATEGORY_LABELS = {
    WasteCategory.IDLE_COMPUTE:       "Idle Compute",
    WasteCategory.OVERSIZED_COMPUTE:  "Oversized Compute",
    WasteCategory.WRONG_STORAGE_TIER: "Wrong Storage Tier",
    WasteCategory.ORPHANED_RESOURCE:  "Orphaned Resource",
    WasteCategory.RI_COVERAGE_GAP:    "RI Coverage Gap",
    WasteCategory.SAVINGS_PLAN_GAP:   "Savings Plan Gap",
    WasteCategory.UNTAGGED_RESOURCE:  "Untagged Resource",
}


def load_all_findings(directory: str) -> FindingsReport:
    """Load and merge all findings JSON files from a directory."""
    merged = FindingsReport()
    pattern = os.path.join(directory, "*.json")
    files = glob.glob(pattern)

    if not files:
        logger.warning(f"No findings JSON files found in {directory}")
        return merged

    for path in files:
        try:
            report = FindingsReport.load(path)
            for finding in report.findings:
                merged.add(finding)
            logger.info(f"Loaded {len(report.findings)} findings from {path}")
        except Exception as e:
            logger.warning(f"Could not load {path}: {e}")

    return merged


def write_csv(report: FindingsReport, output_path: str) -> None:
    """Write findings to CSV, sorted by severity then monthly waste descending."""
    sorted_findings = sorted(
        report.findings,
        key=lambda f: (SEVERITY_ORDER[f.severity], -f.estimated_monthly_waste_usd),
    )

    fieldnames = [
        "severity",
        "cloud",
        "category",
        "resource_name",
        "resource_id",
        "resource_type",
        "region",
        "account_id",
        "estimated_monthly_waste_usd",
        "estimated_annual_waste_usd",
        "remediation_effort",
        "remediation_action",
        "remediation_terraform_module",
        "auto_remediable",
        "detected_at",
        "notes",
    ]

    with open(output_path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for f in sorted_findings:
            writer.writerow({
                "severity": f.severity.value.upper(),
                "cloud": f.cloud.value.upper(),
                "category": CATEGORY_LABELS.get(f.category, f.category.value),
                "resource_name": f.resource_name,
                "resource_id": f.resource_id,
                "resource_type": f.resource_type,
                "region": f.region,
                "account_id": f.account_id,
                "estimated_monthly_waste_usd": f"${f.estimated_monthly_waste_usd:,.2f}",
                "estimated_annual_waste_usd": f"${f.annual_waste_usd:,.2f}",
                "remediation_effort": f.remediation_effort,
                "remediation_action": f.remediation_action,
                "remediation_terraform_module": f.remediation_terraform_module,
                "auto_remediable": "Yes" if f.auto_remediable else "No",
                "detected_at": f.detected_at,
                "notes": f.notes,
            })

    logger.info(f"CSV written to {output_path} ({len(sorted_findings)} rows)")


def write_executive_summary(report: FindingsReport, output_path: str, run_date: str) -> None:
    """Write an executive-friendly Markdown summary."""
    total_monthly = report.total_monthly_waste()
    total_annual = total_monthly * 12
    by_severity = report.by_severity()
    by_category = report.by_category()
    by_cloud = report.by_cloud()

    critical_findings = by_severity[Severity.CRITICAL]
    high_findings = by_severity[Severity.HIGH]

    lines = [
        f"# Cloud Cost Optimisation — Findings Report",
        f"",
        f"**Generated:** {run_date}  ",
        f"**Total Findings:** {len(report.findings)}  ",
        f"**Estimated Monthly Waste:** ${total_monthly:,.0f}  ",
        f"**Estimated Annual Waste:** ${total_annual:,.0f}  ",
        f"",
        f"---",
        f"",
        f"## Executive Summary",
        f"",
        f"The automated cost scan identified **${total_monthly:,.0f}/month** in cloud spend waste "
        f"across AWS and Azure. At current run rates, this represents **${total_annual:,.0f}/year** "
        f"in recoverable spend. The majority of savings ({_top_category_pct(by_category, total_monthly)}) "
        f"come from idle compute and storage tier misalignment — both are low-effort to remediate.",
        f"",
        f"---",
        f"",
        f"## Findings by Severity",
        f"",
        f"| Severity | Count | Est. Monthly Waste |",
        f"|---|---|---|",
    ]

    for severity in [Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM, Severity.LOW, Severity.INFO]:
        findings = by_severity[severity]
        if not findings:
            continue
        waste = sum(f.estimated_monthly_waste_usd for f in findings)
        lines.append(f"| {severity.value.upper()} | {len(findings)} | ${waste:,.0f} |")

    lines += [
        f"",
        f"---",
        f"",
        f"## Findings by Category",
        f"",
        f"| Category | Findings | Est. Monthly Waste | Avg. Remediation Effort |",
        f"|---|---|---|---|",
    ]

    for category, findings in sorted(
        by_category.items(),
        key=lambda x: -sum(f.estimated_monthly_waste_usd for f in x[1])
    ):
        if not findings:
            continue
        waste = sum(f.estimated_monthly_waste_usd for f in findings)
        efforts = [f.remediation_effort for f in findings]
        avg_effort = max(set(efforts), key=efforts.count)
        label = CATEGORY_LABELS.get(category, category.value)
        lines.append(f"| {label} | {len(findings)} | ${waste:,.0f} | {avg_effort.capitalize()} |")

    lines += [
        f"",
        f"---",
        f"",
        f"## Findings by Cloud",
        f"",
        f"| Cloud | Findings | Est. Monthly Waste |",
        f"|---|---|---|",
    ]

    for cloud, findings in by_cloud.items():
        if not findings:
            continue
        waste = sum(f.estimated_monthly_waste_usd for f in findings)
        lines.append(f"| {cloud.value.upper()} | {len(findings)} | ${waste:,.0f} |")

    if critical_findings or high_findings:
        lines += [
            f"",
            f"---",
            f"",
            f"## Critical & High Priority Findings",
            f"",
            f"These require attention within the next sprint.",
            f"",
        ]
        for f in sorted(
            critical_findings + high_findings,
            key=lambda x: -x.estimated_monthly_waste_usd
        ):
            lines += [
                f"### {f.resource_name}",
                f"",
                f"- **Cloud:** {f.cloud.value.upper()}",
                f"- **Severity:** {f.severity.value.upper()}",
                f"- **Category:** {CATEGORY_LABELS.get(f.category, f.category.value)}",
                f"- **Region:** {f.region}",
                f"- **Est. Monthly Waste:** ${f.estimated_monthly_waste_usd:,.0f}",
                f"- **Remediation Effort:** {f.remediation_effort.capitalize()}",
                f"- **Action:** {f.remediation_action}",
                f"",
            ]

    lines += [
        f"---",
        f"",
        f"## Recommended Remediation Order",
        f"",
        f"Prioritised by effort-to-savings ratio:",
        f"",
        f"1. **Apply S3/Blob lifecycle policies** — Low effort, immediate saving on storage costs.",
        f"2. **Deploy compute scheduler** — Stop dev/staging instances outside business hours (typically 7pm–7am + weekends). ~65% compute cost reduction on non-prod.",
        f"3. **Delete orphaned disks** — Confirm with workload owners, then delete. One-time saving.",
        f"4. **Purchase Savings Plans** — After compute scheduler is in place, right-size the commitment level based on new baseline.",
        f"5. **Right-size oversized instances** — Requires load testing validation. Higher effort, significant saving.",
        f"",
        f"---",
        f"",
        f"## Next Steps",
        f"",
        f"- [ ] Review full findings in `cost-findings.csv`",
        f"- [ ] Platform team to apply `modules/aws/storage-lifecycle` and `modules/azure/storage-lifecycle`",
        f"- [ ] Workload owners to confirm idle instance list before scheduler deployment",
        f"- [ ] FinOps team to review RI/SP coverage gaps and initiate commitment purchases",
        f"- [ ] Schedule follow-up scan in 30 days to measure remediation impact",
        f"",
        f"---",
        f"",
        f"*Generated by cloud-cost-optimizer. Findings are estimates based on CloudWatch/Azure Monitor metrics and list pricing. Actual savings may vary.*",
    ]

    with open(output_path, "w") as fh:
        fh.write("\n".join(lines))

    logger.info(f"Executive summary written to {output_path}")


def _top_category_pct(by_category, total_monthly) -> str:
    """Return a human-readable string describing the top category."""
    if total_monthly == 0:
        return "N/A"
    top = max(
        by_category.items(),
        key=lambda x: sum(f.estimated_monthly_waste_usd for f in x[1])
    )
    waste = sum(f.estimated_monthly_waste_usd for f in top[1])
    pct = (waste / total_monthly) * 100
    label = CATEGORY_LABELS.get(top[0], top[0].value)
    return f"{pct:.0f}% from {label}"


def main():
    parser = argparse.ArgumentParser(description="Generate cost findings report")
    parser.add_argument("--input", required=True, help="Directory containing findings JSON files")
    parser.add_argument("--output", required=True, help="Directory to write report files")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    os.makedirs(args.output, exist_ok=True)

    report = load_all_findings(args.input)

    if not report.findings:
        print("No findings to report.")
        return

    run_date = datetime.utcnow().strftime("%Y-%m-%d")

    csv_path = os.path.join(args.output, "cost-findings.csv")
    summary_path = os.path.join(args.output, "executive-summary.md")

    write_csv(report, csv_path)
    write_executive_summary(report, summary_path, run_date)

    print(f"\nReport generated:")
    print(f"  CSV:              {csv_path}")
    print(f"  Executive summary: {summary_path}")
    print(f"\nTotal findings: {len(report.findings)}")
    print(f"Estimated monthly waste: ${report.total_monthly_waste():,.0f}")
    print(f"Estimated annual waste:  ${report.total_monthly_waste() * 12:,.0f}")


if __name__ == "__main__":
    main()
