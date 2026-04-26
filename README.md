# Cloud Cost Optimizer — AWS & Azure

A multi-cloud cost governance toolkit for energy sector workloads. Combines detection scripts that identify waste with Terraform remediation modules that enforce cost controls at the infrastructure level.

---

## The Problem

Cloud cost in energy companies has specific characteristics that make generic FinOps tooling insufficient:

- **Burst-heavy workloads** — weather events, outage response, and grid balancing create legitimate but temporary spend spikes that mask persistent waste
- **Long-running jobs disguised as always-on** — batch data processing (metering, forecasting) runs on instances sized for peak that sit idle 80% of the time
- **Storage that accumulates without TTL** — operational data lakes grow indefinitely; raw telemetry from sensors is rarely cleaned up
- **RI/SP coverage drift** — commitments made 12 months ago no longer match the actual workload mix

This toolkit identifies these patterns and provides automated or semi-automated remediation paths.

---

## How It Works

```
┌─────────────────────────────────────────────────────────────┐
│                     Detection Layer                         │
│                                                             │
│  scripts/aws/          scripts/azure/       scripts/common/ │
│  ├── idle_compute.py   ├── idle_compute.py  ├── reporter.py │
│  ├── storage_waste.py  ├── storage_waste.py └── models.py   │
│  └── ri_coverage.py    └── advisor_pull.py                  │
│                                                             │
│  Output: findings/YYYY-MM-DD/{cloud}-findings.json          │
└─────────────────────────┬───────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────┐
│                     Reporting Layer                         │
│                                                             │
│  scripts/common/generate_report.py                          │
│  → findings/YYYY-MM-DD/cost-report.csv                      │
│  → findings/YYYY-MM-DD/executive-summary.md                 │
└─────────────────────────┬───────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────┐
│                   Remediation Layer                         │
│                                                             │
│  modules/aws/                  modules/azure/               │
│  ├── budgets/                  ├── budgets/                 │
│  ├── compute-scheduler/        ├── compute-scheduler/       │
│  ├── storage-lifecycle/        └── storage-lifecycle/       │
│  └── ri-coverage/                                           │
└─────────────────────────────────────────────────────────────┘
```

Detection is **read-only** and safe to run in production. Remediation modules are applied deliberately via Terraform after findings are reviewed.

---

## Repository Structure

```
.
├── scripts/
│   ├── aws/
│   │   ├── idle_compute.py       # EC2 instances with low CPU/network utilisation
│   │   ├── storage_waste.py      # S3 buckets in wrong storage class, unversioned, no lifecycle
│   │   └── ri_coverage.py        # On-demand vs Reserved/Savings Plan coverage analysis
│   ├── azure/
│   │   ├── idle_compute.py       # Azure VMs with low utilisation via Monitor metrics
│   │   ├── storage_waste.py      # Blob storage tier analysis, orphaned disks
│   │   └── advisor_pull.py       # Pull cost recommendations from Azure Advisor API
│   └── common/
│       ├── models.py             # Shared Finding dataclass
│       ├── reporter.py           # JSON → CSV + Markdown report generator
│       └── run_all.py            # Orchestrator: runs all checks, merges findings
├── modules/
│   ├── aws/
│   │   ├── budgets/              # AWS Budgets + SNS alerts per account/tag
│   │   ├── compute-scheduler/    # Lambda + EventBridge to stop/start EC2 on schedule
│   │   ├── storage-lifecycle/    # S3 lifecycle rules: IA after 30d, Glacier after 90d
│   │   └── ri-coverage/         # Savings Plan purchase recommendations via Cost Explorer
│   └── azure/
│       ├── budgets/              # Azure Budgets + Action Groups
│       ├── compute-scheduler/    # Azure Automation runbooks for VM start/stop
│       └── storage-lifecycle/    # Blob lifecycle management policies
├── docs/
│   ├── adr/                      # Architecture Decision Records
│   └── reports/                  # Example report output (anonymised)
└── findings/                     # Git-ignored. Detection script output lands here.
```

---

## Quick Start

### Prerequisites

```bash
pip install boto3 azure-mgmt-compute azure-mgmt-monitor azure-mgmt-consumption \
            azure-identity tabulate rich
```

### Run detection across both clouds

```bash
# AWS — uses default profile or AWS_PROFILE env var
python scripts/common/run_all.py --cloud aws --region eu-west-1

# Azure — uses DefaultAzureCredential (CLI login, managed identity, etc.)
python scripts/common/run_all.py --cloud azure --subscription-id <sub-id>

# Both
python scripts/common/run_all.py --cloud all \
  --aws-region eu-west-1 \
  --azure-subscription-id <sub-id>
```

Output lands in `findings/YYYY-MM-DD/`.

### Apply remediation (Terraform)

```bash
# Review findings first, then apply targeted modules
cd modules/aws/compute-scheduler
terraform init
terraform plan -var-file=../../environments/prod.tfvars
terraform apply -var-file=../../environments/prod.tfvars
```

---

## Detection Thresholds

Defaults are calibrated for energy sector workloads. Override via environment variables or CLI flags.

| Check | Default Threshold | Override |
|---|---|---|
| EC2/VM idle CPU | < 5% avg over 14 days | `--cpu-threshold` |
| EC2/VM idle network | < 5 MB/hr avg | `--network-threshold` |
| S3 wrong storage class | Objects > 90 days in Standard | `--standard-age-days` |
| Orphaned EBS/disk | Unattached > 7 days | `--unattached-days` |
| RI coverage gap | On-demand > 20% of eligible spend | `--ri-coverage-target` |

---

## ADR Index

| # | Title | Status |
|---|---|---|
| [ADR-001](docs/adr/ADR-001-detection-first.md) | Detection-first vs enforcement-first approach | Accepted |
| [ADR-002](docs/adr/ADR-002-scheduler-vs-rightsizing.md) | Compute scheduler vs instance rightsizing | Accepted |
| [ADR-003](docs/adr/ADR-003-ri-strategy.md) | Reserved Instance vs Savings Plan strategy | Accepted |

---

## Typical Findings

Based on patterns seen in energy sector multi-cloud environments:

| Waste Category | Typical Monthly Saving | Effort to Remediate |
|---|---|---|
| Idle compute (dev/staging) | $8,000–$25,000 | Low — scheduler module |
| S3/Blob wrong storage tier | $3,000–$12,000 | Low — lifecycle module |
| Orphaned EBS volumes/disks | $500–$2,000 | Low — delete after confirmation |
| RI/SP coverage gap | 15–30% of compute spend | Medium — commitment purchase |
| Oversized prod instances | $5,000–$20,000 | High — requires testing |

*Figures are illustrative ranges, not guarantees.*

---

## Licence

MIT
