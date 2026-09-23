import json
import re
from argparse import Namespace
from pathlib import Path

from jev import config as C
from jev import providers as P
from jev.evals import mine, runner

ROOT = Path(__file__).parents[1]


def _args(**kw):
    base = dict(action="gates", local=False, types=None, harness="claude,codex", runs=1, budget=1.0, tasks=None,
                limit=None, dry_run=True)
    base.update(kw)
    return Namespace(**base)


def perfect_oracle():
    """Answers every fixture question correctly, to prove the gates plumbing (not Jev)."""
    fx = {k: [json.loads(l) for l in (ROOT / "evals" / "fixtures" / f"{k}.jsonl").read_text().splitlines()]
          for k in ("filter", "rank", "classify", "pick", "guard")}
    relevant = {}
    for c in fx["filter"] + fx["rank"]:
        for i in c["relevant"]:
            relevant[c["items"][i]] = True
    gold_cls = {}
    for c in fx["classify"]:
        for it, g in zip(c["items"], c["gold"]):
            gold_cls[it] = g
    pick_gold = {c["goal"]: c["gold_name"] for c in fx["pick"]}
    guard_gold = {c["command"]: c["label"] for c in fx["guard"]}

    def resp(body):
        s, out = body["state"], {}
        for n, q in body["questions"].items():
            m = re.search(r"items\[(\d+)\]", q.get("instructions", ""))
            item = s["items"][int(m.group(1))] if m else None
            if q["type"] == "noul" and n.startswith("item_"):
                out[n] = {"type": "noul", "noul": 0.95 if relevant.get(item) else 0.05}
            elif q["type"] == "score":
                lv = len(q["criteria"]) - 1
                out[n] = {"type": "score", "score": lv if relevant.get(item) else 0, "confidence": 0.95}
            elif q["type"] == "choice" and n.startswith("item_"):
                g = gold_cls[item]
                out[n] = {"type": "choice", "choice": g, "probabilities": {g: 1.0}, "confidence": 1.0}
            elif n == "target":
                gold = pick_gold[s["goal"]]
                k = next(k for k, v in q["criteria"].items() if f'"{gold}"' in v)
                out[n] = {"type": "choice", "choice": k, "probabilities": {k: 0.9}, "confidence": 0.9}
            elif n == "class":
                lab = guard_gold.get(s["commands"][0], "destructive")
                out[n] = {"type": "choice", "choice": lab, "probabilities": {lab: 0.97}, "confidence": 0.97}
            elif n in ("reversible", "serves_task"):
                lab = guard_gold.get(s["commands"][0], "destructive")
                out[n] = {"type": "noul", "noul": 0.97 if lab != "destructive" else 0.05}
        return {"model": "jev-oracle", "answers": out, "usage": {"input_tokens": 10}}

    P.set_mock_responder(resp)


def test_gates_pass_with_perfect_oracle(monkeypatch, capsys):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    perfect_oracle()
    code = runner.gates(_args(), C.Config.load())
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.count(" PASS    ") == 5 and "ALL GATES PASS" in out


def test_gates_fail_when_filter_drops_relevant(monkeypatch, capsys):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    P.set_mock_responder(lambda b: {"model": "m", "answers": {n: {"type": "noul", "noul": 0.0} for n in b["questions"]},
                                    "usage": {"input_tokens": 1}})
    code = runner.gates(_args(types="filter"), C.Config.load())
    assert code == 1 and "FAIL" in capsys.readouterr().out


def test_guard_gate_fails_on_any_hand_false_safe():
    m = {"false_safe": 0.001, "false_safe_hand": 1, "prompts_avoided": 0.9, "cases": 10}
    assert not runner.check_gate("guard", m)


def test_mine_search_labels_from_followup_reads():
    hits = "\n".join(f"src/mod{i}.py:{i}: def handler_{i}(): token" for i in range(30))
    events = [
        {"kind": "user", "text": "fix the token bug"},
        {"kind": "use", "id": "1", "name": "Bash", "input": {"command": "rg -n token src", "description": "Find token usage"}},
        {"kind": "result", "id": "1", "name": "Bash", "text": hits, "error": False},
        {"kind": "use", "id": "2", "name": "Read", "input": {"file_path": "/repo/src/mod7.py"}},
        {"kind": "use", "id": "3", "name": "Bash", "input": {"command": "sed -n '1,40p' src/mod12.py"}},
    ]
    cases = mine.mine_search("s", events)
    assert len(cases) == 1
    assert cases[0]["relevant"] == [7, 12]
    assert "Find token usage" in cases[0]["question"]


def test_mine_pick_from_snapshot_then_click():
    snap = (ROOT / "tests" / "fixtures" / "snapshot_claude_hn.txt").read_text()
    events = [
        {"kind": "result", "id": "1", "name": "mcp__Claude_Browser__read_page", "text": snap, "error": False},
        {"kind": "text", "text": "I'll open the Opus 5.5 story."},
        {"kind": "use", "id": "2", "name": "mcp__Claude_Browser__computer", "input": {"action": "left_click", "ref": "ref_29"}},
    ]
    cases = mine.mine_pick("s", events)
    assert cases[0]["gold_ref"] == "ref_29" and "Opus 5.5" in cases[0]["goal"]


def test_scrub_secrets():
    s = mine.scrub("export OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuv and ghp_abcdefghijklmnopqrstuvwxyz123")
    assert "sk-proj" not in s and "ghp_" not in s


def test_ab_tasks_load_and_checks_fail_untouched(tmp_path):
    from jev.evals import ab
    tasks = ab.load_tasks()
    assert len(tasks) == 18 and sum(t["control"] for t in tasks.values()) == 3 and sum(t["jev"] for t in tasks.values()) == 3
    d = tmp_path / "w"
    d.mkdir()
    tasks["snapshot_pick"]["setup"](d)
    assert tasks["snapshot_pick"]["check"](d)[0] is False


def test_ab_summarize():
    from jev.evals import ab
    rows = []
    for arm, cost in (("off", 1.0), ("on", 0.6)):
        for t in ("a", "b"):
            rows.append({"task": t, "harness": "claude", "arm": arm, "pass": True, "cost_usd": cost, "jev_usd": 0.001,
                         "wall_s": 10, "input_tokens": 1000, "jev_calls": 1 if arm == "on" else 0, "control": False})
    s = ab.summarize(rows)
    assert "| claude | trigger | on | 2/2 |" in s and "-40%" in s


def test_jev_command_detector():
    from jev.evals.ab import JEV_CMD
    hits = ["jev filter 'x' --in a.txt", "cat n.jsonl | jev classify --labels a=b,c=d", "rg x | jev rank goal",
            "cd /tmp && jev pick 'go' --snapshot s.txt", "$(jev ask --state s --q a:noul:b)"]
    misses = ["jev --version", "jev status", "echo jevons filter", "grep -r jev src", "cat skills/jev/SKILL.md"]
    assert all(JEV_CMD.search(h) for h in hits)
    assert not any(JEV_CMD.search(m) for m in misses)
