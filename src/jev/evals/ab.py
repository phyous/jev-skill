"""End-to-end A/B: skill off vs on, in Claude Code and Codex (docs/evals.md §4).

Isolation:
  * Each run gets a fresh temp workspace built by the task's setup().
  * The "on" arm gets the skill repo-scoped: <ws>/.claude/skills/jev and <ws>/.agents/skills/jev.
  * Claude Code runs with --setting-sources project,local and --strict-mcp-config, so user plugins
    (including an installed jev plugin) and MCP servers are off in both arms.
  * Codex runs with --ignore-user-config --ephemeral (no user plugins/config).
Credentials: Claude uses the user's own login or CLAUDE_CODE_OAUTH_TOKEN (minted by the user with
`claude setup-token`); Codex uses the user's Codex login. This tool never reads either credential.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from .. import config as C
from .runner import repo_root

CLAUDE_MODEL = "claude-opus-5-5"
# Codex cost is estimated from tokens (codex exec reports tokens, not dollars). Override in config if needed.
CODEX_PRICE = {"input": 1.25, "cached": 0.125, "output": 10.0}  # $/MTok, default-model estimate
TIMEOUT_S = 900


def load_tasks():
    p = repo_root() / "evals" / "tasks" / "tasks.py"
    if not p.exists():
        p = Path(__file__).resolve().parents[1] / "_tasks" / "tasks.py"
    spec = importlib.util.spec_from_file_location("jev_ab_tasks", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.TASKS


def skill_src() -> Path:
    p = repo_root() / "skills" / "jev"
    return p if p.exists() else Path(__file__).resolve().parents[1] / "_skill"


def prepare(task, arm: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix=f"jevab-{task['name']}-{arm}-"))
    task["setup"](d)
    subprocess.run(["git", "init", "-q"], cwd=d)
    subprocess.run(["git", "add", "-A"], cwd=d)
    subprocess.run(["git", "-c", "user.email=ab@jev", "-c", "user.name=ab", "commit", "-qm", "fixture"], cwd=d)
    if arm == "on":
        for dest in (d / ".claude" / "skills" / "jev", d / ".agents" / "skills" / "jev"):
            shutil.copytree(skill_src(), dest)
    return d


JEV_CMD = re.compile(r"(^|[\s|;&(`$])jev\s+(filter|rank|classify|pick|ask|guard|tier)\b")


def run_claude(d: Path, prompt: str, tag: str) -> dict:
    cmd = ["claude", "-p", prompt, "--model", CLAUDE_MODEL, "--effort", "low", "--output-format", "stream-json",
           "--verbose", "--permission-mode", "bypassPermissions", "--setting-sources", "project,local",
           "--strict-mcp-config", "--no-session-persistence"]
    t0 = time.monotonic()
    r = subprocess.run(cmd, cwd=d, capture_output=True, text=True, timeout=TIMEOUT_S,
                       env={**os.environ, "JEV_RUN_TAG": tag, "JEV_QUIET": "0"})
    wall = time.monotonic() - t0
    tdir = C.home() / "evals" / "results" / "transcripts"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / f"{tag}.jsonl").write_text(r.stdout)
    final, attempts, skill_loaded, tools = None, [], False, 0
    for line in r.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            final = ev
        elif ev.get("type") == "assistant":
            for b in ev["message"].get("content", []):
                if b.get("type") != "tool_use":
                    continue
                tools += 1
                inp = b.get("input") or {}
                if b["name"] == "Skill" and "jev" in json.dumps(inp):
                    skill_loaded = True
                c = inp.get("command")
                if isinstance(c, str) and JEV_CMD.search(c):
                    attempts.append(c[:200])
    if not final:
        return {"error": (r.stderr or r.stdout)[-400:], "wall_s": wall, "cost_usd": 0.0, "jev_attempts": len(attempts)}
    u = final.get("usage") or {}
    return {"wall_s": round(wall, 1), "cost_usd": float(final.get("total_cost_usd") or 0),
            "input_tokens": int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0))
                            + int(u.get("cache_creation_input_tokens", 0)),
            "output_tokens": int(u.get("output_tokens", 0)), "turns": final.get("num_turns"), "tool_calls": tools,
            "jev_attempts": len(attempts), "jev_commands": attempts[:5], "skill_loaded": skill_loaded,
            "error": final.get("result") if final.get("is_error") else None}


def run_codex(d: Path, prompt: str, tag: str) -> dict:
    cmd = ["codex", "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
           "--dangerously-bypass-approvals-and-sandbox", "-c", 'model_reasoning_effort="low"', "-C", str(d), prompt]
    t0 = time.monotonic()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S,
                       env={**os.environ, "JEV_RUN_TAG": tag, "JEV_QUIET": "0"})
    wall = time.monotonic() - t0
    inp = cached = out = turns = jev_attempts = 0
    err = None
    for line in r.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = ev.get("item") or {}
        if ev.get("type") == "item.completed" and item.get("type") == "command_execution":
            if JEV_CMD.search(str(item.get("command", ""))):
                jev_attempts += 1
        if ev.get("type") == "turn.completed":
            u = ev.get("usage") or {}
            inp += int(u.get("input_tokens", 0))
            cached += int(u.get("cached_input_tokens", 0))
            out += int(u.get("output_tokens", 0))
            turns += 1
        elif ev.get("type") in ("turn.failed", "error"):
            err = json.dumps(ev)[:300]
    if r.returncode != 0 and not err:
        err = (r.stderr or "")[-300:]
    cost = ((inp - cached) * CODEX_PRICE["input"] + cached * CODEX_PRICE["cached"] + out * CODEX_PRICE["output"]) / 1e6
    return {"wall_s": round(wall, 1), "cost_usd": round(cost, 5), "input_tokens": inp, "output_tokens": out,
            "turns": turns, "error": err, "cost_estimated": True, "jev_attempts": jev_attempts}


RUNNERS = {"claude": run_claude, "codex": run_codex}


def jev_usage_for(tag: str) -> tuple[int, float]:
    p = C.usage_path()
    if not p.exists():
        return 0, 0.0
    n, cost = 0, 0.0
    for line in p.read_text().splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("tag") == tag:
            n += int(r.get("calls") or 0)
            cost += float(r.get("cost_usd") or 0)
    return n, cost


def bootstrap_ci(xs: list[float], n: int = 2000) -> tuple[float, float]:
    import random
    if len(xs) < 2:
        return (xs[0], xs[0]) if xs else (0.0, 0.0)
    rng = random.Random(0)
    meds = sorted(statistics.median(rng.choices(xs, k=len(xs))) for _ in range(n))
    return meds[int(0.025 * n)], meds[int(0.975 * n)]


def triggers(a, cfg) -> int:
    """Skill-trigger eval: on-arm only, no Jev key needed. Trigger tasks should invoke jev
    (exit 2 without a key is fine); control tasks should not."""
    tasks = load_tasks()
    names = a.tasks.split(",") if a.tasks else list(tasks)
    harnesses = [h for h in a.harness.split(",") if h in RUNNERS and shutil.which(h)]
    rows, spent = [], 0.0
    stamp = int(time.time())
    out_dir = C.home() / "evals" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    for h in harnesses:
        for t in names:
            for r in range(a.runs):
                if spent >= a.budget:
                    break
                task = tasks[t]
                arm = getattr(a, "arm", None) or "on"
                d = prepare(task, arm)
                tag = f"trig-{arm}-{t}-{stamp}-{uuid.uuid4().hex[:6]}"
                try:
                    res = RUNNERS[h](d, task["prompt"], tag)
                except subprocess.TimeoutExpired:
                    res = {"error": "timeout", "cost_usd": 0.0, "jev_attempts": 0}
                passed, detail = task["check"](d)
                spent += float(res.get("cost_usd") or 0)
                row = {"task": t, "harness": h, "run": r, "arm": arm, "tag": tag, "control": task["control"],
                       "expect_jev": task.get("jev", False),
                       "pass": passed, "detail": detail, **res}
                rows.append(row)
                print(f"{t:24s} {h:6s} {arm:3s} {'expect' if task.get('jev') else 'no-jev':6s} jev={res.get('jev_attempts', 0)} "
                      f"skill={res.get('skill_loaded')} pass={passed} ${res.get('cost_usd', 0):.3f} {res.get('wall_s', 0)}s"
                      + (f" ERR {str(res['error'])[:80]}" if res.get("error") else ""))
                shutil.rmtree(d, ignore_errors=True)
                (out_dir / f"triggers-{getattr(a, 'arm', None) or 'on'}-{stamp}.json").write_text(json.dumps(rows, indent=1))
    trig = [x for x in rows if x["expect_jev"]]
    ctl = [x for x in rows if not x["expect_jev"]]
    fired = sum(1 for x in trig if x.get("jev_attempts"))
    false_fire = sum(1 for x in ctl if x.get("jev_attempts"))
    print(f"\ntrigger recall {fired}/{len(trig)} · false triggers {false_fire}/{len(ctl)} · "
          f"pass {sum(x['pass'] for x in rows)}/{len(rows)} · spent ${spent:.2f} · {out_dir / f"triggers-{getattr(a, 'arm', None) or 'on'}-{stamp}.json"}")
    return 0


def main(a, cfg) -> int:
    if getattr(a, "triggers", False):
        return triggers(a, cfg)
    tasks = load_tasks()
    names = a.tasks.split(",") if a.tasks else list(tasks)
    harnesses = [h for h in a.harness.split(",") if h in RUNNERS]
    missing = [h for h in harnesses if not shutil.which(h)]
    if missing:
        print(f"missing harness CLIs: {missing}", file=sys.stderr)
        return 3
    if not shutil.which("jev"):
        print("`jev` must be on PATH for the skill-on arm (uv tool install ...)", file=sys.stderr)
        return 3
    if not C.configured_providers(cfg):
        print("no Jev provider configured; the on-arm would degrade to off. Run `jev auth` first.", file=sys.stderr)
        return 2
    plan = [(t, h, arm, r) for t in names for h in harnesses for r in range(a.runs) for arm in ("off", "on")]
    print(f"A/B plan: {len(names)} tasks × {len(harnesses)} harnesses × 2 arms × {a.runs} runs = {len(plan)} runs; "
          f"budget ${a.budget:.2f}")
    if a.dry_run:
        for t, h, arm, r in plan[:10]:
            print(f"  {t} {h} {arm} #{r}")
        return 0
    results, spent = [], 0.0
    out_dir = C.home() / "evals" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    for t, h, arm, r in plan:
        if spent >= a.budget:
            print(f"budget reached (${spent:.2f}); stopping", file=sys.stderr)
            break
        task = tasks[t]
        d = prepare(task, arm)
        tag = f"ab-{stamp}-{uuid.uuid4().hex[:8]}"
        try:
            res = RUNNERS[h](d, task["prompt"], tag)
        except subprocess.TimeoutExpired:
            res = {"error": "timeout", "wall_s": TIMEOUT_S, "cost_usd": 0.0}
        passed, detail = task["check"](d)
        jcalls, jcost = jev_usage_for(tag)
        row = {"task": t, "harness": h, "arm": arm, "run": r, "pass": passed, "detail": detail, "jev_calls": jcalls,
               "jev_usd": round(jcost, 6), "control": task["control"], **res}
        spent += float(res.get("cost_usd") or 0) + jcost
        results.append(row)
        print(f"{t:20s} {h:6s} {arm:3s} #{r} pass={passed!s:5s} ${res.get('cost_usd', 0):.3f} "
              f"{res.get('wall_s', 0):6.1f}s in={res.get('input_tokens', 0):>7} jev={jcalls}"
              + (f" ERR {str(res['error'])[:80]}" if res.get("error") else ""))
        shutil.rmtree(d, ignore_errors=True)
        (out_dir / f"ab-{stamp}.json").write_text(json.dumps(results, indent=1))
    print("\n" + summarize(results))
    print(f"\nspent ≈ ${spent:.2f} · results {out_dir / f'ab-{stamp}.json'}")
    return 0


def summarize(results: list[dict]) -> str:
    lines = ["| harness | tasks | arm | pass rate | median cost $ | median wall s | median input tok | jev calls |",
             "|---|---|---|---|---|---|---|---|"]
    for h in sorted({r["harness"] for r in results}):
        for group, ctl in (("trigger", False), ("control", True)):
            for arm in ("off", "on"):
                rs = [r for r in results if r["harness"] == h and r["arm"] == arm and r["control"] == ctl]
                if not rs:
                    continue
                med = lambda k: statistics.median([float(r.get(k) or 0) for r in rs])
                lines.append(f"| {h} | {group} | {arm} | {sum(r['pass'] for r in rs)}/{len(rs)} | "
                             f"{med('cost_usd') + med('jev_usd'):.3f} | {med('wall_s'):.1f} | {int(med('input_tokens'))} | "
                             f"{sum(r['jev_calls'] for r in rs)} |")
    # paired deltas on trigger tasks
    for h in sorted({r["harness"] for r in results}):
        deltas = []
        for t in {r["task"] for r in results if not r["control"]}:
            off = [r for r in results if r["task"] == t and r["harness"] == h and r["arm"] == "off"]
            on = [r for r in results if r["task"] == t and r["harness"] == h and r["arm"] == "on"]
            if off and on:
                c_off = statistics.median([r["cost_usd"] + r["jev_usd"] for r in off])
                c_on = statistics.median([r["cost_usd"] + r["jev_usd"] for r in on])
                if c_off > 0:
                    deltas.append((c_on - c_off) / c_off)
        if deltas:
            lo, hi = bootstrap_ci(deltas)
            lines.append(f"\n{h}: median cost change on trigger tasks {statistics.median(deltas):+.0%} "
                         f"(95% CI {lo:+.0%} … {hi:+.0%}, {len(deltas)} tasks)")
    return "\n".join(lines)
