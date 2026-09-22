# jev-skill — Specification

Status: draft v0.1 · Owner: @phyous · Last updated: 2026-09-22

Related: [onboarding.md](onboarding.md) · [providers.md](providers.md) · [evals.md](evals.md) · [adr/](adr/)

## 1. Purpose

Give coding agents (Claude Code, Codex, and ideally any harness that can run a shell command) a fast, cheap structured-decision tool backed by TypeSafe's Jev model. The agent uses it on its own judgment to **increase speed and reduce cost without sacrificing quality**.

The guiding rule: **Jev narrows, the agent decides.** Jev prunes, ranks, and picks among candidates so the agent reads less. Jev never produces the final answer to what the user asked.

### Where savings come from

Jev can't reduce the agent's own reasoning directly. Savings come from:

1. **Pre-filtering context.** The agent reads the top 20 of 400 grep hits, log lines, or test failures instead of all of them.
2. **Delegating micro-decisions.** Element picking in browser automation, relevance checks, and triage inside loops.
3. **Hooks with no agent tokens.** A permission guard and a prompt-tier tag. Both are optional.

### Non-goals

- Replacing the agent's reasoning on the user's actual question.
- Generation of any kind: Jev can't produce text, code, or summaries.
- Acting as a security boundary. The guard only reduces prompts. It never enforces anything.
- Duplicating TypeSafe's official `typesafe@typesafe-ai` plugin, which teaches agents to *build apps* with Jev. The two plugins are independent.

## 2. Background: Jev in one paragraph

Jev is a "System One" model. You send `state` (a string or JSON) plus a map of typed questions. It answers every question in parallel in about 70–500 ms. There are three primitives:

- **Choice** picks one of up to 255 labelled options. It returns `probabilities` and a `confidence`.
- **Score** places the state on a rubric of 2–10 ordered levels. It returns a fractional `score`, a distribution, and a `confidence`.
- **Noul** returns the probability that a proposition is true. It has no separate confidence field.

Input costs $0.042 per million tokens. Output is free. Context limits are in the table below. Known weaknesses:

- It reads literally.
- It is bad at counting, dates, and arithmetic.
- Accuracy drops as irrelevant state grows ("context rot").
- It is not hardened against adversarial content in the state.
- Typed output guarantees the interface, not the truth.

| Provider | Context limit |
|---|---|
| Direct TypeSafe | 64k tokens |
| OpenRouter, Vercel | 32k tokens |

## 3. Architecture

```
┌──────────────────────── harness adapters ────────────────────────┐
│ Claude Code plugin │ Codex plugin │ generic skill (~/.agents/skills) │
│  SKILL.md policy   │  SKILL.md    │  SKILL.md                        │
│  hooks (opt-in)    │  hooks       │  (no hooks)                      │
└─────────┬──────────┴──────┬───────┴─────────────┬────────────────────┘
          │  shell calls    │                     │
          ▼                 ▼                     ▼
      ┌──────────────────── `jev` CLI (Python, uv tool) ────────────────┐
      │ subcommands · chunker · confidence widening · snapshot parsers  │
      │ provider router + failover · usage log · announcer (stderr)     │
      └───────────────────────────────┬──────────────────────────────────┘
                                      ▼
        TypeSafe direct → OpenRouter → Vercel → Cloudflare → Opper → LiteLLM
```

- **Core.** A harness-agnostic CLI named `jev`. It is written in Python and installed with `uv tool install` from a git tag.
- **Adapters.** Each adapter is thin: a `SKILL.md` decision policy plus optional hook wiring. All logic lives in the CLI.
- **Why a CLI rather than MCP.** A CLI adds zero tool-schema tokens per turn, pipes naturally, and works in any harness. See [ADR-0001](adr/0001-cli-not-mcp.md).

## 4. CLI surface

All subcommands:

- Read items as JSONL or newline-delimited text from stdin or `--in FILE`.
- Write JSON to stdout.
- Print a one-line announcement to stderr (see §6).

Exit codes:

| Code | Meaning |
|---|---|
| 0 | OK |
| 1 | Provider or runtime error, with partial results marked |
| 2 | Not configured: no key |
| 3 | Invalid input |

| Command | Primitive | Purpose | Key output fields |
|---|---|---|---|
| `jev ask` | any | Raw escape hatch: `--state`, repeated `--q name:type:instructions[:criteria]` | raw answers |
| `jev filter` | Noul per item | Keep items matching a proposition. `--min` sets the threshold. | `kept[]`, `dropped_count`, `dropped_reasons`, `low_confidence[]` |
| `jev classify` | Choice per item | Label items. `--labels k=desc,...` | `label`, `confidence`, `probabilities` |
| `jev rank` | Score per item | Order by relevance to `--goal`. `--top N` | sorted `items[]`, `score`, `confidence` |
| `jev pick` | one Choice over a list | Choose one candidate for `--goal` | `index`, `confidence`, `alternatives[3]` |
| `jev guard` | Noul ×2 + Choice | Classify a shell command | `class` (read_only / reversible / destructive), `reversible`, `serves_task`, `decision` |
| `jev tier` | Choice | Classify a prompt's difficulty | `tier` (simple / medium / complex / reasoning), `confidence` |
| `jev auth` | — | Onboard provider keys (see onboarding.md) | — |
| `jev status` | — | Providers, active model version, eval staleness, hook state | — |
| `jev doctor` | — | Full install verification (see onboarding.md) | pass/fail per check |
| `jev cost` / `jev savings` | — | Summaries of the usage log | — |
| `jev hooks enable\|disable [guard\|tier]` | — | Toggle hooks per harness | — |
| `jev eval` | — | Run evals (see evals.md) | — |

