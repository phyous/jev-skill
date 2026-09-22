"""Provider adapters and the failover router.

Every known gateway accepts Jev's native {state, model, questions} shape, so a
provider is: base URL, auth header, model id mapping, context limit, and an
optional wrap/unwrap. Responses are normalized to the native TypeSafe answer
shape before they reach any subcommand.
"""
from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from . import config as C


class ProviderError(Exception):
    def __init__(self, provider: str, status: int | None, message: str, *, failover: bool):
        super().__init__(f"{provider}: {status or 'network'}: {message}")
        self.provider = provider
        self.status = status
        self.failover = failover


class NotConfigured(Exception):
    pass


class ChunkTooLarge(Exception):
    """The request doesn't fit the active provider's context; the caller should split it."""


@dataclass
class Provider:
    name: str
    context_limit: int  # total tokens (state + questions)
    pins_version: bool = True

    def url(self, cfg: C.Config) -> str:
        raise NotImplementedError

    def model_id(self, model: str) -> str:
        return model

    def wrap(self, body: dict) -> dict:
        return body

    def unwrap(self, data: dict) -> dict:
        return data

    def headers(self, key: str) -> dict:
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                "User-Agent": f"jev-skill/{C.__version__}"}


class TypeSafe(Provider):
    def url(self, cfg):
        return "https://api.typesafe.ai/v1/systemone"


class OpenRouter(Provider):
    def url(self, cfg):
        return "https://openrouter.ai/api/v1/systemone"

    def model_id(self, model):
        if model == "jev-latest":
            return "~typesafe/jev-latest"
        m = re.match(r"jev-(\d+\.\d+)", model)
        return f"typesafe/jev-{m.group(1)}" if m else model


class Vercel(Provider):
    def url(self, cfg):
        return "https://ai-gateway.vercel.sh/typesafe/v1/systemone"

    def model_id(self, model):
        return "typesafe-ai/jev"  # Vercel cannot pin (vercel/ai#21213)


class Cloudflare(Provider):
    def url(self, cfg):
        acct = cfg.provider_options.get("cloudflare", {}).get("account_id")
        if not acct:
            raise ProviderError(self.name, None, "provider_options.cloudflare.account_id not set", failover=True)
        return f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run"

    def model_id(self, model):
        return "typesafe/jev"

    def wrap(self, body):
        return {"model": body["model"], "input": {"state": body["state"], "questions": body["questions"]}}

    def unwrap(self, data):
        return data.get("result", data)


class Opper(Provider):
    def url(self, cfg):
        return "https://api.opper.ai/v3/compat/v1/systemone"

    def model_id(self, model):
        return "typesafe/jev-1.13.0" if model == "jev-latest" else f"typesafe/{model}"


class LiteLLM(Provider):
    def url(self, cfg):
        base = cfg.provider_options.get("litellm", {}).get("base_url")
        if not base:
            raise ProviderError(self.name, None, "provider_options.litellm.base_url not set", failover=True)
        return base.rstrip("/") + "/typesafe/v1/systemone"


class Mock(Provider):
    """Deterministic offline provider for tests and CI without a key."""

    def url(self, cfg):
        return "mock://"


PROVIDERS: dict[str, Provider] = {
    "typesafe": TypeSafe("typesafe", 64_000),
    "openrouter": OpenRouter("openrouter", 32_000),
    "vercel": Vercel("vercel", 32_000, pins_version=False),
    "cloudflare": Cloudflare("cloudflare", 32_000),
    "opper": Opper("opper", 64_000),
    "litellm": LiteLLM("litellm", 64_000),
    "mock": Mock("mock", 32_000),
}

