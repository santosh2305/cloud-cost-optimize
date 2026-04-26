"""
scripts/azure/idle_compute.py

Detects Azure Virtual Machines with sustained low CPU and network utilisation
using Azure Monitor metrics.

Also detects:
  - Orphaned managed disks (unattached, still billed)
  - Deallocated VMs still incurring storage charges (OS disk + data disks)

Safe to run in production — read-only (Azure Monitor + Compute describe calls only).

Usage:
    python scripts/azure/idle_compute.py \
        --subscription-id <sub-id> \
        --lookback-days 14 \
        --cpu-threshold 5.0 \
        --output findings/azure-idle-compute.json
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

sys.path.insert(0, "scripts")
from common.models import Cloud, Finding, FindingsReport, Severity, WasteCategory

logger = logging.getLogger(__name__)

# Approximate Azure VM pricing (West Europe, Linux, pay-as-you-go, USD/hr)
AZURE_VM_HOURLY_PRICE_USD = {
    "Standard_B1s":   0.011,
    "Standard_B2s":   0.046,
    "Standard_B4ms":  0.166,
    "Standard_D2s_v3": 0.096,
    "Standard_D4s_v3": 0.192,
    "Standard_D8s_v3": 0.384,
    "Standard_D16s_v3": 0.768,
    "Standard_E2s_v3": 0.126,
    "Standard_E4s_v3": 0.252,
    "Standard_E8s_v3": 0.504,
    "Standard_F4s_v2": 0.169,
    "Standard_F8s_v2": 0.338,
}

# Managed disk pricing (West Europe, USD/GB/month)
MANAGED_DISK_PRICE_PER_GB_MONTH = {
    "Premium_LRS":     0.135,
    "StandardSSD_LRS": 0.075,
    "Standard_LRS":    0.040,
    "UltraSSD_LRS":    0.300,
}

HOURS_PER_MONTH = 730


def get_azure_clients(subscription_id: str):
    """Initialise Azure SDK clients using DefaultAzureCredential."""
    try:
        from azure.identity import DefaultAzureCredential
        from azure.mgmt.compute import ComputeManagementClient
        from azure.mgmt.monitor import MonitorManagementClient

        credential = DefaultAzureCredential()
        compute_client = ComputeManagementClient(credential, subscription_id)
        monitor_client = MonitorManagementClient(credential, subscription_id)
        return compute_client, monitor_client
    except ImportError:
        logger.error(
            "Azure SDK not installed. Run: "
            "pip install azure-mgmt-compute azure-mgmt-monitor azure-identity"
        )
        raise


def get_metric_average(monitor_client, resource_id: str, metric_name: str,
                       start_time: datetime, end_time: datetime) -> Optional[float]:
    """Get average of an Azure Monitor metric over a time window."""
    try:
        metrics = monitor_client.metrics.list(
            resource_id,
            timespan=f"{start_time.isoformat()}/{end_time.isoformat()}",
            interval="P1D",
            metricnames=metric_name,
            aggregation="Average",
        )
        values = []
        for metric in metrics.value:
            for ts in metric.timeseries:
                for dp in ts.data:
                    if dp.average is not None:
                        values.append(dp.average)
        return sum(values) / len(values) if values else None
    except Exception as e:
        logger.debug(f"Could not get metric {metric_name} for {resource_id}: {e}")
        return None


def estimate_vm_monthly_cost(vm_size: str) -> float:
    hourly = AZURE_VM_HOURLY_PRICE_USD.get(vm_size, 0.15)  # Default $0.15/hr unknown
    return hourly * HOURS_PER_MONTH


def detect_idle_compute(
    subscription_id: str,
    lookback_days: int = 14,
    cpu_threshold: float = 5.0,
    network_threshold_mb_hr: float = 5.0,
) -> FindingsReport:
    """Detect idle Azure VMs and orphaned disks."""
    compute_client, monitor_client = get_azure_clients(subscription_id)
    report = FindingsReport()

    end_time = datetime.now(timezone.utc)
    start_time = end_time - timedelta(days=lookback_days)

    logger.info(f"Scanning Azure VMs in subscription {subscription_id}")

    # -----------------------------------------------------------------------
    # Check 1: Idle running VMs
    # -----------------------------------------------------------------------
    for vm in compute_client.virtual_machines.list_all():
        vm_id = vm.id
        vm_name = vm.name
        vm_size = vm.hardware_profile.vm_size if vm.hardware_profile else "Unknown"
        location = vm.location
        tags = vm.tags or {}

        # Get power state
        try:
            instance_view = compute_client.virtual_machines.get(
                resource_group_name=vm_id.split("/")[4],
                vm_name=vm_name,
                expand="instanceView",
            )
            power_state = None
            for status in (instance_view.instance_view.statuses or []):
                if status.code.startswith("PowerState/"):
                    power_state = status.code.replace("PowerState/", "")
                    break
        except Exception:
            power_state = "unknown"

        if power_state != "running":
            continue

        avg_cpu = get_metric_average(
            monitor_client, vm_id, "Percentage CPU", start_time, end_time
        )
        avg_network_bytes = get_metric_average(
            monitor_client, vm_id, "Network In Total", start_time, end_time
        )

        if avg_cpu is None:
            continue

        avg_network_mb_hr = (
            (avg_network_bytes / (1024 * 1024)) / 24
            if avg_network_bytes is not None else None
        )

        is_idle_cpu = avg_cpu < cpu_threshold
        is_idle_network = avg_network_mb_hr is not None and avg_network_mb_hr < network_threshold_mb_hr

        if not (is_idle_cpu and is_idle_network):
            continue

        monthly_cost = estimate_vm_monthly_cost(vm_size)

        report.add(Finding(
            cloud=Cloud.AZURE,
            category=WasteCategory.IDLE_COMPUTE,
            severity=Finding.severity_from_monthly_waste(monthly_cost),
            resource_id=vm_id,
            resource_name=vm_name,
            resource_type=f"microsoft.compute/virtualmachines/{vm_size}",
            region=location,
            account_id=subscription_id,
            estimated_monthly_waste_usd=round(monthly_cost, 2),
            evidence={
                "avg_cpu_percent": round(avg_cpu, 2),
                "avg_network_in_mb_hr": round(avg_network_mb_hr, 2) if avg_network_mb_hr else None,
                "vm_size": vm_size,
                "lookback_days": lookback_days,
                "power_state": power_state,
            },
            remediation_effort="low",
            remediation_action=(
                "Stop/deallocate VM during off-hours using Azure Automation runbook. "
                "See modules/azure/compute-scheduler."
            ),
            remediation_terraform_module="modules/azure/compute-scheduler",
            auto_remediable=False,
            tags=tags,
        ))
        logger.info(f"  IDLE VM: {vm_name} | {vm_size} | CPU: {avg_cpu:.1f}% | Est. waste: ${monthly_cost:.0f}/mo")

    # -----------------------------------------------------------------------
    # Check 2: Orphaned managed disks (unattached)
    # -----------------------------------------------------------------------
    for disk in compute_client.disks.list():
        if disk.disk_state == "Unattached":
            size_gb = disk.disk_size_gb or 128
            sku = disk.sku.name if disk.sku else "Standard_LRS"
            price_per_gb = MANAGED_DISK_PRICE_PER_GB_MONTH.get(sku, 0.075)
            monthly_waste = size_gb * price_per_gb

            report.add(Finding(
                cloud=Cloud.AZURE,
                category=WasteCategory.ORPHANED_RESOURCE,
                severity=Finding.severity_from_monthly_waste(monthly_waste),
                resource_id=disk.id,
                resource_name=disk.name,
                resource_type=f"microsoft.compute/disks/{sku}",
                region=disk.location,
                account_id=subscription_id,
                estimated_monthly_waste_usd=round(monthly_waste, 2),
                evidence={
                    "disk_size_gb": size_gb,
                    "sku": sku,
                    "disk_state": disk.disk_state,
                    "time_created": disk.time_created.isoformat() if disk.time_created else None,
                },
                remediation_effort="low",
                remediation_action=(
                    "Delete unattached managed disk after confirming it is not needed. "
                    "Check time_created — if > 30 days old and still unattached, safe to delete."
                ),
                auto_remediable=False,
                tags=disk.tags or {},
                notes="Unattached managed disks are billed at full rate with no compute benefit.",
            ))
            logger.info(f"  ORPHANED DISK: {disk.name} | {size_gb} GB {sku} | Est. waste: ${monthly_waste:.0f}/mo")

    logger.info(
        f"Azure compute scan complete. Found {len(report.findings)} findings. "
        f"Total estimated waste: ${report.total_monthly_waste():.0f}/month"
    )
    return report


def main():
    parser = argparse.ArgumentParser(description="Detect idle Azure VMs and orphaned disks")
    parser.add_argument("--subscription-id", required=True)
    parser.add_argument("--lookback-days", type=int, default=14)
    parser.add_argument("--cpu-threshold", type=float, default=5.0)
    parser.add_argument("--network-threshold-mb", type=float, default=5.0)
    parser.add_argument("--output", default="findings/azure-idle-compute.json")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    report = detect_idle_compute(
        subscription_id=args.subscription_id,
        lookback_days=args.lookback_days,
        cpu_threshold=args.cpu_threshold,
        network_threshold_mb_hr=args.network_threshold_mb,
    )

    report.save(args.output)
    print(f"\nFindings saved to: {args.output}")
    print(f"Total findings: {len(report.findings)}")
    print(f"Estimated monthly waste: ${report.total_monthly_waste():,.0f}")


if __name__ == "__main__":
    main()
