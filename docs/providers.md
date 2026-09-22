# Providers

Related: [spec.md](spec.md) · [onboarding.md](onboarding.md)

Every known gateway accepts Jev's **native** request shape: `state` plus `questions` using the Choice / Score / Noul primitives. So a provider is just a base URL, an auth header, a model id mapping, and a context limit. Facts below were researched on 2026-09-22.

| Provider | Endpoint | Auth | Model id | Context | Pinning | Notes |
|---|---|---|---|---|---|---|
| TypeSafe (direct) | `POST https://api.typesafe.ai/v1/systemone` | `Bearer` key from console.typesafe.ai/keys | `jev-latest` → currently `jev-1.13.0` | 64k total (32k state + longest question) | yes | 1,200 req/min, 250k tok/s. $0.042/MTok in, output free |
| OpenRouter | `POST https://openrouter.ai/api/v1/systemone` (TypeSafe-compatible) or `/api/alpha/decisions` | `Bearer $OPENROUTER_API_KEY` | `~typesafe/jev-latest`, `typesafe/jev-1.13` | 32k | yes | Beta. No TypeSafe account needed. Response adds `usage.cost`, `provider`, `id` |
| Vercel AI Gateway | `POST https://ai-gateway.vercel.sh/typesafe/v1/systemone` | `Bearer $AI_GATEWAY_API_KEY` | `typesafe-ai/jev` only | 32k | **no** (vercel/ai#21213) | Free until 2026-09-25. Set `zeroDataRetention`. Use the `/typesafe/` route, not `/v1/evaluate`, which renames `noul` to `boolean` |
| Cloudflare Workers AI | `POST https://api.cloudflare.com/client/v4/accounts/$ACCOUNT_ID/ai/run` | `Bearer $CLOUDFLARE_API_TOKEN` | `typesafe/jev` | ? | ? | Body is nested: `{"model", "input": {state, questions}}`. Needs an account id |
| Opper | `POST https://api.opper.ai/v3/compat/v1/systemone` | `Bearer $OPPER_API_KEY` | `typesafe/jev-1.13.0` | 64k | yes | $0.04/MTok |
| LiteLLM (self-hosted) | `<proxy>/typesafe/v1/systemone` | LiteLLM virtual key | `jev-latest` | as direct | yes | Pass-through. The proxy holds the TypeSafe key |

Not supported yet: Portkey (issue #1815). Unverified: Requesty, LLM Gateway, Netlify (the Netlify route uses Netlify credits and fits a site context, not a local CLI).

## Router behavior

- **Order.** `providers` in config is the priority list. The default is `["typesafe", "openrouter", "vercel"]`, filtered to those with keys.
- **Failover.** A provider is skipped for the rest of the invocation on 401, 5xx, 529, or connection errors. On 429, retry with backoff (max 3 attempts), then fail over. A 422 validation error does **not** fail over, because it's a bug in our request.
- **Chunking** plans against the active provider's limit, using 75% of it. Before each request, the router checks the body against the provider it is about to use. If a failover landed on a smaller-context provider, it raises `ChunkTooLarge`, and the engine splits that chunk in half recursively. Nothing is truncated silently.
- **Model version.** Always request `jev-latest` or the provider's equivalent alias. Record the `model` field from the response. Vercel returns only the alias, so `jev status` warns that the version can't be verified.
- **Normalization.** Every provider's response is normalized to the native TypeSafe answer shape before it reaches subcommand logic. Provider extras (`usage.cost`, `provider_metadata`) go to the usage log.

## Adding a provider

Implement `providers/<name>.py` with four members:

- `base_url`,
- `auth_headers(key)`,
- `wrap(request)` / `unwrap(response)`,
- `context_limit`.

Then add a recorded-response fixture and a contract test. No other code changes should be needed.
