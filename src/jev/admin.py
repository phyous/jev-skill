"""status / doctor / cost / savings / uninstall."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from . import config as C
from . import hooks as H
from .providers import PROVIDERS, PROVIDER_INFO

REPO = "phyous/jev-skill"


def _usage() -> list[dict]:
    p = C.usage_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def status() -> dict:
    cfg = C.Config.load()
    st = C.load_state()
    provs = []
    for p in cfg.providers:
        key = C.read_key(p)
        provs.append({"provider": p, "configured": bool(key) or p == "mock",
                      "key_hint": f"…{key[-4:]}" if key else None,
                      "pins_version": PROVIDERS[p].pins_version if p in PROVIDERS else None})
    seen, evald = st.get("last_seen_model"), st.get("last_eval_model")
    warnings = []
    if not any(x["configured"] for x in provs):
        warnings.append("No provider configured. Run `jev auth` in your terminal (the agent must not handle keys).")
    if any(x["provider"] == "vercel" and x["configured"] for x in provs):
        warnings.append("Vercel cannot pin or report the resolved Jev version; eval staleness can't be verified there.")
    if seen and evald and seen != evald:
        warnings.append(f"Evals are stale: last evaluated {evald}, now seeing {seen}. Run `jev eval gates`.")
    return {
        "version": C.__version__,
        "model": cfg.model,
        "providers": provs,
        "active_provider": next((x["provider"] for x in provs if x["configured"]), None),
        "last_seen_model": seen,
        "last_eval_model": evald,
        "hooks": {h: H.status(h) for h in H.detect_harnesses()},
        "warnings": warnings,
    }


# ---------------------------------------------------------------------- doctor
def _skill_installed(harness: str) -> tuple[bool, str]:
    home = Path.home()
    if harness == "claude":
        if (home / ".claude" / "skills" / "jev" / "SKILL.md").exists():
            return True, "~/.claude/skills/jev"
        try:
            data = json.loads((home / ".claude" / "plugins" / "installed_plugins.json").read_text())
            for k in (data.get("plugins") or {}):
                if k.startswith("jev@"):
                    return True, f"plugin {k}"
        except Exception:
            pass
        return False, "not found (plugin jev@jev-skill or ~/.claude/skills/jev)"
    if harness == "codex":
        for p in [home / ".agents" / "skills" / "jev", home / ".codex" / "skills" / "jev"]:
            if (p / "SKILL.md").exists():
                return True, str(p).replace(str(home), "~")
        cache = home / ".codex" / "plugins" / "cache"
        if cache.exists():
            for p in cache.glob("*/jev/*/skills/jev/SKILL.md"):
                return True, f"codex plugin jev@{p.parents[4].name}"
        return False, "not found (codex plugin jev or ~/.agents/skills/jev)"
    return False, "unknown harness"


def _latest_tag() -> str | None:
    try:
        out = subprocess.run(["git", "ls-remote", "--tags", "--refs", f"https://github.com/{REPO}.git"],
                             capture_output=True, text=True, timeout=8)
        if out.returncode != 0:
            return None
        tags = [l.split("refs/tags/")[1] for l in out.stdout.splitlines() if "refs/tags/v" in l]
        if not tags:
            return ""
        return sorted(tags, key=lambda t: [int(x) if x.isdigit() else 0 for x in t.lstrip("v").split(".")])[-1]
    except Exception:
        return None


def doctor(live: bool = True) -> tuple[list[tuple[str, str, str]], int]:
    """Returns rows (mark, check, detail) and exit code."""
    from .auth import validate
    rows: list[tuple[str, str, str]] = []
    cfg = C.Config.load()

    tag = _latest_tag()
    if tag is None:
        rows.append(("!", "version", f"{C.__version__} (couldn't reach GitHub to compare)"))
    elif tag == "":
        rows.append(("✓", "version", f"{C.__version__} (no release tags yet; installed from a branch)"))
    elif tag.lstrip("v") == C.__version__:
        rows.append(("✓", "version", f"{C.__version__} is the latest tag"))
    else:
        rows.append(("!", "version", f"{C.__version__} installed, latest is {tag}: re-run INSTALL.md step 3"))

    uv = shutil.which("uv")
    rows.append(("✓" if uv else "✗", "uv", uv or "missing: curl -LsSf https://astral.sh/uv/install.sh | sh"))
    jb = shutil.which("jev")
    rows.append(("✓" if jb else "✗", "jev on PATH", jb or "missing: add ~/.local/bin to PATH (uv tool update-shell)"))

    configured = [p for p in cfg.providers if C.read_key(p)]
    if not configured:
        rows.append(("✗", "provider key", "none: the user must run `jev auth --web` (or `jev auth` in a terminal)"))
    for p in configured:
        mode = C.key_mode_ok(p)
        if mode is False:
            rows.append(("✗", f"key mode {p}", f"chmod 600 {C.keys_dir() / p}"))
        elif mode is None:
            rows.append(("✓", f"key {p}", "from TYPESAFE_API_KEY env"))
        else:
            rows.append(("✓", f"key {p}", "0600"))
        if live:
            import time
            t0 = time.monotonic()
            ok, info = validate(p, cfg)
            ms = int((time.monotonic() - t0) * 1000)
            rows.append(("✓" if ok else "✗", f"live {p}", f"{info} · {ms}ms" if ok else info))
            if ok and info:
                C.save_state({"last_seen_model": info})

    for h in H.detect_harnesses():
        ok, where = _skill_installed(h)
        rows.append(("✓" if ok else "✗", f"skill {h}", where))
        for which, on in H.status(h).items():
            if on:
                # dry run: a risky command must short-circuit with no decision and no network
                out = H.run_permission_request(json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push --force"}, "cwd": "/tmp"})) if which == "guard" else ""
                rows.append(("✓" if out == "" else "✗", f"hook {h}:{which}", "registered · dry run ok" + (" · approve via /hooks in Codex" if h == "codex" else "")))

    try:
        C.home().mkdir(parents=True, exist_ok=True)
        with open(C.usage_path(), "a"):
            pass
        rows.append(("✓", "usage log", str(C.usage_path()).replace(str(Path.home()), "~")))
    except OSError as e:
        rows.append(("✗", "usage log", str(e)))

    st = C.load_state()
    seen, evald = st.get("last_seen_model"), st.get("last_eval_model")
    if seen and evald and seen != evald:
        rows.append(("!", "evals", f"stale: evaluated {evald}, running {seen}"))
    elif evald:
        rows.append(("✓", "evals", f"current for {evald}"))
    else:
        rows.append(("!", "evals", "never run on this machine (`jev eval gates`)"))

    code = 1 if any(m == "✗" for m, _, _ in rows) else 0
    return rows, code


# ------------------------------------------------------------------ cost/save
def cost(days: int | None = None) -> dict:
    recs = _usage()
    by_day, by_sub, by_prov = defaultdict(float), defaultdict(float), defaultdict(float)
    calls = 0
    for r in recs:
        c = float(r.get("cost_usd") or 0)
        by_day[r["ts"][:10]] += c
        by_sub[r["subcommand"]] += c
        by_prov[r.get("provider") or "?"] += c
        calls += int(r.get("calls") or 0)
    rnd = lambda d: {k: round(v, 6) for k, v in sorted(d.items())}
    return {"total_usd": round(sum(by_sub.values()), 6), "requests": calls, "invocations": len(recs),
            "by_day": rnd(by_day), "by_subcommand": rnd(by_sub), "by_provider": rnd(by_prov)}


def savings() -> dict:
    cfg = C.Config.load()
    saved_tokens = 0
    spend = 0.0
    for r in _usage():
        spend += float(r.get("cost_usd") or 0)
        n_in, n_out = int(r.get("items_in") or 0), int(r.get("items_out") or 0)
        if r.get("subcommand") in ("filter", "rank", "pick") and n_in > 0:
            saved_tokens += int(int(r.get("input_tokens") or 0) * max(0, n_in - n_out) / n_in)
    agent_usd = saved_tokens * cfg.agent_input_price_per_mtok / 1_000_000
    return {"agent_tokens_kept_out_of_context": saved_tokens, "estimated_agent_usd_saved": round(agent_usd, 4),
            "jev_spend_usd": round(spend, 6), "agent_input_price_per_mtok": cfg.agent_input_price_per_mtok,
            "net_usd": round(agent_usd - spend, 4),
            "note": "Estimate: tokens of dropped items, priced at your agent's input rate (config)."}


def uninstall(keep_keys: bool = True, purge: bool = False) -> list[str]:
    msgs = []
    for h in H.detect_harnesses():
        for which, on in H.status(h).items():
            if on:
                msgs.append(H.set_hook(h, which, False))
    for p in [Path.home() / ".agents/skills/jev", Path.home() / ".claude/skills/jev"]:
        if p.is_symlink() or p.exists():
            if p.is_symlink():
                p.unlink()
            else:
                shutil.rmtree(p)
            msgs.append(f"removed {p}")
    if shutil.which("claude"):
        r = subprocess.run(["claude", "plugin", "uninstall", "jev@jev-skill"], capture_output=True, text=True)
        if r.returncode == 0:
            msgs.append("claude plugin jev@jev-skill uninstalled")
    if shutil.which("codex"):
        r = subprocess.run(["codex", "plugin", "remove", "jev@jev-skill"], capture_output=True, text=True)
        if r.returncode == 0:
            msgs.append("codex plugin jev@jev-skill removed")
    if purge:
        shutil.rmtree(C.home(), ignore_errors=True)
        msgs.append(f"purged {C.home()}")
    elif not keep_keys:
        shutil.rmtree(C.keys_dir(), ignore_errors=True)
        msgs.append("removed keys")
    msgs.append("finally run: uv tool uninstall jev-skill")
    return msgs