### 4.1 Batching and chunking

- All questions for one chunk go in a single request (the "fan-out" pattern).
- The chunker sizes each request to the **active provider's** context limit, leaving a safety margin. It never truncates silently. Chunks run concurrently within the provider's rate limit.
- Per-item subcommands use the per-item Noul/Score pattern: one question per item, keyed `item_<i>`, with shared state.

### 4.2 Confidence contract

Low-confidence handling is both flagged and widened (see [ADR-0003](adr/0003-confidence-widening.md)):

- **Flag.** Every result carries `confidence`. Results under the subcommand's threshold also carry `low_confidence: true`.
- **Widen.**
  - `filter` keeps borderline items: probability within `widen_band` of `--min`.
  - `rank` includes any item whose score interval overlaps the top-N cutoff.
  - `pick` always returns the top 3 alternatives. When confidence is low it sets `needs_review: true`.
  - `classify` returns the top 2 labels when confidence is low.
- **Tuning.** Thresholds and widening bands are config values with shipped defaults. The local evals tune them (see evals.md).

### 4.3 Browser snapshot parsers

`jev pick --snapshot FILE|-` reads raw snapshot output directly, so the agent doesn't spend tokens reformatting it. It supports:

- the Claude built-in browser `read_page` tree,
- Claude-in-Chrome `read_page`,
- Playwright `browser_snapshot`.

The parser builds an indexed candidate table (`[i] role name · value`), keeping only interactive elements compatible with `--action` (click / type / select). This mirrors the browser-use/jev-ultrafast pattern. The output maps back to the original `ref`.

## 5. Decision policy (SKILL.md contents)

The `SKILL.md` shipped to every harness encodes this policy. Thresholds are config values.

**Use Jev when:**

- There are ≥ 20 homogeneous items to filter, rank, or classify before reading them. Examples: grep/rg hits, log lines, test failures, files, search results, subagent reports, notifications.
- You need to pick one of ≥ 10 candidates, such as browser elements, links, or menu options.
- A cheap judgment repeats inside a loop.

**Never use Jev for:**

- generation, extraction of arbitrary values, arithmetic, dates, or counting;
- fewer than 10 items (read them yourself);
- decisions over text controlled by third parties when a wrong answer has real cost;
- the decision the user actually asked you to reason about.

**Always:**

- Read everything flagged `low_confidence` or `needs_review` yourself.
- If the dropped counts look suspicious, re-run with `--all` or read the full set.
- Never ask for, read, or type an API key. If the CLI exits with code 2, tell the user once per session: "Jev isn't configured. Run `jev auth` in your terminal to enable it." Then continue without Jev.

**Announce every use** by letting the CLI's stderr line appear. Don't compose your own announcement.

## 6. Announcements

The CLI prints exactly one line to stderr per invocation:

```
jev · filter · 412→23 grep hits · conf 0.91 · $0.00002 · 180ms
```

It is suppressible with `JEV_QUIET=1`. It applies identically in Claude Code and Codex.

## 7. Hooks (opt-in, off by default)

Hooks are enabled with `jev hooks enable [guard|tier]`, per harness. See [ADR-0004](adr/0004-guard-on-permission-request.md).

### 7.1 Permission guard

- **Event.** `PermissionRequest` in both Claude Code and Codex. It only fires where a prompt would otherwise appear. Codex `PreToolUse` cannot return "ask", so it isn't used.
- **Input.** The command text only, never repository contents. This keeps it resistant to prompt injection from files.
- **Logic.** It adapts OpenRouter's published "auto-approve permission prompts with Jev" recipe, with credit in the README:
  1. A static regex blocklist is checked first. Any match falls through to the prompt.
  2. Jev is asked two Noul questions, `reversible` and `serves_task`, plus one Choice, `class`.
  3. It allows only when `class == read_only` with confidence ≥ 0.9, and `reversible ≥ 0.9`.
  4. In Codex, `serves_task` is skipped when `turn_id` is present, because the Codex description is phrased as an approval question.
  5. Everything else falls through to the normal prompt.
- **Never** returns deny. On any error or timeout it falls through. The Jev request gets an 8 s budget inside the registered 15 s hook timeout. Typical latency is 100–700 ms.
- **Key.** Read from the key file, not the environment. Codex strips any environment variable containing `KEY` from hook processes.

