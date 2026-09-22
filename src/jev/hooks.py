"""Hook runtimes (called by Claude Code / Codex) and enable/disable toggles.

Both hooks fail open to the *normal* flow: any error, timeout, or missing key
produces no output and exit 0, so the harness behaves as if the hook were absent.
The guard can only ever return `allow`; it never denies.
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from . import config as C

TAG = "# jev-skill"
HOOK_TIMEOUT_S = 15
EVENTS = {"guard": ("PermissionRequest", "permission-request", "Bash"),
          "tier": ("UserPromptSubmit", "prompt-submit", None)}


# ------------------------------------------------------------------- runtime
def run_permission_request(raw: str) -> str:
    """Return stdout for a PermissionRequest hook ('' = no decision)."""
    from .commands import guard
    try:
        data = json.loads(raw)
    except Exception:
        return ""
    if data.get("tool_name") != "Bash":
        return ""
    ti = data.get("tool_input") or {}
    cmd = ti.get("command")
    if isinstance(cmd, list):
        cmd = " ".join(cmd)
    if not isinstance(cmd, str) or not cmd.strip():
        return ""
    desc = ti.get("description")
    # Codex fills description with an approval question, not a task (turn_id marks Codex).
    task = desc if isinstance(desc, str) and desc.strip() and "turn_id" not in data else None
    cfg = C.Config.load()
    cfg.timeout_s = min(cfg.timeout_s, 8.0)
    cfg.announce = False
    try:
        res = guard(cmd, cfg=cfg, project=data.get("cwd", "."), task=task, run_name="guard-hook")
    except Exception:
        return ""
    if res.get("decision") == "allow":
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                                  "decision": {"behavior": "allow"}}})
    return ""


def run_prompt_submit(raw: str) -> str:
    from .commands import tier
    try:
        data = json.loads(raw)
    except Exception:
        return ""
    prompt = data.get("prompt") or data.get("user_prompt") or ""
    if not isinstance(prompt, str) or len(prompt.strip()) < 3 or prompt.strip().startswith("/"):
        return ""
    cfg = C.Config.load()
    cfg.timeout_s = min(cfg.timeout_s, 5.0)
    cfg.announce = False
    try:
        res = tier(prompt, cfg=cfg, run_name="tier-hook")
    except Exception:
        return ""
    hint = {
        "simple": "Answer directly; skip planning and extended exploration.",
        "medium": "Keep planning brief; investigate only what the request needs.",
        "complex": "Plan the steps; investigate before editing.",
        "reasoning": "Think carefully; consider constraints and trade-offs before acting.",
    }.get(res["tier"], "")
    ctx = f"[jev tier={res['tier']} conf={res['confidence']:.2f}] {hint} (advisory; override if wrong)"
    return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}})


# ------------------------------------------------------------------- toggles
def harness_files() -> dict[str, Path]:
    return {"claude": Path.home() / ".claude" / "settings.json", "codex": Path.home() / ".codex" / "hooks.json"}


def detect_harnesses() -> list[str]:
    out = []
    if (Path.home() / ".claude").exists() or shutil.which("claude"):
        out.append("claude")
    if (Path.home() / ".codex").exists() or shutil.which("codex"):
        out.append("codex")
    return out


def jev_bin() -> str:
    p = shutil.which("jev")
    if p:
        return p
    return str(Path(sys.argv[0]).resolve())


def _load(path: Path) -> dict:
    if path.exists():
        txt = path.read_text()
        return json.loads(txt) if txt.strip() else {}
    return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(f"{path.name}.jev-backup-{int(time.time())}")
        shutil.copy2(path, backup)
    tmp = path.with_suffix(path.suffix + ".jev-tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def _ours(group: dict) -> bool:
    return any(TAG in (h.get("command") or "") for h in group.get("hooks", []))


def status(harness: str) -> dict[str, bool]:
    path = harness_files()[harness]
    try:
        data = _load(path)
    except Exception:
        return {k: False for k in EVENTS}
    hooks = data.get("hooks", {})
    return {k: any(_ours(g) for g in hooks.get(ev, [])) for k, (ev, _, _) in EVENTS.items()}


def set_hook(harness: str, which: str, enabled: bool) -> str:
    path = harness_files()[harness]
    data = _load(path)
    event, sub, matcher = EVENTS[which]
    hooks = data.setdefault("hooks", {})
    groups = [g for g in hooks.get(event, []) if not _ours(g)]
    if enabled:
        entry = {"type": "command", "command": f"{jev_bin()} hook {sub} {TAG}", "timeout": HOOK_TIMEOUT_S}
        if harness == "codex":
            entry["statusMessage"] = "Checking with Jev"
        group = {"hooks": [entry]}
        if matcher:
            group = {"matcher": matcher, **group}
        groups.append(group)
    if groups:
        hooks[event] = groups
    else:
        hooks.pop(event, None)
    _save(path, data)
    note = ""
    if harness == "codex" and enabled:
        note = " (Codex: approve it via /hooks before it runs)"
    return f"{harness}: {which} hook {'enabled' if enabled else 'disabled'} in {path}{note}"
