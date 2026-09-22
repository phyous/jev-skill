# ADR-0004: Command guard uses the PermissionRequest hook, can only allow

Status: Accepted · 2026-09-22

## Context
- Codex's `PreToolUse` hook cannot return "ask." It can only allow or deny.
- `PermissionRequest` exists in both Claude Code and Codex. It fires only when a prompt would otherwise appear.
- OpenRouter publishes a working recipe for this pattern.
- Jev is not hardened against adversarial input.

## Decision
- The guard runs on `PermissionRequest`.
- It returns allow only for commands confidently classified read-only and reversible (≥ 0.9) that pass a static blocklist.
- Otherwise it falls through to the normal prompt. It never denies.
- It sees only the command text.
- It is off by default.
- It adapts OpenRouter's recipe, with credit.

## Consequences
The guard can only remove prompts. It is not a security boundary. Its value is low for users running without prompts, such as auto mode or Codex `approval_policy=never`.
