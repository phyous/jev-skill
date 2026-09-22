# ADR-0001: Harness-agnostic CLI, not an MCP server

Status: Accepted · 2026-09-22

## Context
Agents need to call Jev during their own work. The whole point is to save tokens. An MCP server adds its tool schema to every turn. It also needs a long-running process and per-harness registration.

## Decision
Ship a `jev` CLI, a Python app installed with `uv tool`. Agents call it through their shell tool. Each harness gets a thin adapter: a SKILL.md policy plus optional hooks.

## Consequences
- Zero per-turn schema cost. The CLI pipes naturally with grep, logs, and snapshots.
- Works in any harness that can run a shell command, including Claude Code, Codex, and Hermes.
- Output parsing depends on JSON conventions rather than typed tool results. The skill documents those conventions.
- An MCP wrapper can be added later without changing the core.
