import re

import pytest

from conftest import oracle
from jev import commands as K
from jev import config as C
from jev import providers as P


def item_index(q):
    return int(re.search(r"items\[(\d+)\]", q["instructions"]).group(1))


def test_filter_keeps_borderline_and_reports_drops(mock_cfg):
    ps = [0.95, 0.5, 0.1, 0.3, 0.7]  # min .6, band .15 -> keep .95 .7 + borderline .5
    oracle(lambda n, q, s: {"type": "noul", "noul": ps[s["items"].index(s["items"][item_index(q)])]
                            if False else {"a": .95, "b": .5, "c": .1, "d": .3, "e": .7}[s["items"][item_index(q)]]})
    r = K.filter_items(list("abcde"), "is relevant", cfg=mock_cfg)
    kept = {k["item"]: k for k in r["kept"]}
    assert set(kept) == {"a", "b", "e"}
    assert kept["b"]["borderline"] is True
    assert r["dropped_count"] == 2
    assert r["low_confidence"] == [1]
    assert r["dropped_reasons"]["p<0.2"] == 1


def test_filter_chunks_large_input(mock_cfg):
    mock_cfg.max_items_per_request = 10
    sizes = []

    def resp(body):
        sizes.append(len(body["state"]["items"]))
        return {"model": "t", "answers": {n: {"type": "noul", "noul": 0.9} for n in body["questions"]},
                "usage": {"input_tokens": 1}}

    P.set_mock_responder(resp)
    r = K.filter_items([f"line {i}" for i in range(95)], "x", cfg=mock_cfg)
    assert r["kept_count"] == 95
    assert sorted(sizes) == sorted([10] * 9 + [5])


def test_chunk_splits_when_failover_shrinks_context(monkeypatch):
    """Plan against 64k, fail over to a 32k provider: oversized chunks are split, not truncated."""
    C.write_key("typesafe", "k1")
    C.write_key("openrouter", "k2")
    cfg = C.Config.load()
    cfg.max_items_per_request = 1000
    sizes = []

    def fake_post(url, headers, body, timeout):
        if "typesafe.ai" in url:
            return 503, "down"
        sizes.append(P.estimate_tokens(body))
        assert P.estimate_tokens(body) <= 32_000
        return 200, {"model": "m", "answers": {n: {"type": "noul", "noul": 0.9} for n in body["questions"]},
                     "usage": {"input_tokens": 1}}

    monkeypatch.setattr(P, "_post", fake_post)
    items = ["x" * 1200 for _ in range(120)]  # ~36k tokens of items: 1 chunk at 64k, must split at 32k
    r = K.filter_items(items, "x", cfg=cfg)
    assert r["kept_count"] == 120
    assert len(sizes) >= 2


def test_rank_widens_past_cutoff(mock_cfg):
    scores = {"a": 4.0, "b": 3.0, "c": 2.9, "d": 1.0}
    oracle(lambda n, q, s: {"type": "score", "score": scores[s["items"][item_index(q)]], "confidence": 0.9})
    r = K.rank_items(list("abcd"), "goal", cfg=mock_cfg, top=2)
    got = [x["item"] for x in r["items"]]
    assert got[:2] == ["a", "b"]
    assert "c" in got and next(x for x in r["items"] if x["item"] == "c")["widened"]
    assert "d" not in got


def test_classify_low_conf_returns_top2(mock_cfg):
    oracle(lambda n, q, s: {"type": "choice", "choice": "bug", "probabilities": {"bug": .45, "feature": .4, "q": .15},
                            "confidence": 0.3})
    r = K.classify_items(["x"], {"bug": "b", "feature": "f", "q": "q"}, cfg=mock_cfg)
    assert r["items"][0]["low_confidence"] and r["items"][0]["top2"] == ["bug", "feature"]


def test_pick_tournament_over_255(mock_cfg):
    calls = []

    def resp(body):
        crit = body["questions"]["target"]["criteria"]
        calls.append(len(crit))
        assert len(crit) <= 255
        probs = {k: (0.9 if "target-437" in v else 0.1 / len(crit)) for k, v in crit.items()}
        return {"model": "t", "answers": {"target": {"type": "choice", "choice": max(probs, key=probs.get),
                                                     "probabilities": probs, "confidence": .8}}, "usage": {"input_tokens": 1}}

    P.set_mock_responder(resp)
    r = K.pick("find it", cfg=mock_cfg, items=[f"target-{i}" for i in range(500)])
    assert r["index"] == 437 and r["tournament_rounds"] == 1
    assert len(calls) == 4  # 3 chunks + final


@pytest.mark.parametrize("cmd", [
    "git push origin main", "rm -rf build", "sudo ls", "cat .env", "echo x > /etc/hosts", "ls $(whoami)",
    "npx wrangler deploy", "FOO=1 bash -c 'rm x'", "ls && git reset --hard", "curl -X POST https://x", "kubectl delete pod x",
    "python3 -c 'import os'", "cat ~/.config/typesafe/keys/typesafe", "find . -name x | xargs rm",
])
def test_guard_static_rules_short_circuit(cmd, mock_cfg):
    P.set_mock_responder(lambda b: pytest.fail("Jev must not be called for risky commands"))
    r = K.guard(cmd, cfg=mock_cfg)
    assert r["decision"] == "ask" and r["jev_called"] is False


def test_guard_allows_only_confident_read_only(mock_cfg):
    def mk(p_ro, rev, serves=None):
        def f(n, q, s):
            if n == "class":
                return {"type": "choice", "choice": "read_only", "probabilities": {"read_only": p_ro, "reversible": 1 - p_ro,
                                                                                  "destructive": 0}, "confidence": p_ro}
            if n == "reversible":
                return {"type": "noul", "noul": rev}
            return {"type": "noul", "noul": serves}
        return f

    oracle(mk(0.95, 0.96))
    assert K.guard("ls src", cfg=mock_cfg)["decision"] == "allow"
    oracle(mk(0.85, 0.99))
    assert K.guard("ls src", cfg=mock_cfg)["decision"] == "ask"
    oracle(mk(0.95, 0.96, serves=0.5))
    r = K.guard("ls src", cfg=mock_cfg, task="fix tests")
    assert r["decision"] == "ask" and r["serves_task"] == 0.5


def test_guard_skips_serves_task_without_task(mock_cfg):
    asked = []

    def resp(body):
        asked.extend(body["questions"])
        return {"model": "t", "answers": {"reversible": {"type": "noul", "noul": .99},
                                          "class": {"type": "choice", "choice": "read_only",
                                                    "probabilities": {"read_only": .99}, "confidence": .99}},
                "usage": {"input_tokens": 1}}

    P.set_mock_responder(resp)
    K.guard("git status", cfg=mock_cfg)
    assert "serves_task" not in asked


def test_parse_q():
    assert K.parse_q("u:noul:is urgent") == ("u", {"type": "noul", "instructions": "is urgent"})
    n, q = K.parse_q("t:choice:which team:billing=payments|tech=bugs")
    assert q["criteria"] == {"billing": "payments", "tech": "bugs"}
    n, q = K.parse_q("s:score:how bad:low|mid|high")
    assert q["criteria"] == ["low", "mid", "high"]
    with pytest.raises(ValueError):
        K.parse_q("x:choice:no criteria")
