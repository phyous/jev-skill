# jev patterns

## Search → filter → read
```bash
rg -n "retry" src --glob '!**/vendor/**' | jev filter "the hit implements retry logic for outgoing HTTP calls (not tests, docs, or comments)" --label "grep hits" --format text
```
Then open only the surviving files. If a file you expected is missing, re-run with `--min 0.3` before concluding it isn't there.

## Log triage
```bash
grep -E "ERROR|WARN|FATAL" app.log | tail -3000 | jev filter "reports a failure a customer would notice" --format text
```
Jev can't count or do time math: after filtering, use `sort | uniq -c` or code for counts and time windows.

## Test failures → root causes
```bash
grep -E "^(FAILED|ERROR)" test-output.txt | jev classify --labels "auth=auth/session errors,billing=refund or charge errors,dates=date parsing,other=anything else" --format text
```
Read one representative failure per label.

## Rank candidates for a goal
```bash
git log --oneline -500 | jev rank "commits likely to have changed checkout error handling" --top 15 --format text
find . -name '*.py' -not -path './.venv/*' | jev rank "files I'd edit to add a column to orders" --top 10 --format text
```

## Browser element picking
1. Get a snapshot (read_page / find / Playwright `browser_snapshot` with `filename`) and save it to a file.
2. `jev pick "<what you want to do next>" --snapshot snap.txt [--action type|select]`
3. Act on `ref`. If `needs_review`, compare `alternatives` yourself.

## Multi-question judgments (fan-out)
One request answers many independent questions about the same state:
```bash
jev ask --state ticket.json \
  --q "refund:noul:the customer explicitly asks for a refund" \
  --q "severity:score:how severe is the issue:cosmetic|degraded, workaround exists|blocking" \
  --q "team:choice:which team handles it:billing=payments|technical=bugs|sales=pricing"
```
Keep the weighting and the policy in your own reasoning or code.

## Per-item loops
Rather than calling jev in a shell loop, put the items in a file and run one `filter`/`classify`: it batches and parallelises for you.
