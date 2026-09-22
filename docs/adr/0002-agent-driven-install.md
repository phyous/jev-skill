# ADR-0002: Agent-driven install; keys never pass through the agent

Status: Accepted · 2026-09-22

## Context
The user wants to point any agent at the repo and say "install this." Transcripts are mined for evals, so a key typed into the agent would leak into the transcripts and the eval data.

## Decision
- `INSTALL.md` is an ordered, idempotent contract with pre-checks and post-checks. `AGENTS.md` and `CLAUDE.md` point to it.
- Keys are entered through `jev auth --web`, a one-shot local page bound to `127.0.0.1`. A terminal `jev auth` is the fallback for headless machines.
- Keys are stored at `~/.config/typesafe/keys/<provider>` with mode 0600. `TYPESAFE_API_KEY` in the environment overrides the TypeSafe key.
- Without a key, the agent mentions it once per session and then degrades gracefully.

## Consequences
- The agent only ever sees "key saved for X."
- Hooks read the key from the file. That avoids Codex stripping `*KEY*` environment variables from hook processes.
