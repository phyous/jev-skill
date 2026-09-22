# INSTALL (for agents)

You are an agent asked to install **jev-skill**. Follow these steps in order.

**Rules:**
- Each step is idempotent. Run its **check** first, and skip the step if the check already passes.
- After every step, run its **verify**. If a verify fails, stop and report the failure to the user.
- **Never ask for, read, print, or type an API key.** Key entry happens only in step 5, and only the user does it.

Set the variables below first. `TAG` is the release to install: use the newest `v*` tag from `git ls-remote --tags https://github.com/phyous/jev-skill.git`, or `main` if there are none.

```bash
REPO=phyous/jev-skill
TAG=main
```

## 1. Detect harnesses

```bash
command -v claude && echo "claude: yes"
command -v codex && echo "codex: yes"
ls -d ~/.agents/skills 2>/dev/null && echo "generic agents skills dir: yes"
```

Remember which harnesses exist. Steps 4a, 4b, and 4c apply only to detected harnesses. Always do 4c if neither Claude Code nor Codex is present.

## 2. uv

- **check:** `command -v uv`
- **do:** `curl -LsSf https://astral.sh/uv/install.sh | sh`. This is the official installer. Afterwards, open a new shell or `source ~/.local/bin/env`.
- **verify:** `uv --version`

## 3. The `jev` CLI

- **check:** `jev --version` prints the version for `$TAG`.
- **do:** `uv tool install --force "git+https://github.com/$REPO@$TAG"`
- **verify:** `jev --version`. If `jev` isn't found, run `uv tool update-shell` and open a new shell.

The repo may be private. If git asks for credentials, the user's `gh auth login` / git credential helper must have access. Tell the user; don't try to handle tokens.

## 4a. Claude Code (if detected)

- **check:** `claude plugin list 2>/dev/null | grep -q "jev@jev-skill"`
- **do:**
  ```bash
  claude plugin marketplace add "$REPO"
  claude plugin install jev@jev-skill
  ```
- **verify:** `claude plugin list | grep "jev@jev-skill"`
- **fallback (plugin install fails):**
  ```bash
  mkdir -p ~/.claude/skills
  cp -R "$(python3 -c 'import jev,os;print(os.path.dirname(jev.__file__))' 2>/dev/null || echo skills)/_skill" ~/.claude/skills/jev
  ```
  The fallback source is `skills/jev` if you're working from a clone of the repo.

## 4b. Codex (if detected)

- **check:** `codex plugin list 2>/dev/null | grep -E "jev@jev-skill\s+installed"`
- **do:**
  ```bash
  codex plugin marketplace add "$REPO"
  codex plugin add jev@jev-skill
  ```
- **verify:** `codex plugin list | grep jev@jev-skill`
- **fallback:** copy the skill to `~/.agents/skills/jev`, the same as 4c.

## 4c. Any other harness (and the fallback)

- **check:** `test -f ~/.agents/skills/jev/SKILL.md`
- **do:** copy `skills/jev` from the repo (or the installed package's `_skill` directory) to `~/.agents/skills/jev`. If the harness doesn't read `~/.agents/skills`, add this line to its global instructions file, for example `AGENTS.md`:
  > For bulk triage (≥20 similar items) or picking one of many candidates, use the `jev` CLI as described in ~/.agents/skills/jev/SKILL.md.
- **verify:** `test -f ~/.agents/skills/jev/SKILL.md`

## 5. Connect a Jev provider (the user does this, not you)

- **check:** `jev status` shows a provider with `"configured": true`.
- **do:** run `jev auth --web`.
  - It opens a one-shot page on 127.0.0.1 where the user picks a provider and pastes their key: TypeSafe direct, OpenRouter, Vercel, Cloudflare, Opper, or a LiteLLM proxy.
  - Tell the user:
    > A browser tab opened to connect Jev. Paste your key there. I never see it.
  - The command blocks until the user saves a key, or 10 minutes pass. It prints only `key saved for <provider> · validated · <model>`.
- **no browser or display (SSH or headless):** tell the user:
  > Please run `jev auth` in your own terminal. I'll wait.
  
  Then poll `jev status` every 15 seconds until a provider is configured.
- **the user has no key:** the page links each provider's key page. OpenRouter and Vercel work without a TypeSafe account.
- **verify:** `jev status`

## 6. Verify

```bash
jev doctor
```

Every line should be `✓`. `!` lines are advisory. For any `✗`, follow the hint on that line, re-run the step it points to, then run `jev doctor` again.

## 7. Report and offer hooks

Summarize for the user: what was installed, where, what was skipped, and the `jev doctor` result.

Then offer the optional hooks. Both are off by default:

> Optional: `jev hooks enable guard` auto-approves permission prompts for clearly read-only shell commands. It never denies anything. `jev hooks enable tier` adds a one-line difficulty hint to each prompt. Want either?

If you enable hooks for Codex, tell the user that Codex requires them to approve new hooks via `/hooks` before they run. Never bypass hook trust.

## Uninstall

```bash
jev uninstall
uv tool uninstall jev-skill
```

Add `--purge` to `jev uninstall` to also delete `~/.config/typesafe`.