PROVIDER_INFO = {
    "typesafe": ("TypeSafe (direct)", "https://console.typesafe.ai/keys"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/settings/keys"),
    "vercel": ("Vercel AI Gateway", "https://vercel.com/d?to=%2F%5Bteam%5D%2F%7E%2Fai%2Fapi-keys"),
    "cloudflare": ("Cloudflare Workers AI", "https://dash.cloudflare.com/profile/api-tokens"),
    "opper": ("Opper", "https://platform.opper.ai"),
    "litellm": ("LiteLLM proxy (self-hosted)", "https://docs.litellm.ai/docs/pass_through/typesafe"),
}


# ---------------------------------------------------------------- mock engine
_WORD = re.compile(r"[a-z0-9_]+")
_STOP = set("the a an is are of to in on for and or this that it be with by as at from which does do item items".split())


def _words(s) -> set[str]:
    if not isinstance(s, str):
        s = json.dumps(s)
    return {w for w in _WORD.findall(s.lower()) if w not in _STOP and len(w) > 2}


def _mock_target(state, instructions: str):
    m = re.search(r"items\[(\d+)\]", instructions)
    if m and isinstance(state, dict) and "items" in state:
        i = int(m.group(1))
        if i < len(state["items"]):
            return state["items"][i]
    return state


def _overlap(a, b) -> float:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / max(1, min(len(wa), len(wb)))


MockResponder = Callable[[dict], dict]
_mock_responder: MockResponder | None = None


def set_mock_responder(fn: MockResponder | None) -> None:
    global _mock_responder
    _mock_responder = fn


def mock_answer(body: dict) -> dict:
    if _mock_responder:
        return _mock_responder(body)
    state = body["state"]
    answers = {}
    for name, q in body["questions"].items():
        instr = q.get("instructions", "")
        goal = re.sub(r"`?items\[\d+\]`?", "", instr if isinstance(instr, str) else json.dumps(instr))
        target = _mock_target(state, instr if isinstance(instr, str) else "")
        if q["type"] == "noul":
            answers[name] = {"type": "noul", "noul": round(min(1.0, _overlap(goal, target) * 1.6), 3)}
        elif q["type"] == "choice":
            crit = q["criteria"]
            raw = {k: _overlap(f"{k} {v}", target) + (0.01 if i == 0 else 0) for i, (k, v) in enumerate(crit.items())}
            tot = sum(raw.values()) or 1.0
            probs = {k: round(v / tot, 3) for k, v in raw.items()}
            best = max(probs, key=probs.get)
            answers[name] = {"type": "choice", "choice": best, "probabilities": probs,
                             "confidence": round(max(probs.values()), 3)}
        elif q["type"] == "score":
            levels = q["criteria"]
            ov = min(1.0, _overlap(goal, target) * 1.6)
            score = round(ov * (len(levels) - 1), 3)
            lo = int(score)
            probs = {str(i): 0.0 for i in range(len(levels))}
            probs[str(lo)] = round(1 - (score - lo), 3)
            if lo + 1 < len(levels):
                probs[str(lo + 1)] = round(score - lo, 3)
            answers[name] = {"type": "score", "score": score, "probabilities": probs,
                             "legend": {str(i): l if isinstance(l, str) else json.dumps(l) for i, l in enumerate(levels)},
                             "confidence": round(max(probs.values()), 3)}
    toks = estimate_tokens(body)
    return {"model": "mock-jev", "answers": answers, "usage": {"input_tokens": toks, "output_tokens": 0}}


# ------------------------------------------------------------------ transport
def estimate_tokens(obj) -> int:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return max(1, len(s) // 4)


def _post(url: str, headers: dict, body: dict, timeout: float) -> tuple[int, dict | str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")[:500]
        return e.code, text
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, str(e)


def call_provider(name: str, state, questions: dict, cfg: C.Config, *, max_retries: int = 3) -> dict:
    """One request to one provider. Returns normalized response with _meta."""
    prov = PROVIDERS[name]
    body = {"state": state, "model": prov.model_id(cfg.model), "questions": questions}
    t0 = time.monotonic()
    if name == "mock":
        data = mock_answer(body)
        data["_meta"] = {"provider": "mock", "latency_ms": int((time.monotonic() - t0) * 1000) + 1}
        return data
    key = C.read_key(name)
    if not key:
        raise ProviderError(name, None, "no key", failover=True)
    url = prov.url(cfg)
    attempt = 0
    while True:
        status, data = _post(url, prov.headers(key), prov.wrap(body), cfg.timeout_s)
        if status == 200 and isinstance(data, dict):
            data = prov.unwrap(data)
            if "answers" not in data:
                raise ProviderError(name, status, "response missing answers", failover=True)
            data["_meta"] = {"provider": name, "latency_ms": int((time.monotonic() - t0) * 1000)}
            return data
        msg = data if isinstance(data, str) else json.dumps(data)[:300]
        if status == 422 or status == 400:
            raise ProviderError(name, status, msg, failover=False)
        if status == 429 and attempt < max_retries - 1:
            attempt += 1
            time.sleep(min(8.0, 0.5 * 2 ** attempt + random.random() * 0.25))
            continue
        raise ProviderError(name, status or None, msg, failover=True)


class Router:
    """Priority-ordered providers with failover. A provider that fails with a
    failover-class error is skipped for the rest of this invocation."""

    def __init__(self, cfg: C.Config):
        self.cfg = cfg
        self.order = C.configured_providers(cfg)
        self.dead: set[str] = set()
        self.errors: list[str] = []

    @property
    def active(self) -> str:
        for p in self.order:
            if p not in self.dead:
                return p
        if not self.order:
            raise NotConfigured("no provider configured")
        raise ProviderError(",".join(self.order), None, "; ".join(self.errors[-3:]) or "all providers failed", failover=False)

    def context_limit(self) -> int:
        return PROVIDERS[self.active].context_limit

    def call(self, state, questions: dict) -> dict:
        size = estimate_tokens({"state": state, "questions": questions})
        while True:
            name = self.active
            if size > PROVIDERS[name].context_limit * 0.9:
                raise ChunkTooLarge(f"{size} tokens > {name} limit {PROVIDERS[name].context_limit}")
            try:
                return call_provider(name, state, questions, self.cfg)
            except ProviderError as e:
                self.errors.append(str(e))
                if not e.failover:
                    raise
                self.dead.add(name)
