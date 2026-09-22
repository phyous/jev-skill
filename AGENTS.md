# jev-skill

- **Install request** ("install this"): follow [INSTALL.md](INSTALL.md) exactly. Never ask for, read, or type an API key.
- **Developing:** the design lives in `docs/` (spec, onboarding, providers, evals, adr/).
  - Code is in `src/jev/`.
  - The skill is in `skills/jev/`.
  - Eval fixtures and A/B tasks are in `evals/`.
- **Tests:** `uv run --extra dev pytest -q`. They need no key; they use the mock provider and recorded responses.
- **Offline gates:** `JEV_PROVIDERS=mock uv run jev eval gates` exercises the eval plumbing only. Real gates need a configured provider.
- **Fixtures:** regenerate them with `python3 evals/fixtures/build.py` after editing the builder.