### 7.2 Prompt-tier tag

- **Event.** `UserPromptSubmit`. It adds `additionalContext`: `[jev tier=simple conf=0.93]`. The skill tells the agent to scale its planning depth to the tier.
- **Advisory only.** Hooks can't change model or effort mid-session.
- **Kill criterion.** If the end-to-end A/B shows no token reduction at quality parity, the tag is removed before the repo goes public.

## 8. Usage log and savings

- **Log.** Every call appends one record to `~/.config/typesafe/usage.jsonl`:

  ```
  {ts, harness, subcommand, provider, model_version, input_tokens, cost_usd, latency_ms, items_in, items_out, min_conf}
  ```

- **`jev cost`** shows spend by day, subcommand, and provider.
- **`jev savings`** estimates tokens kept out of the agent's context, `(items_in − items_out) × avg item tokens`, priced at the configured agent input rate. It prints Jev spend alongside for comparison.
- Nothing leaves the machine.

## 9. Security and safety

- **Keys.**
  - Stored in files with mode 0600.
  - Never passed on the command line or in URL parameters.
  - Never printed. `jev status` shows only the last 4 characters.
  - The agent never handles keys.
- **Prompt injection.**
  - Filter and rank always report `dropped_count`.
  - The guard sees only the command.
  - The policy forbids relying on Jev over third-party content for state-changing decisions.
- **Data exposure.** Jev (or the chosen gateway) sees the state the agent sends. The README states this plainly. Vercel's `zeroDataRetention` option is set when Vercel is the provider.

## 10. Configuration

`~/.config/typesafe/config.toml`:

```toml
model = "jev-latest"
providers = ["typesafe", "openrouter", "vercel"]   # priority order, failover
agent_input_price_per_mtok = 3.00                   # for `jev savings`

max_items_per_request = 48                          # per-item questions per request (limits context rot)
item_max_chars = 1500                               # longer items are clipped; the announcement says how many
timeout_s = 20.0

[thresholds]
filter_min = 0.6
filter_widen_band = 0.15
rank_widen_band = 0.35
pick_needs_review_below = 0.7
classify_low_conf_below = 0.6
guard_allow_min = 0.9
min_items_filter = 20
min_candidates_pick = 10

[announce]
enabled = true
```

```toml
[provider_options.cloudflare]
account_id = "..."
[provider_options.litellm]
base_url = "https://litellm.internal"
```

Keys live at `~/.config/typesafe/keys/<provider>` (mode 0600). `TYPESAFE_API_KEY` in the environment overrides the TypeSafe key file. `JEV_HOME` relocates the whole directory (tests use this). `JEV_PROVIDERS=a,b` overrides the provider order for one invocation. `JEV_QUIET=1` suppresses the announcement.

## 11. Repository layout

```
jev-skill/
  INSTALL.md                 # agent-executable install contract
  AGENTS.md, CLAUDE.md       # point agents at INSTALL.md / docs
  README.md  CHANGELOG.md  LICENSE
  pyproject.toml             # CLI package (uv tool)
  src/jev/                   # cli, providers/, chunker, parsers/, hooks/, evals/
  skills/jev/SKILL.md        # shared decision policy + reference/
  .claude-plugin/            # Claude Code plugin + marketplace manifest
  .codex-plugin/             # Codex plugin manifest
  hooks/                     # hooks.json per harness
  evals/                     # harness, synthetic fixtures, task suite
  tests/                     # unit tests (recorded responses), contract tests
  docs/                      # this spec, onboarding, providers, evals, adr/
```

## 12. Testing (non-eval)

- **Unit tests** use recorded provider responses and need no key. They cover:
  - chunking per provider limit,
  - failover order,
  - confidence widening,
  - the three snapshot parsers,
  - hook input/output for both harnesses,
  - exit codes,
  - announcement formatting.
- **Contract test.** One live request per configured provider. It runs only when a key is present. `jev doctor` reuses it.

## 13. Release

- **Versioning.** Semver tags and a CHANGELOG.
- **Gate.** A release requires the agreement gates to be green (evals.md §3). Release notes include the latest end-to-end A/B table.
- **Distribution in v1.** `uv tool install git+https://github.com/phyous/jev-skill@vX.Y.Z`. PyPI publishing (`uvx jev-skill`) is added when the repo goes public.
- **Going public.** The repo stays private until the first release passes all gates and one A/B run. It then goes public under MIT. Before going public, check TypeSafe's trademark guidance on the name "jev". Fallback name: `system-one-skill`.

## 14. Open items

- Confirm from TypeSafe whether the waitlist was removed. Only third-party sites report it (as of 2026-09-21), along with $5 of free credit.
- Vercel pricing after 2026-09-25, and Vercel's lack of model-version pinning (vercel/ai#21213).
- Codex CLI 0.153.4 is installed locally, and 0.155.1 is available. Confirm `PermissionRequest` hook behavior on the version we target.
