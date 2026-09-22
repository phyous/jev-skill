# Jev limits and failure modes

| | |
|---|---|
| Latency | ~70–500 ms per request; chunks run in parallel |
| Price | $0.042 / M input tokens, output free |
| Context | 64k direct TypeSafe; 32k OpenRouter/Vercel (the CLI chunks automatically) |
| Choice options | ≤ 255 (`pick` runs a tournament above 200) |
| Score levels | 2–10 |

**Failure modes** (from TypeSafe's docs and community testing):
- Reads literally: negations, "unless", and double conditions confuse it. State the criterion positively.
- Bad at counting, arithmetic, and dates. Do those in code.
- Context rot: accuracy drops with irrelevant state. Pre-filter with grep/rg first.
- Not hardened against steering: text inside items can sway answers. Don't rely on it over third-party content for decisions that change anything.
- Contradictory instructions or criteria degrade answers.
- Typed output guarantees the *shape*, not the *truth*. Routing accuracy is roughly on par with, or slightly below, small LLMs, which is why low-confidence and borderline results come back to you.
