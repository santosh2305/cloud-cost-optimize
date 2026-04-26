# ADR-001: Detection-First vs Enforcement-First Approach

**Date:** 2024-05-01  
**Status:** Accepted  
**Deciders:** Platform Architecture Team, FinOps  

---

## Context

When building a cost optimisation toolkit, there are two fundamentally different approaches:

**Enforcement-first:** Deploy Terraform controls (budget alerts, instance schedulers, lifecycle policies) from day one. Cost savings are immediate but risks are higher — a scheduler that stops a critical batch job at 7pm causes an incident.

**Detection-first:** Run read-only analysis scripts to build a baseline picture of waste, review findings with workload owners, then apply targeted remediation. Slower initial savings, but changes are validated before deployment.

---

## Decision

**Detection-first.** All scripts in `scripts/` are read-only. Remediation modules in `modules/` are applied deliberately via Terraform after findings are reviewed by workload owners.

The scheduler module specifically requires opt-in via instance tags (`scheduler:enabled = "true"`) rather than opting out, ensuring no instance is stopped without explicit consent.

---

## Rationale

Energy sector workloads have characteristics that make enforcement-first dangerous:

1. **Batch jobs disguised as always-on** — a metering aggregation job that runs at 11pm looks idle during the day. Stopping it at 7pm breaks overnight processing.
2. **On-call requirements** — some instances must be available for emergency response (grid events, outages). These should never be stopped on a schedule.
3. **Regulatory data processing** — some jobs have strict timing requirements tied to regulatory reporting windows.

A false positive in cost tooling that causes a production incident is far more expensive than the savings it was trying to achieve. The detection-first approach means every remediation is deliberate.

---

## Consequences

- Savings are realised more slowly (weeks rather than days) as findings are reviewed
- Requires workload owner engagement to validate findings — this is a feature, not a bug
- The opt-in tag model means the scheduler starts with zero instances and grows as teams validate and tag their instances
- Follow-up scans should be run monthly to measure remediation impact and identify new waste
