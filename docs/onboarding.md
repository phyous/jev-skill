# Onboarding and install

Related: [spec.md](spec.md) · [providers.md](providers.md)

## Principle

A user points any agent at this repo and says **"install this."** The agent follows `INSTALL.md`, which is an ordered, idempotent contract. Each step has a pre-check and a post-check. The agent never sees an API key.

## INSTALL.md contract

Run each step only if its pre-check fails. After every step, run its post-check. If a post-check fails, stop and report.

| # | Step | Pre-check (skip if true) | Action | Post-check |
|---|---|---|---|---|
| 1 | Detect harnesses | — | Check for `claude`, `codex`, `~/.claude/`, `~/.codex/`, and `~/.agents/skills/` | A list of detected harnesses is printed |
| 2 | Install uv | `command -v uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` (official installer) | `uv --version` |
| 3 | Install CLI | `jev --version` equals the target tag | `uv tool install --force git+https://github.com/phyous/jev-skill@<tag>` | `jev --version` |
| 4a | Claude Code | Plugin listed in `claude plugin list` | `claude plugin marketplace add phyous/jev-skill` then `claude plugin install jev@jev-skill` | Plugin listed |
| 4b | Codex | `codex plugin list` shows `jev@jev-skill installed` | `codex plugin marketplace add phyous/jev-skill` then `codex plugin add jev@jev-skill` | Plugin listed |
| 4c | Other / fallback | `~/.agents/skills/jev/SKILL.md` exists | Copy or symlink `skills/jev` to `~/.agents/skills/jev` | File exists |
| 5 | Key | `jev status` reports at least one provider configured | `jev auth --web`, then wait for the user (see below) | `jev status` reports a provider |
| 6 | Verify | — | `jev doctor` | All checks pass |
| 7 | Report | — | Summarize what was installed, what was skipped, and the next steps | — |

Codex reads the same `.claude-plugin/marketplace.json`, so one marketplace serves both harnesses. It uses `.codex-plugin/plugin.json` for the Codex-specific manifest.

In step 4, the agent runs only the rows for detected harnesses. If the plugin route fails, 4c is the fallback. Hooks are **not** enabled by the install. At the end, the agent offers: "Enable the command guard or prompt-tier hooks? (`jev hooks enable`)"

For Codex, the agent must tell the user that Codex requires approving new hooks via `/hooks`. It must never bypass hook trust.

## Key entry

The key must never pass through the agent. Otherwise it lands in the transcript, and in eval data mined from transcripts.

**Primary: `jev auth --web`**

1. It starts a one-shot HTTP server bound to `127.0.0.1` on a random port, with a random path token, and opens the browser.
2. The page offers:
   - a provider menu (TypeSafe direct, OpenRouter, Vercel, Cloudflare, Opper, LiteLLM),
   - a link to each provider's key page, including TypeSafe console signup for users without access,
   - a paste field.
3. On submit, the CLI validates the key with a single cheap Noul request to that provider. It then writes `~/.config/typesafe/keys/<provider>` with mode 0600, and adds the provider to `providers` in config.
4. The server exits. The agent sees only: `key saved for openrouter · validated · jev-1.13.0`.
5. The server times out after 10 minutes. The page works without JavaScript beyond a single form post.

**Fallback: terminal**

When there is no display or browser (SSH, headless), the agent tells the user:

> Run `jev auth` in your own terminal. I'll wait.

`jev auth` prompts with echo off. The agent polls `jev status` until a provider appears.

**Environment override.** Setting `TYPESAFE_API_KEY` wins over the key file for TypeSafe direct. This is documented for CI. Hooks don't rely on it, because Codex strips it.

## Missing key at runtime

- The CLI exits with code 2 and the message `jev: not configured — run 'jev auth'`.
- The skill tells the agent to mention it **once per session** in one line, then do the work itself.
- `jev status` explains the situation in full.

## `jev doctor` checks

1. The installed version matches the latest tag, or reports that it's behind.
2. uv is present, and the CLI is on `PATH` for the harness's shell.
3. At least one provider has a key file with mode 0600.
4. A live contract request succeeds for each configured provider. It reports latency and model version.
5. The skill is installed for each detected harness.
6. For each harness where hooks are enabled: the hook is registered, and for Codex, trusted. It also runs a dry run of the hook with a fixture payload.
7. The usage log is writable.
8. Eval staleness: the current model version compared to the version the last eval ran against.

Output is one line per check (✓ / ✗ / ! with a fix hint), plus exit code 0 or 1.

## Uninstall

`jev uninstall [--keep-keys]` does the following:

- removes the plugin or skill entries,
- removes the hooks,
- runs `uv tool uninstall jev-skill`,
- leaves `~/.config/typesafe` unless `--purge` is passed.
