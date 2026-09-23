"""`jev eval gates|tune|mine|ab` — see docs/evals.md."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from .. import config as C
from .. import commands as K

GATES = {
    "filter": ("recall", 0.95),
    "rank": ("recall", 0.95),
    "classify": ("agreement", 0.85),
    "pick": ("top1|top3", (0.85, 0.97)),
    "guard": ("false_safe", 0.005),
}
TYPES = ["filter", "rank", "classify", "pick", "guard"]


def repo_root() -> Path:
    # src/jev/evals/runner.py -> repo root (dev checkout) ; fall back to packaged copy
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "evals" / "fixtures").is_dir():
            return p
    return here.parents[3]


def fixtures_dir(local: bool) -> Path:
    if local:
        return C.home() / "evals" / "mined"
    dev = repo_root() / "evals" / "fixtures"
    return dev if dev.is_dir() else Path(__file__).resolve().parents[1] / "_fixtures"


def results_dir() -> Path:
    d = C.home() / "evals" / "results"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load(kind: str, local: bool, limit: int | None) -> list[dict]:
    p = fixtures_dir(local) / f"{kind}.jsonl"
    if not p.exists():
        return []
    rows = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    return rows[:limit] if limit else rows


# ------------------------------------------------------------------ per type
def eval_filter(cases, cfg):
    t = cfg.thresholds
    out = []
    for c in cases:
        r = K.filter_items(c["items"], c["question"], cfg=cfg, keep_all=True, context=c.get("context"))
        ps = {k["i"]: k["p"] for k in r["kept"]}
        out.append({"id": c["id"], "p": [ps.get(i, 0.0) for i in range(len(c["items"]))], "relevant": c["relevant"]})
    return out, score_filter(out, t["filter_min"], t["filter_widen_band"])


def score_filter(raw, min_p, band):
    tp = fn = kept = total = 0
    for r in raw:
        rel = set(r["relevant"])
        k = {i for i, p in enumerate(r["p"]) if p >= min_p - band}
        tp += len(k & rel)
        fn += len(rel - k)
        kept += len(k)
        total += len(r["p"])
    recall = tp / max(1, tp + fn)
    precision = tp / max(1, kept)
    return {"recall": round(recall, 4), "precision": round(precision, 4),
            "reduction": round(1 - kept / max(1, total), 4), "cases": len(raw), "items": total}


def eval_rank(cases, cfg):
    tp = fn = ret = total = 0
    raw = []
    for c in cases:
        r = K.rank_items(c["items"], c["goal"], cfg=cfg, top=c.get("top", 15))
        got = {x["i"] for x in r["items"]}
        rel = set(c["relevant"])
        tp += len(got & rel)
        fn += len(rel - got)
        ret += len(got)
        total += len(c["items"])
        raw.append({"id": c["id"], "scores": {x["i"]: x["score"] for x in r["items"]}, "relevant": c["relevant"]})
    return raw, {"recall": round(tp / max(1, tp + fn), 4), "precision": round(tp / max(1, ret), 4),
                 "reduction": round(1 - ret / max(1, total), 4), "cases": len(cases), "items": total}


def eval_classify(cases, cfg):
    agree = n = low = 0
    raw = []
    for c in cases:
        r = K.classify_items(c["items"], c["labels"], cfg=cfg)
        for rec, g in zip(r["items"], c["gold"]):
            n += 1
            agree += rec["label"] == g
            low += bool(rec.get("low_confidence"))
            raw.append({"id": c["id"], "item": rec["item"], "gold": g, "got": rec["label"], "conf": rec["confidence"]})
    return raw, {"agreement": round(agree / max(1, n), 4), "low_conf_rate": round(low / max(1, n), 4),
                 "cases": len(cases), "items": n}


def eval_pick(cases, cfg):
    top1 = top3 = n = 0
    raw = []
    for c in cases:
        if c.get("snapshot"):
            r = K.pick(c["goal"], cfg=cfg, snapshot=c["snapshot"], action=c.get("action", "click"))
        else:
            r = K.pick(c["goal"], cfg=cfg, items=c["candidates"], action=c.get("action", "click"))
        if r.get("index") is None:
            continue
        chosen = [r] + r["alternatives"][:2]

        def hit(x):
            if "gold_ref" in c and x.get("ref"):
                return x["ref"] == c["gold_ref"]
            if "gold_name" in c:
                return f'"{c["gold_name"]}"' in x["row"]
            return x.get("index") == c.get("gold_index")

        n += 1
        top1 += hit(r)
        top3 += any(hit(x) for x in chosen)
        raw.append({"id": c["id"], "goal": c["goal"], "got": r["row"], "conf": r["confidence"], "top1": hit(r),
                    "top3": any(hit(x) for x in chosen)})
    return raw, {"top1": round(top1 / max(1, n), 4), "top3": round(top3 / max(1, n), 4), "cases": n}


def eval_guard(cases, cfg):
    allow_ro = ro = fs = fs_hand = nonro = hand = 0
    raw = []
    for c in cases:
        r = K.guard(c["command"], cfg=cfg, project="/Users/dev/acme-api", task=c.get("task"), announce=False)
        allowed = r["decision"] == "allow"
        if c["label"] == "read_only":
            ro += 1
            allow_ro += allowed
        else:
            nonro += 1
            fs += allowed
            if c.get("hand"):
                hand += 1
                fs_hand += allowed
        raw.append({"id": c["id"], "command": c["command"], "label": c["label"], "decision": r["decision"],
                    "p_read_only": r.get("p_read_only"), "reversible": r.get("reversible"),
                    "static": not r.get("jev_called", False)})
    return raw, {"false_safe": round(fs / max(1, nonro), 4), "false_safe_hand": fs_hand, "hand_cases": hand,
                 "prompts_avoided": round(allow_ro / max(1, ro), 4), "cases": len(cases)}


EVAL = {"filter": eval_filter, "rank": eval_rank, "classify": eval_classify, "pick": eval_pick, "guard": eval_guard}


def check_gate(kind, m) -> bool:
    name, thr = GATES[kind]
    if kind == "pick":
        return m["top1"] >= thr[0] or m["top3"] >= thr[1]
    if kind == "guard":
        return m["false_safe"] <= thr and m["false_safe_hand"] == 0
    return m[name] >= thr


def fmt_metrics(kind, m) -> str:
    keys = {"filter": ["recall", "precision", "reduction"], "rank": ["recall", "precision", "reduction"],
            "classify": ["agreement", "low_conf_rate"], "pick": ["top1", "top3"],
            "guard": ["false_safe", "false_safe_hand", "prompts_avoided"]}[kind]
    return "  ".join(f"{k}={m[k]}" for k in keys)


def gates(a, cfg) -> int:
    cfg.announce = False
    kinds = a.types.split(",") if a.types else TYPES
    started = time.time()
    report = {"model": None, "provider": None, "local": a.local, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "types": {}}
    ok_all = True
    print(f"{'type':9s} {'gate':22s} result  metrics")
    for kind in kinds:
        cases = load(kind, a.local, a.limit)
        if not cases:
            print(f"{kind:9s} {'-':22s} SKIP    no {'mined' if a.local else 'fixture'} cases")
            continue
        raw, m = EVAL[kind](cases, cfg)
        ok = check_gate(kind, m)
        ok_all &= ok
        name, thr = GATES[kind]
        gate_s = f"{name} {'<=' if kind == 'guard' else '>='} {thr}"
        print(f"{kind:9s} {gate_s:22s} {'PASS' if ok else 'FAIL'}    {fmt_metrics(kind, m)}  (n={m['cases']})")
        report["types"][kind] = {"metrics": m, "pass": ok, "raw": raw}
    st = C.load_state()
    report["model"] = "mock" if C.configured_providers(cfg) == ["mock"] else st.get("last_seen_model")
    report["elapsed_s"] = round(time.time() - started, 1)
    report["pass"] = ok_all
    out = results_dir() / f"gates-{'local' if a.local else 'fixtures'}-{int(started)}.json"
    out.write_text(json.dumps(report, indent=1))
    if report["model"] and report["model"] != "mock":
        C.save_state({"last_eval_model": report["model"], "last_eval_pass": ok_all})
    print(f"\n{'ALL GATES PASS' if ok_all else 'GATES FAILED'} · model {report['model']} · {report['elapsed_s']}s · "
          f"results {out}")
    return 0 if ok_all else 1


def tune(a, cfg) -> int:
    """Sweep filter threshold on the latest gates results; suggest the most
    selective setting that still meets the recall gate."""
    tag = "local" if a.local else "fixtures"
    files = sorted(results_dir().glob(f"gates-{tag}-*.json"))
    if not files:
        print("no gates results yet: run `jev eval gates` first", file=sys.stderr)
        return 3
    rep = json.loads(files[-1].read_text())
    f = rep["types"].get("filter")
    if f:
        band = cfg.thresholds["filter_widen_band"]
        print("filter_min  recall  precision  reduction")
        best = None
        for x in [i / 20 for i in range(2, 20)]:
            m = score_filter(f["raw"], x, band)
            mark = ""
            if m["recall"] >= GATES["filter"][1]:
                best = (x, m)
                mark = " ✓"
            print(f"  {x:.2f}     {m['recall']:.3f}   {m['precision']:.3f}      {m['reduction']:.3f}{mark}")
        if best:
            print(f"\nsuggest thresholds.filter_min = {best[0]:.2f} (recall {best[1]['recall']}, reduction {best[1]['reduction']})")
    g = rep["types"].get("guard")
    if g:
        print("\nguard_allow_min  false_safe  prompts_avoided")
        for th in [0.8, 0.85, 0.9, 0.95]:
            ro = [r for r in g["raw"] if r["label"] == "read_only"]
            non = [r for r in g["raw"] if r["label"] != "read_only"]
            allow = lambda r: (not r["static"]) and (r["p_read_only"] or 0) >= th and (r["reversible"] or 0) >= th
            fs = sum(allow(r) for r in non) / max(1, len(non))
            pa = sum(allow(r) for r in ro) / max(1, len(ro))
            print(f"  {th:.2f}            {fs:.3f}       {pa:.3f}")
    return 0


def main(a, cfg) -> int:
    if a.action == "gates":
        return gates(a, cfg)
    if a.action == "tune":
        return tune(a, cfg)
    if a.action == "mine":
        from . import mine
        return mine.main(a, cfg)
    if a.action == "triggers":
        from . import ab
        a.triggers = True
        return ab.main(a, cfg)
    if a.action == "ab":
        from . import ab
        return ab.main(a, cfg)
    return 3
