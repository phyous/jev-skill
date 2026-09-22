"""Chunked fan-out over the router, plus usage logging and announcements."""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import config as C
from .providers import ChunkTooLarge, Router, estimate_tokens

PRICE_PER_TOKEN = 0.042 / 1_000_000
SAFETY = 0.75  # fraction of provider context we allow ourselves to use


@dataclass
class Run:
    subcommand: str
    cfg: C.Config
    router: Router = None
    calls: int = 0
    input_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    providers: set = field(default_factory=set)
    models: set = field(default_factory=set)
    truncated_items: int = 0
    t0: float = field(default_factory=time.monotonic)

    def __post_init__(self):
        if self.router is None:
            self.router = Router(self.cfg)

    # -------------------------------------------------------------- calls
    def ask(self, state, questions: dict) -> dict:
        data = self.router.call(state, questions)
        meta = data.get("_meta", {})
        usage = data.get("usage") or {}
        toks = usage.get("input_tokens") or estimate_tokens({"state": state, "questions": questions})
        cost = usage.get("cost")
        self.calls += 1
        self.input_tokens += int(toks)
        self.cost_usd += float(cost) if cost is not None else toks * PRICE_PER_TOKEN
        self.latency_ms = max(self.latency_ms, meta.get("latency_ms", 0))
        self.providers.add(meta.get("provider", "?"))
        if data.get("model"):
            self.models.add(data["model"])
        return data["answers"]

    def clip(self, item) -> str:
        s = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        if len(s) > self.cfg.item_max_chars:
            self.truncated_items += 1
            return s[: self.cfg.item_max_chars] + " …[truncated]"
        return s

    def per_item(self, items: list, make_q, context: dict | None = None) -> list[dict]:
        """Ask one question per item. make_q(local_index) -> question dict that
        refers to `items[local_index]`. Returns answers aligned with items."""
        clipped = [self.clip(x) for x in items]
        chunks = self._plan(clipped, make_q, context or {})
        results: list[dict | None] = [None] * len(items)

        def run_chunk(idx_list):
            self._run_chunk(idx_list, clipped, make_q, context or {}, results)

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(chunks)))) as ex:
            list(ex.map(run_chunk, chunks))
        return results  # type: ignore

    def _chunk_tokens(self, idx_list, clipped, make_q, context) -> int:
        state = {**context, "items": [clipped[i] for i in idx_list]}
        qs = {f"item_{j}": make_q(j) for j in range(len(idx_list))}
        return estimate_tokens({"state": state, "questions": qs})

    def _plan(self, clipped, make_q, context) -> list[list[int]]:
        budget = int(self.router.context_limit() * SAFETY)
        base = estimate_tokens(context) + 50
        chunks, cur, cur_t = [], [], base
        for i, s in enumerate(clipped):
            t = estimate_tokens(s) + estimate_tokens(make_q(len(cur))) + 8
            if cur and (cur_t + t > budget or len(cur) >= self.cfg.max_items_per_request):
                chunks.append(cur)
                cur, cur_t = [], base
            cur.append(i)
            cur_t += t
        if cur:
            chunks.append(cur)
        return chunks

    def _run_chunk(self, idx_list, clipped, make_q, context, results):
        # Re-plan if a failover moved us to a provider with a smaller context.
        if len(idx_list) > 1 and self._chunk_tokens(idx_list, clipped, make_q, context) > self.router.context_limit() * SAFETY:
            mid = len(idx_list) // 2
            self._run_chunk(idx_list[:mid], clipped, make_q, context, results)
            self._run_chunk(idx_list[mid:], clipped, make_q, context, results)
            return
        state = {**context, "items": [clipped[i] for i in idx_list]}
        qs = {f"item_{j}": make_q(j) for j in range(len(idx_list))}
        try:
            answers = self.ask(state, qs)
        except ChunkTooLarge:
            if len(idx_list) == 1:
                raise ValueError("a single item exceeds the provider context; lower item_max_chars")
            mid = len(idx_list) // 2
            self._run_chunk(idx_list[:mid], clipped, make_q, context, results)
            self._run_chunk(idx_list[mid:], clipped, make_q, context, results)
            return
        for j, i in enumerate(idx_list):
            results[i] = answers.get(f"item_{j}")

    # ------------------------------------------------------------ reporting
    def finish(self, summary: str, *, items_in: int = 0, items_out: int = 0, min_conf: float | None = None,
               harness: str | None = None) -> None:
        elapsed = int((time.monotonic() - self.t0) * 1000)
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "harness": harness or detect_harness(),
            "subcommand": self.subcommand,
            "provider": ",".join(sorted(self.providers)),
            "model_version": ",".join(sorted(self.models)),
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cost_usd": round(self.cost_usd, 8),
            "latency_ms": self.latency_ms,
            "elapsed_ms": elapsed,
            "items_in": items_in,
            "items_out": items_out,
            "min_conf": min_conf,
            "tag": os.environ.get("JEV_RUN_TAG"),
        }
        try:
            C.home().mkdir(parents=True, exist_ok=True)
            with open(C.usage_path(), "a") as f:
                f.write(json.dumps(rec) + "\n")
            if self.models and "mock" not in self.providers:
                C.save_state({"last_seen_model": sorted(self.models)[-1]})
        except OSError:
            pass
        if self.cfg.announce:
            parts = ["jev", self.subcommand, summary]
            if min_conf is not None:
                parts.append(f"conf {min_conf:.2f}")
            parts += [f"${self.cost_usd:.5f}", f"{elapsed}ms"]
            if self.truncated_items:
                parts.append(f"{self.truncated_items} items truncated")
            print(" · ".join(parts), file=sys.stderr)


def detect_harness() -> str:
    import os
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    if os.environ.get("CODEX_SANDBOX") or os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_HOME"):
        return "codex"
    return os.environ.get("JEV_HARNESS", "unknown")
