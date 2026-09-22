# ADR-0005: Float on `jev-latest`; detect drift instead of pinning

Status: Accepted · 2026-09-22

## Decision
- Request `jev-latest` or each provider's alias.
- Record the model version from each response.
- A weekly CI run re-runs the agreement gates and opens an issue on regression.
- `jev status` flags that evals are stale when the running version differs from the last evaluated version.

## Consequences
Users get improvements automatically. A regression can reach users before CI catches it, for up to a week. Vercel can't report the resolved version, so `jev status` warns about it.
