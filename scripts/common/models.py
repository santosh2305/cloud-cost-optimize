"""
scripts/common/models.py

Shared data models for cost findings across AWS and Azure.
All detection scripts produce Finding objects — the reporter
consumes them regardless of cloud source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import Optional


class Cloud(str, Enum):
    AWS = "aws"
    AZURE = "azure"


class Severity(str, Enum):
    """
    Cost severity based on estimated monthly waste.
    Thresholds are calibrated for energy sector cloud spend levels.
    """
    CRITICAL = "critical"   # > $5,000/month waste
    HIGH = "high"           # $1,000–$5,000/month
    MEDIUM = "medium"       # $200–$1,000/month
    LOW = "low"             # < $200/month
    INFO = "info"           # No direct cost impact, hygiene issue


class WasteCategory(str, Enum):
    IDLE_COMPUTE = "idle_compute"
    OVERSIZED_COMPUTE = "oversized_compute"
    WRONG_STORAGE_TIER = "wrong_storage_tier"
    ORPHANED_RESOURCE = "orphaned_resource"
    RI_COVERAGE_GAP = "ri_coverage_gap"
    SAVINGS_PLAN_GAP = "savings_plan_gap"
    UNTAGGED_RESOURCE = "untagged_resource"


@dataclass
class Finding:
    """
    A single cost waste finding. Produced by detection scripts,
    consumed by the reporter and remediation modules.
    """
    # Identity
    cloud: Cloud
    category: WasteCategory
    severity: Severity

    # Resource details
    resource_id: str
    resource_name: str
    resource_type: str
    region: str
    account_id: str  # AWS account ID or Azure subscription ID

    # Cost impact
    estimated_monthly_waste_usd: float

    # Evidence — raw metrics that triggered the finding
    evidence: dict = field(default_factory=dict)

    # Remediation
    remediation_effort: str = "low"         # low / medium / high
    remediation_action: str = ""            # Human-readable description
    remediation_terraform_module: str = ""  # Path to relevant TF module if applicable
    auto_remediable: bool = False           # Whether safe to auto-remediate

    # Metadata
    detected_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    tags: dict = field(default_factory=dict)
    notes: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["cloud"] = self.cloud.value
        d["category"] = self.category.value
        d["severity"] = self.severity.value
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_dict(cls, d: dict) -> Finding:
        d["cloud"] = Cloud(d["cloud"])
        d["category"] = WasteCategory(d["category"])
        d["severity"] = Severity(d["severity"])
        return cls(**d)

    @property
    def annual_waste_usd(self) -> float:
        return self.estimated_monthly_waste_usd * 12

    def severity_from_monthly_waste(monthly_usd: float) -> Severity:
        """Helper: derive severity from estimated monthly waste amount."""
        if monthly_usd >= 5000:
            return Severity.CRITICAL
        elif monthly_usd >= 1000:
            return Severity.HIGH
        elif monthly_usd >= 200:
            return Severity.MEDIUM
        else:
            return Severity.LOW


@dataclass
class FindingsReport:
    """Aggregated findings from one or more detection runs."""
    generated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    findings: list[Finding] = field(default_factory=list)

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)

    def total_monthly_waste(self) -> float:
        return sum(f.estimated_monthly_waste_usd for f in self.findings)

    def by_severity(self) -> dict[Severity, list[Finding]]:
        result: dict[Severity, list[Finding]] = {s: [] for s in Severity}
        for f in self.findings:
            result[f.severity].append(f)
        return result

    def by_category(self) -> dict[WasteCategory, list[Finding]]:
        result: dict[WasteCategory, list[Finding]] = {c: [] for c in WasteCategory}
        for f in self.findings:
            result[f.category].append(f)
        return result

    def by_cloud(self) -> dict[Cloud, list[Finding]]:
        result: dict[Cloud, list[Finding]] = {c: [] for c in Cloud}
        for f in self.findings:
            result[f.cloud].append(f)
        return result

    def to_dict(self) -> dict:
        return {
            "generated_at": self.generated_at,
            "summary": {
                "total_findings": len(self.findings),
                "total_monthly_waste_usd": round(self.total_monthly_waste(), 2),
                "total_annual_waste_usd": round(self.total_monthly_waste() * 12, 2),
                "by_severity": {
                    s.value: len(findings)
                    for s, findings in self.by_severity().items()
                    if findings
                },
                "by_category": {
                    c.value: round(sum(f.estimated_monthly_waste_usd for f in findings), 2)
                    for c, findings in self.by_category().items()
                    if findings
                },
            },
            "findings": [f.to_dict() for f in self.findings],
        }

    def save(self, path: str) -> None:
        with open(path, "w") as fh:
            json.dump(self.to_dict(), fh, indent=2)

    @classmethod
    def load(cls, path: str) -> FindingsReport:
        with open(path) as fh:
            data = json.load(fh)
        report = cls(generated_at=data["generated_at"])
        report.findings = [Finding.from_dict(f) for f in data["findings"]]
        return report
