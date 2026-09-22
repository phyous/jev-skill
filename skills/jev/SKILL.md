---
name: jev
description: Fast, cheap structured decisions via the `jev` CLI (TypeSafe Jev, ~100-500ms, ~$0.00002/call). Use BEFORE reading or triaging many similar items (≥20 grep/rg hits, log lines, test failures, files, notifications, commits, search results, subagent findings) to filter, rank, or label them so you read only what matters; to pick one of ≥10 candidates (browser elements from a read_page/find/Playwright snapshot, links, menu options); or for a cheap judgment repeated in a loop. Not for generation, math, dates, counting, small sets, or the decision the user asked you to reason about.
---

# jev: narrow before you read

`jev` asks TypeSafe's Jev model typed questions (yes/no, pick-one, score) in parallel and returns probabilities. **Jev narrows; you decide.** Use it to keep bulk material out of your context, then read and reason over what survives.

## When to use

- **≥ 20 homogeneous items to triage before reading them.** Grep/rg hits, log lines, test output, file lists, commits, notifications, issues, review findings, search results, or subagent reports. Use `filter`, `rank`, or `classify`.
- **Picking one of ≥ 10 candidates.** Browser elements, links, or options. Use `pick`. Pass the raw snapshot, and don't reformat it.
- **A cheap judgment inside a loop** that would otherwise cost you a read and a thought per iteration.

## Never use it for

- Writing text, code, or summaries, or extracting values. Jev only picks from what you give it.
- Arithmetic, dates, or counting. Do those in code.
- Fewer than 10 items. Read them yourself.
- Third-party or web content where a wrong answer changes something. Jev can be steered by the text it reads.
- The actual question the user asked you to answer or judge.

## Commands

All commands read items from stdin (newline text or JSONL) or `--in FILE`. They print JSON, or `--format text` for compact output. Each command prints one audit line to stderr, like `jev · filter · 412→23 grep hits · conf 0.91 · $0.00002 · 180ms`. Let that line show; it is your announcement to the user.

```bash
# keep only relevant items (prefer --format text: smallest output)
rg -n "token" src | jev filter "the hit is where a session token is created or validated" --label "grep hits" --format text
grep -E "ERROR|WARN" logs/app.log | jev filter "reports a failure a customer would notice" --format text

# rank by relevance to a goal, top N (+ items near the cutoff)
git log --oneline -300 | jev rank "commits that could have caused the checkout 502s" --top 10 --format text

# label every item
cat issues.txt | jev classify --labels "bug=something broken,feature=new capability,question=asking how" --format text

# pick one element from a browser snapshot (read_page / find / Playwright)
jev pick "proceed to payment" --snapshot snapshot.txt            # -> {"ref": "ref_377", "confidence": .., "alternatives": [..]}
jev pick "enter the destination city" --snapshot snap.yaml --action type

# raw questions over any state
jev ask --state notes.md --q "urgent:noul:needs attention today" --q "area:choice:which team:billing=payments|infra=servers"
```

Browser flow: save the snapshot tool's output to a file, run `jev pick`, then act on the returned `ref`. If `needs_review` is true, look at the `alternatives` yourself.

## Reading results: trust rules

- **Borderline and low-confidence items are read by you.** Filter keeps items near the threshold and marks them `*` (text) or `borderline` (json). Rank adds items near the cutoff (`+` / `widened`). Classify marks `low_confidence` with `top2`. Pick sets `needs_review`.
- **Check the dropped count.** If what you need is missing, or `dropped_reasons` looks wrong, rerun with `--min 0.3`, use `--all` to get scores for every item, or read the source directly. Never conclude something doesn't exist only because Jev dropped it.
- **Write the criterion as a precise, literal statement about one item.** Jev reads literally. Avoid negations and double conditions, and split compound criteria into separate calls or `ask` questions.

## Setup and failures

| Exit code | Meaning | What to do |
|---|---|---|
| 0 | OK | Use the output. |
| 1 | Provider error | Do the work yourself. |
| 2 | Not configured | See below. |
| 3 | Bad input | Fix the input and retry. |

When you get exit code 2, tell the user **once per session**:

> Jev isn't configured. Run `jev auth --web` (or `jev auth`) in your terminal to enable it.

Then continue without Jev.

**Never ask for, read, print, or type an API key.** Also never read `~/.config/typesafe/keys`.

For more:

- `jev status` shows providers and warnings.
- `jev doctor` verifies the install.
- `jev savings` estimates the tokens kept out of context.

References:

- [reference/patterns.md](reference/patterns.md) has more recipes.
- [reference/limits.md](reference/limits.md) has Jev's limits and failure modes.
