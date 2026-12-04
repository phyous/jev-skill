# jev-skill

A fast structured-decision tool for coding agents, backed by [TypeSafe's Jev](https://typesafe.ai). Agents such as Claude Code and Codex use it on their own judgment to filter, rank, classify, and pick. They read less and move faster, at a fraction of a cent per call. **Jev narrows; the agent decides.**

> Status: **v0.2.0.** The CLI, providers, hooks, skill and plugins are implemented and tested on synthetic fixtures. Live agreement-gate and A/B evals are still pending, so treat the numbers in [docs/evals.md](docs/evals.md) as provisional. Design: [docs/spec.md](docs/spec.md).

- [Spec](docs/spec.md): architecture, CLI, decision policy, hooks
- [Onboarding](docs/onboarding.md): agent-driven install, key entry, `jev doctor`
- [Providers](docs/providers.md): TypeSafe direct, OpenRouter, Vercel, Cloudflare, Opper, LiteLLM
- [Evals](docs/evals.md): agreement gates and end-to-end A/B
- [Decisions](docs/adr/README.md)

## Install

Point your agent at this repo and say **"install this."** It follows [INSTALL.md](INSTALL.md).

## Credits

The command guard adapts OpenRouter's "Auto-Approve Coding Agent Permission Prompts with Jev" cookbook.
