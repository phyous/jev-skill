---
name: jev
description: Fast, cheap semantic triage via the `jev` CLI (TypeSafe Jev, ~100-500ms, ~$0.00004 per 1k tokens). Use when you would otherwise have to READ a LARGE volume of similar items just to judge each one — roughly >40k tokens (check with `wc -c`; ~1,000+ short items or >150KB of logs, notifications, commits, issues, findings, search hits) — and no grep/jq/code rule can express the judgment. Also for a cheap judgment repeated many times in a loop, or picking one element from big browser snapshots across many steps. Below that size, read directly (you are more accurate). Not for generation, math, dates, counting, or the decision the user asked you to reason about.
---

# jev: narrow large piles before you read them

`jev` asks TypeSafe's Jev model typed questions (yes/no, pick-one, score) about every item in parallel. **Jev narrows; you decide.** Its only job is to keep a large pile out of your context. It is slightly less accurate than you, so it only pays off when the pile is big.

## Decide in this order

1. **Can a deterministic rule do it?** If a `grep`/`rg`/`jq`/`sort`/small script can express the rule (a name, an error code, a path, a field), use it and stop. Most search tasks end here.
2. **How big is the pile?** Estimate with `wc -c file` (bytes ÷ 4 ≈ tokens).
   - **Under ~40k tokens** (a few hundred short items): read it yourself. You're more accurate, and the cost is small.
   - **Over ~40k tokens**, and the judgment is semantic (intent, urgency, "is this a real bug fix", "does this need action"): use `jev` to narrow first, then read what survives.
3. **Loops and browsers.** A judgment repeated dozens of times, or picking an element from large snapshots across a multi-step browser task: use `jev` per step, since latency and tokens compound.

## If jev is unavailable or fails

Do the full job yourself, exactly as if this skill didn't exist.

- **Read the items in chunks of ~200 lines** and judge every one with your own reasoning. Append each chunk's decisions to a scratch file before reading the next chunk, so nothing is lost across long reads.
- **Do not substitute a keyword, regex, or scripted heuristic** for a semantic judgment. That is what drops quality.
- **Don't stop at a partial answer.** A jev failure must never make your answer less complete than it would have been without this skill.
- **Exit code 2 (not configured):** tell the user once per session: "Jev isn't configured. Run `jev auth --web` (or `jev auth`) in your terminal to enable it." Then continue without it.
- **Never ask for, read, print, or type an API key.** Never read `~/.config/typesafe/keys`.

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

## More

`jev status` · `jev doctor` · `jev savings` (tokens kept out of context) · [reference/patterns.md](reference/patterns.md) · [reference/limits.md](reference/limits.md)
