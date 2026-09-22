# jev-skill

A fast structured-decision tool for coding agents, backed by [TypeSafe's Jev](https://typesafe.ai). Agents such as Claude Code and Codex use it on their own judgment to filter, rank, classify, and pick. They read less and move faster, at a fraction of a cent per call. **Jev narrows; the agent decides.**

> Status: **spec phase.** Nothing is implemented yet. Start with [docs/spec.md](docs/spec.md).

- [Spec](docs/spec.md): architecture, CLI, decision policy, hooks
- [Onboarding](docs/onboarding.md): agent-driven install, key entry, `jev doctor`
- [Providers](docs/providers.md): TypeSafe direct, OpenRouter, Vercel, Cloudflare, Opper, LiteLLM
- [Evals](docs/evals.md): agreement gates and end-to-end A/B
- [Decisions](docs/adr/README.md)

## Install (once implemented)

Point your agent at this repo and say **"install this."** It follows [INSTALL.md](INSTALL.md).

## Credits

The command guard adapts OpenRouter's "Auto-Approve Coding Agent Permission Prompts with Jev" cookbook.
