"""`jev` command line. JSON (or --format text) on stdout, one announcement line on stderr.

Exit codes: 0 ok · 1 provider/runtime error · 2 not configured (no key) · 3 invalid input
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

from . import config as C

NOT_CONFIGURED = "jev: not configured — ask the user to run `jev auth` in their terminal (never handle the key yourself)"


def read_items(path: str | None) -> list:
    if path and path != "-":
        text = open(path, encoding="utf-8", errors="replace").read()
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        return []
    lines = [l for l in text.splitlines() if l.strip()]
    if lines and all(_is_json(l) for l in lines[:5]):
        out = []
        for l in lines:
            try:
                out.append(json.loads(l))
            except json.JSONDecodeError:
                out.append(l)
        return out
    return lines


def _is_json(s: str) -> bool:
    s = s.strip()
    if not (s.startswith("{") or s.startswith("[")):
        return False
    try:
        json.loads(s)
        return True
    except json.JSONDecodeError:
        return False


def read_text_arg(val: str | None) -> str:
    if val is None or val == "-":
        return sys.stdin.read() if not sys.stdin.isatty() else ""
    if os.path.isfile(val):
        return open(val, encoding="utf-8", errors="replace").read()
    return val


def parse_labels(spec: str) -> dict[str, str]:
    """"bug=Something broken, crashes,feature=New ask" -> split on ',<key>='."""
    parts = re.split(r",\s*(?=[A-Za-z0-9_\-]+=)", spec)
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip()] = v.strip()
        elif p.strip():
            out[p.strip()] = p.strip()
    return out


def emit(obj, fmt: str = "json", text_fn=None) -> None:
    if fmt == "text" and text_fn:
        print(text_fn(obj))
    elif fmt == "pretty":
        print(json.dumps(obj, indent=2, ensure_ascii=False))
    else:
        print(json.dumps(obj, ensure_ascii=False))


def _item_str(x) -> str:
    return x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)


def text_filter(r):
    lines = [f"{k['p']:.2f}{'*' if k.get('borderline') else ' '} {_item_str(k['item'])}" for k in r["kept"]]
    lines.append(f"# kept {r['kept_count']}, dropped {r['dropped_count']} {r['dropped_reasons']} (* = borderline, read it)")
    return "\n".join(lines)


def text_rank(r):
    lines = [f"{k['score']:.2f}{'+' if k.get('widened') else ' '} {_item_str(k['item'])}" for k in r["items"]]
    lines.append(f"# {r['returned']} of {r['total']} (+ = widened past cutoff)")
    return "\n".join(lines)


def text_classify(r):
    lines = [f"{k['label']}\t{k['confidence']:.2f}{'?' if k.get('low_confidence') else ' '}\t{_item_str(k['item'])}"
             for k in r["items"]]
    lines.append(f"# counts {r['counts']} (? = low confidence, see top2 in json)")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jev", description="Fast structured decisions for coding agents (TypeSafe Jev).")
    p.add_argument("--version", action="version", version=f"jev-skill {C.__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def fmt(sp):
        sp.add_argument("--format", choices=["json", "text", "pretty"], default="json")

    a = sub.add_parser("ask", help="raw questions over a state")
    a.add_argument("--state", help="string, file path, or - for stdin")
    a.add_argument("--q", action="append", default=[], help="name:type:instructions[:criteria]")
    a.add_argument("--questions", help="JSON file with a native questions map")
    fmt(a)

    f = sub.add_parser("filter", help="keep items matching a yes/no criterion")
    f.add_argument("question")
    f.add_argument("--in", dest="infile")
    f.add_argument("--min", type=float)
    f.add_argument("--all", action="store_true", help="keep everything (scores only)")
    f.add_argument("--context", help="extra shared context for every item")
    f.add_argument("--label", default="items", help="noun for the announcement, e.g. 'grep hits'")
    fmt(f)

    c = sub.add_parser("classify", help="label each item")
    c.add_argument("--labels", required=True, help="key=desc,key=desc  (or a JSON file)")
    c.add_argument("--in", dest="infile")
    c.add_argument("--label", default="items")
    fmt(c)

    r = sub.add_parser("rank", help="rank items by relevance to a goal")
    r.add_argument("goal")
    r.add_argument("--in", dest="infile")
    r.add_argument("--top", type=int, default=15)
    r.add_argument("--levels", help="custom rubric: level0|level1|...")
    r.add_argument("--label", default="items")
    fmt(r)

    k = sub.add_parser("pick", help="pick one candidate (e.g. a browser element) for a goal")
    k.add_argument("goal")
    k.add_argument("--snapshot", help="read_page / find / Playwright snapshot file, or -")
    k.add_argument("--in", dest="infile", help="plain candidate list instead of a snapshot")
    k.add_argument("--action", choices=["click", "type", "select"], default="click")
    k.add_argument("--context", help="page url/title or other context")
    fmt(k)

    g = sub.add_parser("guard", help="classify a shell command for auto-approval")
    g.add_argument("command")
    g.add_argument("--project", default=os.getcwd())
    g.add_argument("--task")
    fmt(g)

    t = sub.add_parser("tier", help="classify a prompt's difficulty")
    t.add_argument("prompt", nargs="?")
    fmt(t)

    au = sub.add_parser("auth", help="connect a provider key (run this yourself, in your terminal)")
    au.add_argument("--web", action="store_true", help="paste the key in a local one-shot web page")
    au.add_argument("--no-open", action="store_true")

    sub.add_parser("status")
    d = sub.add_parser("doctor")
    d.add_argument("--offline", action="store_true", help="skip live provider checks")
    sub.add_parser("cost")
    sub.add_parser("savings")

    hk = sub.add_parser("hooks", help="enable/disable the opt-in hooks")
    hk.add_argument("action", choices=["enable", "disable", "status"])
    hk.add_argument("which", nargs="?", choices=["guard", "tier", "all"], default="all")
    hk.add_argument("--harness", help="claude,codex (default: detected)")

    h = sub.add_parser("hook", help=argparse.SUPPRESS)
    h.add_argument("event", choices=["permission-request", "prompt-submit"])

    e = sub.add_parser("eval", help="agreement gates, transcript mining, tuning, end-to-end A/B")
    e.add_argument("action", choices=["gates", "mine", "tune", "ab", "triggers"])
    e.add_argument("--local", action="store_true", help="use transcript-mined data (never leaves this machine)")
    e.add_argument("--types", help="comma list: filter,rank,pick,classify,guard")
    e.add_argument("--harness", default="claude,codex")
    e.add_argument("--runs", type=int, default=3)
    e.add_argument("--budget", type=float, default=50.0)
    e.add_argument("--tasks", help="comma list of task names (A/B)")
    e.add_argument("--limit", type=int, help="max cases per type")
    e.add_argument("--dry-run", action="store_true")
    e.add_argument("--arm", choices=["on", "off"], help="triggers: which arm to run (default on)")

    u = sub.add_parser("uninstall")
    u.add_argument("--remove-keys", action="store_true")
    u.add_argument("--purge", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _dispatch(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        from .providers import NotConfigured, ProviderError
        if isinstance(e, NotConfigured):
            print(NOT_CONFIGURED, file=sys.stderr)
            return 2
        if isinstance(e, ProviderError):
            print(f"jev: provider error: {e}", file=sys.stderr)
            return 1
        if isinstance(e, (ValueError, json.JSONDecodeError, FileNotFoundError)):
            print(f"jev: invalid input: {e}", file=sys.stderr)
            return 3
        raise


def _need_items(items, what="items"):
    if not items:
        raise ValueError(f"no {what}: pipe them on stdin or pass --in FILE")


def _dispatch(a) -> int:
    from . import commands as K
    cfg = C.Config.load()
    cmd = a.cmd

    if cmd == "ask":
        state_txt = read_text_arg(a.state)
        try:
            state = json.loads(state_txt)
        except (json.JSONDecodeError, TypeError):
            state = state_txt
        qs = {}
        if a.questions:
            qs.update(json.load(open(a.questions)))
        for spec in a.q:
            n, q = K.parse_q(spec)
            qs[n] = q
        if not qs:
            raise ValueError("no questions: use --q or --questions")
        emit(K.ask_raw(state, qs, cfg=cfg), a.format)
    elif cmd == "filter":
        items = read_items(a.infile)
        _need_items(items)
        emit(K.filter_items(items, a.question, cfg=cfg, min_p=a.min, keep_all=a.all, context=a.context,
                            label=a.label), a.format, text_filter)
    elif cmd == "classify":
        labels = json.load(open(a.labels)) if os.path.isfile(a.labels) else parse_labels(a.labels)
        if len(labels) < 2:
            raise ValueError("need at least 2 labels")
        items = read_items(a.infile)
        _need_items(items)
        emit(K.classify_items(items, labels, cfg=cfg, label=a.label), a.format, text_classify)
    elif cmd == "rank":
        items = read_items(a.infile)
        _need_items(items)
        levels = a.levels.split("|") if a.levels else None
        emit(K.rank_items(items, a.goal, cfg=cfg, top=a.top, levels=levels, label=a.label), a.format, text_rank)
    elif cmd == "pick":
        if a.snapshot:
            snap = read_text_arg(a.snapshot)
            res = K.pick(a.goal, cfg=cfg, snapshot=snap, action=a.action, context=a.context)
        else:
            items = read_items(a.infile)
            _need_items(items, "candidates")
            res = K.pick(a.goal, cfg=cfg, items=items, action=a.action, context=a.context)
        emit(res, a.format)
    elif cmd == "guard":
        emit(K.guard(a.command, cfg=cfg, project=a.project, task=a.task), a.format)
    elif cmd == "tier":
        prompt = a.prompt if a.prompt is not None else read_text_arg("-")
        if not prompt.strip():
            raise ValueError("no prompt")
        emit(K.tier(prompt, cfg=cfg), a.format)
    elif cmd == "auth":
        from . import auth
        if a.web:
            return auth.web(cfg, open_browser=not a.no_open)
        if not sys.stdin.isatty():
            print("jev auth needs an interactive terminal. Use `jev auth --web`, or run `jev auth` yourself in a "
                  "terminal.", file=sys.stderr)
            return 3
        return auth.terminal(cfg)
    elif cmd == "status":
        from . import admin
        emit(admin.status(), "pretty")
    elif cmd == "doctor":
        from . import admin
        rows, code = admin.doctor(live=not a.offline)
        for mark, name, detail in rows:
            print(f"{mark} {name:18s} {detail}")
        return code
    elif cmd == "cost":
        from . import admin
        emit(admin.cost(), "pretty")
    elif cmd == "savings":
        from . import admin
        emit(admin.savings(), "pretty")
    elif cmd == "hooks":
        from . import hooks as H
        harnesses = a.harness.split(",") if a.harness else H.detect_harnesses()
        if a.action == "status":
            emit({h: H.status(h) for h in harnesses}, "pretty")
            return 0
        which = ["guard", "tier"] if a.which == "all" else [a.which]
        for h in harnesses:
            for w in which:
                print(H.set_hook(h, w, a.action == "enable"))
    elif cmd == "hook":
        from . import hooks as H
        raw = sys.stdin.read()
        out = H.run_permission_request(raw) if a.event == "permission-request" else H.run_prompt_submit(raw)
        if out:
            print(out)
        return 0
    elif cmd == "eval":
        from .evals import runner
        return runner.main(a, cfg)
    elif cmd == "uninstall":
        from . import admin
        for m in admin.uninstall(keep_keys=not a.remove_keys, purge=a.purge):
            print(m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
