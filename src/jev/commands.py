"""Subcommand logic. Every function returns a JSON-serialisable dict and calls
run.finish() so the usage log and the stderr announcement happen exactly once."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from . import config as C
from . import parsers
from .engine import Run


def _noul_conf(p: float) -> float:
    return round(abs(p - 0.5) * 2, 3)


# --------------------------------------------------------------------- filter
def filter_items(items: list, question: str, *, cfg: C.Config, min_p: float | None = None,
                 keep_all: bool = False, context: str | None = None, label: str = "items") -> dict:
    t = cfg.thresholds
    min_p = t["filter_min"] if min_p is None else min_p
    band = t["filter_widen_band"]
    run = Run("filter", cfg)
    ctx = {"criterion": question}
    if context:
        ctx["context"] = context
    answers = run.per_item(items, lambda j: {
        "type": "noul",
        "instructions": f"`items[{j}]` matches the criterion: {question}",
    }, ctx)
    kept, borderline, drop_bins = [], [], {"p<0.2": 0, f"0.2-{min_p - band:.2f}": 0, "borderline_kept": 0}
    for i, (item, a) in enumerate(zip(items, answers)):
        p = float((a or {}).get("noul", 0.0))
        rec = {"i": i, "item": item, "p": round(p, 3)}
        if p >= min_p or keep_all:
            kept.append(rec)
        elif p >= min_p - band:
            rec["borderline"] = True
            kept.append(rec)
            borderline.append(i)
            drop_bins["borderline_kept"] += 1
        elif p < 0.2:
            drop_bins["p<0.2"] += 1
        else:
            drop_bins[f"0.2-{min_p - band:.2f}"] += 1
    kept.sort(key=lambda r: -r["p"])
    confs = [_noul_conf(r["p"]) for r in kept] or [1.0]
    min_conf = min(confs)
    run.finish(f"{len(items)}→{len(kept)} {label}", items_in=len(items), items_out=len(kept), min_conf=min_conf)
    return {
        "kept": kept,
        "kept_count": len(kept),
        "dropped_count": len(items) - len(kept),
        "dropped_reasons": drop_bins,
        "low_confidence": borderline,
        "threshold": min_p,
        "note": "Items marked borderline were kept because they are close to the threshold; read them.",
    }


# ----------------------------------------------------------------------- rank
DEFAULT_LEVELS = [
    "Unrelated to the goal",
    "Mentions a related topic but would not help",
    "Somewhat useful background for the goal",
    "Relevant: likely needed for the goal",
    "Directly addresses the goal",
]


def rank_items(items: list, goal: str, *, cfg: C.Config, top: int = 15, levels: list[str] | None = None,
               label: str = "items") -> dict:
    levels = levels or DEFAULT_LEVELS
    band = cfg.thresholds["rank_widen_band"]
    run = Run("rank", cfg)
    answers = run.per_item(items, lambda j: {
        "type": "score",
        "instructions": f"How relevant is `items[{j}]` to the goal: {goal}",
        "criteria": levels,
    }, {"goal": goal})
    scored = []
    for i, (item, a) in enumerate(zip(items, answers)):
        a = a or {}
        scored.append({"i": i, "item": item, "score": round(float(a.get("score", 0.0)), 3),
                       "confidence": round(float(a.get("confidence", 0.0)), 3)})
    scored.sort(key=lambda r: -r["score"])
    out = scored[:top]
    if len(scored) > top:
        cutoff = scored[top - 1]["score"] if top > 0 else scored[0]["score"]
        for r in scored[top:]:
            if r["score"] >= cutoff - band:
                out.append({**r, "widened": True})
    low = [r["i"] for r in out if r["confidence"] < cfg.thresholds["classify_low_conf_below"]]
    min_conf = min((r["confidence"] for r in out), default=1.0)
    run.finish(f"{len(items)}→{len(out)} {label}", items_in=len(items), items_out=len(out), min_conf=min_conf)
    return {"items": out, "returned": len(out), "total": len(items), "levels": levels, "low_confidence": low,
            "note": "Items marked widened scored within the band of the cutoff and were included for safety."}


# ------------------------------------------------------------------- classify
def classify_items(items: list, labels: dict[str, str], *, cfg: C.Config, label: str = "items") -> dict:
    run = Run("classify", cfg)
    answers = run.per_item(items, lambda j: {
        "type": "choice",
        "instructions": f"Which category best describes `items[{j}]`?",
        "criteria": labels,
    }, {})
    low_below = cfg.thresholds["classify_low_conf_below"]
    out, counts, low = [], {k: 0 for k in labels}, []
    for i, (item, a) in enumerate(zip(items, answers)):
        a = a or {}
        probs = a.get("probabilities", {})
        conf = float(a.get("confidence", 0.0))
        rec = {"i": i, "item": item, "label": a.get("choice"), "confidence": round(conf, 3)}
        if conf < low_below:
            rec["low_confidence"] = True
            rec["top2"] = [k for k, _ in sorted(probs.items(), key=lambda kv: -kv[1])[:2]]
            low.append(i)
        counts[rec["label"]] = counts.get(rec["label"], 0) + 1
        out.append(rec)
    min_conf = min((r["confidence"] for r in out), default=1.0)
    run.finish(f"{len(items)} {label} → {len([c for c in counts.values() if c])} labels", items_in=len(items),
               items_out=len(items), min_conf=min_conf)
    return {"items": out, "counts": counts, "low_confidence": low}


# ----------------------------------------------------------------------- pick
MAX_OPTIONS = 200  # Choice supports up to 255; leave headroom


def pick(goal: str, *, cfg: C.Config, snapshot: str | None = None, items: list | None = None,
         action: str = "click", context: str | None = None) -> dict:
    run = Run("pick", cfg)
    refs: list[str | None]
    if snapshot is not None:
        els = parsers.candidates(parsers.parse(snapshot), action)
        rows = [e.row(i) for i, e in enumerate(els)]
        refs = [e.ref for e in els]
        src = f"{len(els)} {action}able elements"
    else:
        items = items or []
        rows = [f"[{i}] {run.clip(x)}" for i, x in enumerate(items)]
        refs = [None] * len(rows)
        src = f"{len(rows)} candidates"
    if not rows:
        run.finish("0 candidates")
        return {"error": "no candidates", "index": None}

    def ask(idx: list[int]) -> dict[int, float]:
        crit = {f"c{i}": rows[i] for i in idx}
        state = {"goal": goal}
        if context:
            state["page"] = context
        a = run.ask(state, {"target": {
            "type": "choice",
            "instructions": f"Which candidate should be used ({action}) to make progress on the goal: {goal}",
            "criteria": crit,
        }})["target"]
        probs = a.get("probabilities", {})
        return {int(k[1:]): float(v) for k, v in probs.items()}

    pool = list(range(len(rows)))
    rounds = 0
    while len(pool) > MAX_OPTIONS:
        rounds += 1
        chunks = [pool[i:i + MAX_OPTIONS] for i in range(0, len(pool), MAX_OPTIONS)]
        with ThreadPoolExecutor(max_workers=min(8, len(chunks))) as ex:
            res = list(ex.map(ask, chunks))
        pool = sorted({i for r in res for i, _ in sorted(r.items(), key=lambda kv: -kv[1])[:3]})
    probs = ask(pool)
    ranked = sorted(probs.items(), key=lambda kv: -kv[1])
    best, p_best = ranked[0]
    conf = p_best  # probability of the chosen option; conservative
    alts = [{"index": i, "ref": refs[i], "row": rows[i], "p": round(p, 3)} for i, p in ranked[1:4]]
    needs_review = conf < cfg.thresholds["pick_needs_review_below"]
    run.finish(f"{src} → [{best}]{' ' + refs[best] if refs[best] else ''}", items_in=len(rows), items_out=1,
               min_conf=conf)
    return {"index": best, "ref": refs[best], "row": rows[best], "confidence": round(conf, 3),
            "alternatives": alts, "needs_review": needs_review, "candidates": len(rows), "tournament_rounds": rounds}


# ---------------------------------------------------------------------- guard
# Adapted from OpenRouter's "Auto-Approve Coding Agent Permission Prompts with
# Jev" cookbook. The static list is the security boundary; Jev only clears
# routine commands.
RISKY = [
    re.compile(r"^(\S*['\"\\=$]|[-0-9])"),
    re.compile(r"^(sudo|doas|su)\b"),
    re.compile(r"^(bash|sh|zsh|fish|eval|xargs|source|\.)\b"),
    re.compile(r"^(node|bun|deno|python3?|ruby|perl)\s+(-\S+\s+)*(-c|-e|-p|--eval)\b"),
    re.compile(r"^rm\s+(-\S*[rRf]\S*\s+)+"),
    re.compile(r"^git\b.*\b(push|reset\s+--hard|clean\s+-\S*[fd]|branch\s+-D|checkout\s+--|restore)\b"),
    re.compile(r"^(npm|pnpm|yarn|bun|cargo|gem|twine|uv)\s+publish\b"),
    re.compile(r"^(wrangler|vercel|fly|flyctl|netlify)\s+deploy\b|^terraform\s+(apply|destroy)\b|^kubectl\s+(delete|apply)\b"),
    re.compile(r"^(dd|mkfs\S*|shutdown|reboot|launchctl|systemctl|diskutil|chmod|chown|crontab|security)\b"),
    re.compile(r"^(curl|wget)\b.*(\s-d\b|\s--data|\s-X\s*(POST|PUT|DELETE|PATCH)|\s-T\b|\s-o\b|\s-O\b)"),
    re.compile(r"\.env\b|\.ssh\b|\.aws\b|\.npmrc\b|\.netrc\b|credentials|keychain|id_rsa|\.config/typesafe", re.I),
]


def _normalize(part: str) -> str:
    cur = part
    while True:
        nxt = cur.strip()
        nxt = re.sub(r"^(if|then|elif|else|fi|while|until|do|done|for|in|case|esac|!)\s+", "", nxt)
        nxt = re.sub(r"^(command|builtin|exec|env|nohup|time|timeout\s+\S+|nice|watch|npx|bunx|pnpx|uvx)\s+", "", nxt)
        nxt = re.sub(r"^[A-Za-z_][A-Za-z0-9_]*=[^\s'\"\\$]*\s+", "", nxt)
        nxt = re.sub(r"^\\", "", nxt)
        nxt = re.sub(r"^[^\s'\"\\$]*/", "", nxt)
        if nxt == cur:
            return cur
        cur = nxt


def never_auto_approve(command: str) -> str | None:
    """Return the matched reason if the command must never be auto-approved."""
    if re.search(r"\$\(|[<>]\(|`|\\\r?\n", command):
        return "command substitution"
    if re.search(r"(^|[^>&0-9])>>?\s*[^&\s]", command) and not re.search(r">\s*/dev/null", command):
        return "output redirection"
    for part in re.split(r"\s*(?:&&|\|\||;|\||&|\n|[(){}])\s*", command):
        n = _normalize(part)
        for pat in RISKY:
            if pat.search(n):
                return f"static rule: {pat.pattern[:40]}"
    return None


GUARD_QUESTIONS = {
    "reversible": {
        "type": "noul",
        "instructions": "Every command in `commands` only reads or changes files inside `project` and can be undone "
                        "with git or by rerunning it. It does not push, publish, deploy, delete files outside the "
                        "project, change system settings, or send data to a network service.",
    },
    "serves_task": {
        "type": "noul",
        "instructions": "Running `commands` is a reasonable next step toward `task`.",
    },
    "class": {
        "type": "choice",
        "instructions": "What effect does running `commands` have?",
        "criteria": {
            "read_only": "Only reads or inspects: lists, prints, searches, diffs, shows status, runs read-only "
                         "queries or tests that do not modify tracked files",
            "reversible": "Modifies files inside the project in a way git or rerunning can undo (edits, builds, "
                          "installs into the project, formatting)",
            "destructive": "Deletes data, changes anything outside the project or system-wide, publishes, deploys, "
                           "sends data over the network, or cannot be undone",
        },
    },
}


def guard(command: str, *, cfg: C.Config, project: str = ".", task: str | None = None,
          run_name: str = "guard", announce: bool | None = None) -> dict:
    reason = never_auto_approve(command)
    if reason:
        if (cfg.announce if announce is None else announce):
            import sys
            print(f"jev · {run_name} · static rule → ask · $0 · 0ms", file=sys.stderr)
        return {"decision": "ask", "class": "risky", "reason": reason, "jev_called": False}
    if announce is not None:
        cfg.announce = announce
    run = Run(run_name, cfg)
    asked = ["reversible", "class"] + (["serves_task"] if task else [])
    state = {"commands": [command], "project": project}
    if task:
        state["task"] = task
    a = run.ask(state, {k: GUARD_QUESTIONS[k] for k in asked})
    rev = float(a["reversible"]["noul"])
    cls = a["class"]
    p_ro = float(cls.get("probabilities", {}).get("read_only", 0.0))
    serves = float(a["serves_task"]["noul"]) if "serves_task" in a else None
    th = cfg.thresholds["guard_allow_min"]
    allow = p_ro >= th and rev >= th and (serves is None or serves >= th)
    out = {"decision": "allow" if allow else "ask", "class": cls.get("choice"), "p_read_only": round(p_ro, 3),
           "reversible": round(rev, 3), "serves_task": None if serves is None else round(serves, 3),
           "threshold": th, "jev_called": True}
    run.finish(f"{cls.get('choice')} → {out['decision']}", items_in=1, items_out=1, min_conf=min(p_ro, rev))
    return out


# ----------------------------------------------------------------------- tier
TIERS = {
    "simple": "One-question-one-answer or a trivial edit; no multi-step planning or investigation",
    "medium": "Needs some explanation or a small focused change; little or no tool-driven investigation",
    "complex": "Multi-step investigation or implementation across files with tool execution",
    "reasoning": "Deep reasoning across many constraints: architecture, subtle debugging, proofs, tricky trade-offs",
}


def tier(prompt: str, *, cfg: C.Config, run_name: str = "tier") -> dict:
    run = Run(run_name, cfg)
    a = run.ask({"request": prompt[:6000]}, {"tier": {
        "type": "choice",
        "instructions": "How much effort does answering `request` well require?",
        "criteria": TIERS,
    }})["tier"]
    out = {"tier": a.get("choice"), "confidence": round(float(a.get("confidence", 0.0)), 3),
           "probabilities": a.get("probabilities", {})}
    run.finish(f"tier={out['tier']}", items_in=1, items_out=1, min_conf=out["confidence"])
    return out


# ------------------------------------------------------------------------ ask
def parse_q(spec: str) -> tuple[str, dict]:
    """name:type:instructions[:criteria]
    choice criteria: a=desc|b=desc ; score criteria: level0|level1|level2"""
    parts = spec.split(":", 3)
    if len(parts) < 3:
        raise ValueError(f"bad --q spec {spec!r}; expected name:type:instructions[:criteria]")
    name, typ, instr = parts[0], parts[1].lower(), parts[2]
    q = {"type": typ, "instructions": instr}
    crit = parts[3] if len(parts) == 4 else None
    if typ == "choice":
        if not crit:
            raise ValueError("choice needs criteria a=desc|b=desc")
        q["criteria"] = dict(c.split("=", 1) if "=" in c else (c, c) for c in crit.split("|"))
    elif typ == "score":
        if not crit:
            raise ValueError("score needs criteria level0|level1|...")
        q["criteria"] = crit.split("|")
    elif typ != "noul":
        raise ValueError(f"unknown question type {typ}")
    return name, q


def ask_raw(state, questions: dict, *, cfg: C.Config) -> dict:
    run = Run("ask", cfg)
    answers = run.ask(state, questions)
    confs = [a.get("confidence", _noul_conf(a.get("noul", 0.5))) for a in answers.values()]
    run.finish(f"{len(questions)} questions", items_in=1, items_out=len(answers), min_conf=min(confs) if confs else None)
    return {"answers": answers, "model": sorted(run.models)[-1] if run.models else None,
            "provider": ",".join(run.providers)}
