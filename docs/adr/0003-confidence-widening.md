# ADR-0003: Low confidence both flags and widens results

Status: Accepted · 2026-09-22

## Context
The costly failure is Jev narrowing away something the agent needed. Widening a result costs a few tokens. A wrong narrowing costs quality.

## Decision
- Every result carries `confidence`.
- Results below the threshold are flagged `low_confidence`.
- The CLI widens conservatively: `filter` keeps borderline items, `rank` expands across the cutoff, `pick` returns the top 3, and `classify` returns the top 2.
- Thresholds are config values tuned by the local evals.

## Consequences
Savings are slightly smaller. Recall gates become achievable. The skill tells the agent to read anything flagged.
