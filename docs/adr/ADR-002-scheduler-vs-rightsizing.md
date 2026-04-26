# ADR-002: Compute Scheduler vs Instance Rightsizing

**Date:** 2024-05-08  
**Status:** Accepted  

---

## Context

Idle compute findings can be remediated two ways:

1. **Scheduler** — stop instances outside business hours, keep same size
2. **Rightsizing** — downsize instances to match actual peak workload, run 24/7

Both reduce cost. The question is which to implement first.

---

## Decision

**Scheduler first, rightsizing second.**

The scheduler is deployed first because:

- Zero risk of functional regression — same instance size, just off when not needed
- Immediate ~65% cost reduction on non-prod (12hr/day × 5 days = 60hrs running vs 168hrs)
- No application testing required
- Reversible instantly — disable the tag and the instance runs 24/7 again

Rightsizing is in the roadmap but requires load testing to validate the new size handles peak load. It is treated as a separate workload-specific activity, not part of this toolkit.

---

## Consequences

- `modules/aws/compute-scheduler` and `modules/azure/compute-scheduler` are the primary compute remediation path
- Rightsizing recommendations from the `idle_compute.py` scripts are surfaced in findings but not auto-remediated
- Workload teams are responsible for rightsizing validation; the toolkit provides evidence, not the fix

---

# ADR-003: Reserved Instance vs Savings Plan Strategy

**Date:** 2024-05-15  
**Status:** Accepted  

---

## Context

AWS offers two commitment-based discount mechanisms:

1. **Reserved Instances (RIs)** — commitment to a specific instance type (or family with Convertible RIs) in a specific region. Up to 72% discount.
2. **Savings Plans** — commitment to a spend level ($/hr) applied flexibly across instance families, regions, and even Lambda/Fargate. Up to 66% discount.

---

## Decision

**Compute Savings Plans as the default commitment vehicle, RIs only for stable, predictable workloads.**

---

## Rationale

Energy sector workloads have variable instance family usage — a grid event might require spinning up a different instance family for emergency processing. Savings Plans flex across families automatically; RIs do not (unless Convertible, which adds modification overhead).

Savings Plans tradeoffs vs RIs:
- Slightly lower maximum discount (~66% vs ~72%)
- Significantly more flexible — applies to any EC2 instance type, Fargate, Lambda in any region
- No management overhead of RI modifications when instance types change

For very stable workloads (e.g., a fixed database fleet that hasn't changed in 2 years), Standard RIs still make sense for the higher discount. These are identified manually by the FinOps team and are out of scope for automated tooling.

---

## Consequences

- `modules/aws/ri-coverage` generates Savings Plan purchase recommendations, not RI purchase recommendations
- RI findings from `ri_coverage.py` flag coverage gaps and expiring RIs but recommend Savings Plans as the remediation path in most cases
- Convertible RI purchases (legacy) should be reviewed for conversion to Savings Plans on renewal
