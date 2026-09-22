# ADR-0006: Private until gated, then public under MIT

Status: Accepted · 2026-09-22

## Decision
- The repo `phyous/jev-skill` starts private. v1 installs from a git tag with `uv tool install git+...`.
- It goes public under MIT once the first release passes every gate plus one A/B run.
- PyPI publishing is added at that point.
- Before going public, check TypeSafe's trademark guidance on the name "jev." The fallback name is `system-one-skill`.
