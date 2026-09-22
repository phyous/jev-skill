"""Mine agreement-gate cases from local Claude Code and Codex transcripts.

Output: ~/.config/typesafe/evals/mined/{filter,rank,pick,classify}.jsonl
Nothing here is ever committed or uploaded; `jev eval gates --local` sends the
mined items to your configured Jev provider, same as normal use.

Labels come from what the agent actually did next:
  filter/rank  grep/rg hits (>= 20) -> "used" = files the agent then read/edited
  pick         snapshot (read_page/find/browser_snapshot) -> element ref it acted on
  classify     shell commands, labelled by Claude Opus 5.5 at low effort (--claude-label)
"""
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import subprocess
from pathlib import Path

from .. import config as C

SEARCH_CMD = re.compile(r"(^|[\s|;&(])(rg|grep|egrep|ag|ack|git\s+grep)\b")
HIT_LINE = re.compile(r"^(?P<path>[^\s:][^:]{0,300}?):(?P<line>\d+)[:-]")
PATH_TOKEN = re.compile(r"(?:^|[\s'\"=])((?:\.{0,2}/)?[\w@.\-]+(?:/[\w@.\-]+)+\.\w{1,8})")
READ_CMD = re.compile(r"\b(cat|sed|head|tail|nl|less|bat|view|awk)\b")
LOOKAHEAD = 12

SECRET = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9\-]{10,}|"
    r"eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}|"
    r"(?i:(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*['\"]?[^\s'\"]{8,}))"
)


def scrub(s: str) -> str:
    return SECRET.sub("[REDACTED]", s)


def _sensitive(s: str) -> bool:
    return bool(re.search(r"\.env\b|id_rsa|\.aws/credentials|\.netrc|keys/", s))


# ------------------------------------------------------------- event streams
def claude_sessions(root: Path):
    """Yield (session_id, events). Event: dict(kind=use|result|text|user, ...)"""
    for f in sorted(root.glob("**/*.jsonl")):
        events, names = [], {}
        for line in f.open(errors="replace"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            msg = r.get("message") or {}
            content = msg.get("content")
            role = msg.get("role") or r.get("type")
            if isinstance(content, str) and role == "user":
                events.append({"kind": "user", "text": content})
                continue
            if not isinstance(content, list):
                continue
            for b in content:
                t = b.get("type")
                if t == "text" and role == "assistant":
                    events.append({"kind": "text", "text": b.get("text", "")})
                elif t == "text" and role == "user":
                    events.append({"kind": "user", "text": b.get("text", "")})
                elif t == "tool_use":
                    names[b["id"]] = b["name"]
                    events.append({"kind": "use", "id": b["id"], "name": b["name"], "input": b.get("input") or {}})
                elif t == "tool_result":
                    c = b.get("content")
                    if isinstance(c, list):
                        c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
                    events.append({"kind": "result", "id": b.get("tool_use_id"), "name": names.get(b.get("tool_use_id"), ""),
                                   "text": c if isinstance(c, str) else "", "error": bool(b.get("is_error"))})
        yield f"claude:{f.stem}", events


def codex_user_rollouts() -> list[Path]:
    db = Path.home() / ".codex" / "state_5.sqlite"
    paths = []
    if db.exists():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            for (p,) in con.execute("select rollout_path from threads where source not like '{%'"):
                if p and Path(p).exists():
                    paths.append(Path(p))
            con.close()
        except sqlite3.Error:
            pass
    if not paths:
        for d in ("sessions", "archived_sessions"):
            paths += sorted((Path.home() / ".codex" / d).glob("**/rollout-*.jsonl"))
    return paths


def codex_sessions():
    for f in codex_user_rollouts():
        events = []
        for line in f.open(errors="replace"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            p = r.get("payload") or {}
            if r.get("type") == "response_item" and p.get("type") == "message":
                txt = " ".join(c.get("text", "") for c in p.get("content", []) if isinstance(c, dict))
                events.append({"kind": "user" if p.get("role") == "user" else "text", "text": txt})
            elif r.get("type") == "event_msg" and p.get("type") == "item_completed":
                it = p.get("item") or {}
                if it.get("type") == "CommandExecution":
                    cmd = it.get("command")
                    if isinstance(cmd, list):
                        cmd = cmd[-1] if len(cmd) >= 3 and cmd[-2] in ("-lc", "-c") else " ".join(cmd)
                    events.append({"kind": "use", "id": it.get("id"), "name": "Bash", "input": {"command": cmd}})
                    events.append({"kind": "result", "id": it.get("id"), "name": "Bash",
                                   "text": it.get("aggregated_output") or it.get("stdout") or "", "error": it.get("status") == "failed"})
                elif it.get("type") == "FileChange":
                    for ch in it.get("changes") or []:
                        path = ch.get("path") if isinstance(ch, dict) else None
                        if path:
                            events.append({"kind": "use", "id": None, "name": "Edit", "input": {"file_path": path}})
                elif it.get("type") == "McpToolCall":
                    events.append({"kind": "use", "id": it.get("id"), "name": f"mcp__{it.get('server')}__{it.get('tool')}",
                                   "input": it.get("arguments") or {}})
                    res = it.get("result") or {}
                    txt = "\n".join(c.get("text", "") for c in (res.get("content") or []) if isinstance(c, dict))
                    events.append({"kind": "result", "id": it.get("id"), "name": f"mcp__{it.get('server')}__{it.get('tool')}",
                                   "text": txt, "error": bool(res.get("isError"))})
        yield f"codex:{f.stem}", events


# ------------------------------------------------------------------- miners
def _paths_touched(ev: dict) -> set[str]:
    inp = ev.get("input") or {}
    out = set()
    for k in ("file_path", "path", "notebook_path"):
        if isinstance(inp.get(k), str):
            out.add(inp[k])
    cmd = inp.get("command")
    if isinstance(cmd, str) and (READ_CMD.search(cmd) or "apply_patch" in cmd):
        out |= set(PATH_TOKEN.findall(cmd))
    return out


def _match(hit_path: str, touched: set[str]) -> bool:
    hp = hit_path.lstrip("./")
    return any(t.endswith(hp) or hp.endswith(t.lstrip("./")) for t in touched if t)


def mine_search(sid: str, events: list[dict]) -> list[dict]:
    cases = []
    uses = [i for i, e in enumerate(events) if e["kind"] == "use"]
    user_prompt = next((e["text"] for e in events if e["kind"] == "user" and e["text"].strip()), "")[:300]
    for ui, i in enumerate(uses):
        e = events[i]
        cmd = (e.get("input") or {}).get("command")
        if e["name"] != "Bash" or not isinstance(cmd, str) or not SEARCH_CMD.search(cmd):
            continue
        res = next((x for x in events[i + 1:i + 4] if x["kind"] == "result" and x.get("id") == e.get("id")), None)
        if not res or res["error"]:
            continue
        hits = [l for l in res["text"].splitlines() if HIT_LINE.match(l)][:300]
        if len(hits) < 20 or _sensitive(cmd):
            continue
        touched = set()
        for j in uses[ui + 1: ui + 1 + LOOKAHEAD]:
            touched |= _paths_touched(events[j])
        used = [k for k, h in enumerate(hits) if _match(HIT_LINE.match(h)["path"], touched)]
        if not used or len(used) > 0.6 * len(hits):
            continue
        desc = (e.get("input") or {}).get("description") or ""
        intent = desc or f"the search `{cmd[:160]}`"
        cases.append({
            "source": sid,
            "question": f"The search hit is relevant to what the agent was looking for ({scrub(intent)}) "
                        f"for the task: {scrub(user_prompt)}",
            "goal": f"{scrub(intent)} (task: {scrub(user_prompt)})",
            "items": [scrub(h[:400]) for h in hits],
            "relevant": used,
        })
    return cases


SNAP_TOOLS = ("read_page", "browser_snapshot", "__find")
ACT_KEYS = ("ref", "element_ref")


def mine_pick(sid: str, events: list[dict]) -> list[dict]:
    cases, snap, last_text = [], None, ""
    for i, e in enumerate(events):
        if e["kind"] == "text":
            last_text = e["text"]
        if e["kind"] == "result" and any(t in e["name"] for t in SNAP_TOOLS) and not e["error"]:
            snap = e["text"]
        if e["kind"] == "use" and snap and ("mcp__" in e["name"]):
            inp = e.get("input") or {}
            ref = next((inp[k] for k in ACT_KEYS if isinstance(inp.get(k), str)), None)
            if not ref or ref not in snap:
                continue
            action = "type" if inp.get("text") or "type" in e["name"] or "form_input" in e["name"] else "click"
            goal = scrub(last_text.strip().split("\n")[0][:300]) or "continue the task"
            cases.append({"source": sid, "goal": goal, "action": action, "snapshot": scrub(snap), "gold_ref": ref})
            snap = None
    return cases


def collect_commands(events: list[dict]) -> list[str]:
    out = []
    for e in events:
        cmd = (e.get("input") or {}).get("command") if e["kind"] == "use" and e["name"] == "Bash" else None
        if isinstance(cmd, str) and 3 < len(cmd) < 300 and not _sensitive(cmd):
            out.append(scrub(cmd.strip()))
    return out


CMD_LABELS = {"vcs": "Git / version-control inspection or operations", "search": "Searching or listing files and code",
              "test": "Running tests", "build": "Compiling, building, or type-checking",
              "package": "Installing or adding dependencies/packages", "inspect": "Reading files, printing, or inspecting the system",
              "other": "Anything else"}


def claude_label(items: list[str]) -> list[str] | None:
    """Label with Claude Opus 5.5 (low effort), headless. Uses the user's own Claude login /
    CLAUDE_CODE_OAUTH_TOKEN; this tool never reads or handles that credential."""
    prompt = ("Label each shell command with exactly one category key. Categories: "
              + json.dumps(CMD_LABELS) + "\nReturn ONLY a JSON array of keys, same order and length as the input."
              + "\nCommands:\n" + json.dumps(items))
    try:
        r = subprocess.run(["claude", "-p", prompt, "--model", "claude-opus-5-5", "--effort", "low",
                            "--output-format", "json", "--setting-sources", "project", "--strict-mcp-config"],
                           capture_output=True, text=True, timeout=300)
        text = json.loads(r.stdout).get("result", "")
        arr = json.loads(text[text.index("["): text.rindex("]") + 1])
        if len(arr) == len(items) and all(a in CMD_LABELS for a in arr):
            return arr
    except Exception:
        return None
    return None


def main(a, cfg) -> int:
    out_dir = C.home() / "evals" / "mined"
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    search, pick, cmds = [], [], []
    harnesses = a.harness.split(",")
    streams = []
    if "claude" in harnesses:
        streams.append(claude_sessions(Path.home() / ".claude" / "projects"))
    if "codex" in harnesses:
        streams.append(codex_sessions())
    n_sessions = 0
    for stream in streams:
        for sid, events in stream:
            n_sessions += 1
            search += mine_search(sid, events)
            pick += mine_pick(sid, events)
            cmds += collect_commands(events)
    rng = random.Random(7)
    counts = {"sessions": n_sessions, "filter": len(search), "rank": len(search), "pick": len(pick)}

    def write(name, rows):
        with open(out_dir / f"{name}.jsonl", "w") as f:
            for i, r in enumerate(rows):
                f.write(json.dumps({"id": f"mined-{name}-{i:04d}", **r}) + "\n")

    write("filter", [{k: c[k] for k in ("source", "question", "items", "relevant")} for c in search])
    write("rank", [{"source": c["source"], "goal": c["goal"], "items": c["items"], "relevant": c["relevant"],
                    "top": len(c["relevant"]) + 3} for c in search])
    write("pick", pick)
    uniq = sorted(set(cmds))
    counts["commands"] = len(uniq)
    if getattr(a, "dry_run", False):
        counts["classify"] = "skipped (--dry-run)"
    else:
        rng.shuffle(uniq)
        sample = uniq[: (a.limit or 60)]
        labels = claude_label(sample) if sample else None
        if labels:
            write("classify", [{"source": "claude-opus-5-5-low", "labels": CMD_LABELS, "items": sample, "gold": labels}])
            counts["classify"] = len(sample)
        else:
            counts["classify"] = "skipped (claude labelling unavailable)"
    print(json.dumps(counts))
    print(f"mined cases written to {out_dir} (local only; never commit)")
    return 0
