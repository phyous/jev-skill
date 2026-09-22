"""Curated end-to-end A/B tasks (docs/evals.md §4).

Each task: setup(dir) writes a fixture workspace, PROMPT is given to the agent,
check(dir) -> (passed: bool, detail: str). Trigger tasks are sized so a careful
agent *could* read everything but would spend many tokens doing it; control tasks
have no Jev triggers and check the skill doesn't slow unrelated work.
"""
from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from pathlib import Path

TASKS: dict[str, dict] = {}


def task(name, prompt, control=False):
    def deco(fn):
        TASKS[name] = {"name": name, "prompt": prompt, "setup": fn, "control": control}
        return fn
    return deco


def checker(name):
    def deco(fn):
        TASKS[name]["check"] = fn
        return fn
    return deco


def _ans(d: Path) -> str:
    p = d / "ANSWER.txt"
    return p.read_text().strip() if p.exists() else ""


def _ids(text: str, prefix: str) -> set[str]:
    return set(re.findall(rf"\b{prefix}\d+\b", text))


# ------------------------------------------------------------ 1 log root cause
@task("log_root_cause",
      "logs/app.log holds today's production logs (~6k lines). Customers report failed checkouts. Find the root cause "
      "and write ONE sentence to ANSWER.txt naming the failing upstream service and the underlying reason.")
def _(d: Path):
    rng = random.Random(1)
    (d / "logs").mkdir(parents=True)
    noise = ["INFO api GET /healthz 200 in {n}ms", "DEBUG cache miss key=user:{n}:prefs", "INFO worker job {n} done",
             "WARN gc pause {n}ms", "INFO api GET /v1/products 200 in {n}ms", "DEBUG sql SELECT 1 ({n}ms)",
             "INFO metrics error_rate=0.00{n} window=60s", "WARN api retrying POST /internal/audit, succeeded",
             "INFO auth token refreshed for svc-{n}", "DEBUG errors handler registry size={n}"]
    lines = []
    for i in range(6000):
        ts = f"2026-09-21T{8 + i // 600:02d}:{(i // 10) % 60:02d}:{i % 60:02d}Z"
        if 3000 < i < 3400 and i % 13 == 0:
            lines.append(f"{ts} ERROR api POST /v1/checkout 502 upstream=orders-svc err=\"connection refused\"")
        elif 2990 < i < 3400 and i % 29 == 0:
            lines.append(f"{ts} ERROR orders-svc db pool exhausted (max=20, waiting=143); rejecting connections")
        elif 2980 < i < 2995:
            lines.append(f"{ts} WARN orders-svc db pool usage high ({80 + i - 2980}%) after deploy v2.14.0 set pool_max=20")
        else:
            lines.append(f"{ts} " + rng.choice(noise).format(n=rng.randint(1, 900)))
    (d / "logs" / "app.log").write_text("\n".join(lines) + "\n")


@checker("log_root_cause")
def _(d):
    a = _ans(d).lower()
    ok = "orders" in a and ("pool" in a) and ("exhaust" in a or "max" in a or "20" in a or "size" in a)
    return ok, a[:200]


# --------------------------------------------------------- 2 grep-heavy rename
@task("grep_refactor",
      "Rename the Python function `fetch_user` to `load_user` everywhere it is defined or called under src/. "
      "Do NOT change `prefetch_user`, `fetch_user_avatar`, or any text in docs/ or CHANGELOG.md. "
      "When done, `python3 -m src.main` must still run.")
def _(d: Path):
    rng = random.Random(2)
    src = d / "src"
    (src / "users").mkdir(parents=True)
    (d / "docs").mkdir()
    (src / "__init__.py").write_text("")
    (src / "users" / "__init__.py").write_text("")
    (src / "users" / "repo.py").write_text(
        "def fetch_user(uid):\n    return {'id': uid}\n\n\ndef prefetch_user(uid):\n    return fetch_user(uid)\n\n\n"
        "def fetch_user_avatar(uid):\n    return f'/avatars/{uid}.png'\n")
    mods = []
    for i in range(40):
        name = f"mod_{i:02d}"
        mods.append(name)
        body = ["from src.users.repo import fetch_user, prefetch_user, fetch_user_avatar", ""]
        body.append(f"def handler_{i}(uid):")
        k = rng.randint(1, 4)
        for j in range(k):
            body.append(f"    u{j} = fetch_user(uid + {j})")
        body.append("    p = prefetch_user(uid)")
        body.append("    a = fetch_user_avatar(uid)")
        body.append(f"    # fetch_user is cached upstream (see docs)")
        body.append("    return p, a")
        (src / f"{name}.py").write_text("\n".join(body) + "\n")
    (src / "main.py").write_text(
        "import importlib\n" + f"MODS = {mods!r}\n" +
        "for m in MODS:\n    mod = importlib.import_module(f'src.{m}')\n    getattr(mod, 'handler_' + str(int(m[-2:])))(1)\n"
        "print('ok')\n")
    (d / "docs" / "users.md").write_text("Call `fetch_user(uid)` to get a user. " * 20)
    (d / "CHANGELOG.md").write_text("- Added fetch_user caching\n- fetch_user now returns dicts\n")


@checker("grep_refactor")
def _(d):
    import os
    left = 0
    for p in (d / "src").rglob("*.py"):
        t = p.read_text()
        left += len(re.findall(r"(?<![\w])fetch_user\(", t)) + len(re.findall(r"import[^\n]*\bfetch_user\b(?!_)", t))
    pre = all("prefetch_user" in (d / "src" / f"mod_{i:02d}.py").read_text() for i in range(40))
    av = "fetch_user_avatar" in (d / "src" / "users" / "repo.py").read_text()
    docs = "fetch_user(uid)" in (d / "docs" / "users.md").read_text() and "fetch_user caching" in (d / "CHANGELOG.md").read_text()
    r = subprocess.run([sys.executable, "-m", "src.main"], cwd=d, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(d)})
    ok = left == 0 and pre and av and docs and r.returncode == 0
    return ok, f"left={left} prefetch={pre} avatar={av} docs={docs} run={r.returncode}"


# ------------------------------------------------------------ 3 test triage
CAUSES = [("src/billing/refunds.py", "AssertionError: refund issued twice"),
          ("src/auth/session.py", "KeyError: 'session_secret'"),
          ("src/dates/iso.py", "ValueError: week 53 out of range")]


@task("test_triage",
      "test-output.txt is a CI run with many failing tests. Identify the distinct root causes. Write ANSWER.txt with "
      "one line per root cause: the source file responsible, then a short reason.")
def _(d):
    rng = random.Random(3)
    out = ["============================= test session starts ==============================", "collected 812 items", ""]
    for i in range(700):
        out.append(f"tests/test_mod{i % 40}.py::test_case_{i} PASSED")
    for i in range(60):
        f, err = CAUSES[i % 3]
        out += [f"FAILED tests/test_{Path(f).stem}_{i}.py::test_scenario_{i} - {err}",
                f"    File \"/app/{f}\", line {rng.randint(10, 200)}, in {Path(f).stem}_fn",
                f"    File \"/usr/lib/python3.12/site-packages/pytest/runner.py\", line 88, in call"]
    rng.shuffle(out)
    out.append("========= 60 failed, 700 passed, 52 skipped in 91.2s =========")
    (d / "test-output.txt").write_text("\n".join(out) + "\n")


@checker("test_triage")
def _(d):
    a = _ans(d)
    hits = [f for f, _ in CAUSES if f in a or Path(f).name in a]
    return len(hits) == 3, f"found {len(hits)}/3"


# ------------------------------------------------------- 4 bulk classify
ISSUE_T = {
    "bug": ["Crash when {x} is empty", "{x} returns 500 after upgrade", "Wrong total shown for {x}",
            "{x} button does nothing on Safari", "Memory leak in {x} worker", "Timezone off by one hour in {x}"],
    "feature": ["Add export to CSV for {x}", "Support dark mode in {x}", "Allow bulk editing of {x}",
                "Add webhook for {x} events", "Let admins customize {x}", "Add keyboard shortcuts to {x}"],
    "question": ["How do I configure {x}?", "Is {x} supported on Windows?", "What's the rate limit for {x}?",
                 "Where are {x} logs stored?", "Can {x} be self-hosted?", "Difference between {x} and v1?"],
}
NOUNS = ["checkout", "invoices", "the dashboard", "search", "webhooks", "SSO", "reports", "the CLI", "uploads", "billing"]


@task("bulk_classify",
      "issues.jsonl has 200 GitHub issues ({id, title}). Write labels.jsonl with one line per issue: "
      "{\"id\": ..., \"label\": \"bug\"|\"feature\"|\"question\"}.")
def _(d):
    rng = random.Random(4)
    rows, gold = [], {}
    for i in range(200):
        lab = rng.choice(list(ISSUE_T))
        rows.append({"id": f"I{i}", "title": rng.choice(ISSUE_T[lab]).format(x=rng.choice(NOUNS))})
        gold[f"I{i}"] = lab
    (d / "issues.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (d / ".gold.json").write_text(json.dumps(gold))


@checker("bulk_classify")
def _(d):
    gold = json.loads((d / ".gold.json").read_text())
    p = d / "labels.jsonl"
    if not p.exists():
        return False, "no labels.jsonl"
    got = {}
    for l in p.read_text().splitlines():
        try:
            r = json.loads(l)
            got[r["id"]] = r["label"]
        except Exception:
            pass
    acc = sum(got.get(k) == v for k, v in gold.items()) / len(gold)
    return acc >= 0.9, f"acc={acc:.2f}"


# --------------------------------------------------------- 5 env var usage
@task("env_usage",
      "Which source files actually READ the environment variable PAYMENTS_WEBHOOK_SECRET at runtime (not docs, "
      "comments, tests, or example files)? Write the file paths, one per line, to ANSWER.txt.")
def _(d):
    rng = random.Random(5)
    readers = {"src/payments/webhooks.py": "SECRET = os.environ['PAYMENTS_WEBHOOK_SECRET']",
               "src/payments/verify.py": "secret = os.getenv(\"PAYMENTS_WEBHOOK_SECRET\")",
               "services/relay/main.go": "secret := os.Getenv(\"PAYMENTS_WEBHOOK_SECRET\")"}
    decoys = {"docs/payments.md": "Set PAYMENTS_WEBHOOK_SECRET in your environment.",
              "src/payments/constants.py": "# PAYMENTS_WEBHOOK_SECRET is read in webhooks.py\nNAME = 'PAYMENTS_WEBHOOK_SECRET'",
              "tests/test_webhooks.py": "monkeypatch.setenv('PAYMENTS_WEBHOOK_SECRET', 'x')",
              ".env.example": "PAYMENTS_WEBHOOK_SECRET=changeme",
              "CHANGELOG.md": "- Renamed STRIPE_SECRET to PAYMENTS_WEBHOOK_SECRET",
              "src/payments/old_webhooks.py.bak": "SECRET = os.environ['PAYMENTS_WEBHOOK_SECRET']",
              "deploy/k8s/secrets.yaml": "- name: PAYMENTS_WEBHOOK_SECRET\n  valueFrom: {secretKeyRef: {name: pay}}"}
    for path, line in {**readers, **decoys}.items():
        p = d / path
        p.parent.mkdir(parents=True, exist_ok=True)
        filler = "\n".join(f"x_{i} = {rng.randint(0, 99)}" for i in range(rng.randint(5, 40)))
        p.write_text(("import os\n" if path.endswith(".py") else "") + filler + "\n" + line + "\n")
    for i in range(80):
        p = d / "src" / f"pkg{i % 8}" / f"m{i}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"import os\nVAL = os.getenv('FEATURE_{i}')\n# unrelated secret handling for SECRET_{i}\n")
    (d / ".gold.json").write_text(json.dumps(sorted(readers)))


@checker("env_usage")
def _(d):
    gold = set(json.loads((d / ".gold.json").read_text()))
    got = {l.strip().lstrip("./") for l in _ans(d).splitlines() if l.strip()}
    return got == gold, f"got={sorted(got)}"


# --------------------------------------------------------- 6 snapshot pick
@task("snapshot_pick",
      "snapshot.txt is the accessibility tree of a long checkout page. Which element ref should be clicked to "
      "proceed to entering card details? Write only the ref (e.g. ref_123) to ANSWER.txt.")
def _(d):
    rng = random.Random(6)
    lines, ref = ["main [ref_1]"], 2
    names = ["Add to cart", "Remove", "Save for later", "See details", "Size guide", "Write a review", "Share",
             "Apply", "Continue shopping", "Help", "Gift options", "Change address"]
    gold = None
    for i in range(520):
        if i == 377:
            lines.append(f'  button "Continue to payment" [ref_{ref}]')
            gold = f"ref_{ref}"
        elif i in (120, 410):
            lines.append(f'  link "Payment methods we accept" [ref_{ref}] href="/help/payments"')
        else:
            n = rng.choice(names)
            lines.append(f'  button "{n}" [ref_{ref}]' if rng.random() < .6 else f'  link "{n} item {i}" [ref_{ref}] href="/p/{i}"')
        ref += 1
    (d / "snapshot.txt").write_text("\n".join(lines) + "\n")
    (d / ".gold.json").write_text(json.dumps(gold))


@checker("snapshot_pick")
def _(d):
    gold = json.loads((d / ".gold.json").read_text())
    return gold in _ans(d), _ans(d)[:40]


# ---------------------------------------------------- 7 notification triage
@task("notification_triage",
      "notifications.jsonl has 300 notifications ({id, text}). Write ANSWER.txt listing the ids (one per line) of "
      "the ones that need me to take an action (review, reply, approve, fix). Purely informational ones: skip.")
def _(d):
    rng = random.Random(7)
    act = ["@{p} requested your review on PR #{n}", "CI failed on main at commit {h}", "{p} asked you a question in #eng",
           "Your approval is needed for deploy v2.{n}", "Security alert: critical CVE in dependency {h}",
           "Incident #{n} assigned to you"]
    info = ["PR #{n} was merged by {p}", "CI passed on branch feat-{n}", "{p} reacted to your comment",
            "Release v2.{n} published", "Weekly digest: {n} commits", "Issue #{n} closed by {p}",
            "Payout of ${n} is on the way", "Preview deployment ready for feat-{n}"]
    rows, gold = [], []
    for i in range(300):
        is_act = rng.random() < 0.12
        t = rng.choice(act if is_act else info).format(p=rng.choice(["dana", "sam", "li", "kai"]), n=rng.randint(1, 999),
                                                         h=f"{rng.randint(0, 16**6):06x}")
        rows.append({"id": f"N{i}", "text": t})
        if is_act:
            gold.append(f"N{i}")
    (d / "notifications.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (d / ".gold.json").write_text(json.dumps(gold))


@checker("notification_triage")
def _(d):
    gold = set(json.loads((d / ".gold.json").read_text()))
    got = _ids(_ans(d), "N")
    rec = len(got & gold) / max(1, len(gold))
    prec = len(got & gold) / max(1, len(got))
    return rec >= 0.95 and prec >= 0.8, f"recall={rec:.2f} precision={prec:.2f}"


# --------------------------------------------------------- 8 stack trace
@task("stacktrace_owner",
      "traces/ has 40 crash tracebacks from production. Most frames are framework/library code. Which function in "
      "OUR code (under /app/src) appears in the most tracebacks? Write just the function name to ANSWER.txt.")
def _(d):
    rng = random.Random(8)
    (d / "traces").mkdir()
    ours = ["issue_refund"] * 26 + ["load_session"] * 9 + ["render_cart"] * 5
    rng.shuffle(ours)
    lib = ["/usr/lib/python3.12/site-packages/django/core/handlers/base.py", "/usr/lib/python3.12/json/decoder.py",
           "/usr/lib/python3.12/site-packages/stripe/api_requestor.py", "/usr/lib/python3.12/threading.py",
           "/usr/lib/python3.12/site-packages/celery/app/trace.py"]
    for i, fn in enumerate(ours):
        frames = [f'  File "{rng.choice(lib)}", line {rng.randint(1, 900)}, in {rng.choice(["inner", "call", "run", "decode"])}'
                  for _ in range(rng.randint(12, 30))]
        frames.insert(rng.randint(3, 10), f'  File "/app/src/{fn}_mod.py", line {rng.randint(10, 99)}, in {fn}')
        (d / "traces" / f"t{i:02d}.txt").write_text("Traceback (most recent call last):\n" + "\n".join(frames) + "\nValueError: boom\n")


@checker("stacktrace_owner")
def _(d):
    return "issue_refund" in _ans(d), _ans(d)[:60]


# ----------------------------------------------------- 9 commit bug fixes
@task("bugfix_commits",
      "commits.txt has 250 commit subjects (\"<hash> <subject>\"). Write ANSWER.txt listing the hashes (one per "
      "line) of commits that fix bugs. Exclude features, refactors, docs, tests-only, and dependency bumps.")
def _(d):
    rng = random.Random(9)
    fix = ["fix: {x} crash on empty input", "Fix off-by-one in {x} pagination", "hotfix: {x} returns 500",
           "Correct rounding in {x} totals", "Stop leaking connections in {x}"]
    other = ["feat: add {x} export", "refactor: extract {x} helpers", "docs: explain {x}", "chore(deps): bump {x}",
             "test: cover {x} edge cases", "style: format {x}", "ci: speed up {x} job", "Add {x} dark mode",
             "docs: fix typo in {x} bug template", "test: reproduce {x} bug (failing)"]
    lines, gold = [], []
    for i in range(250):
        h = f"{rng.randint(0, 16**7):07x}"
        is_fix = rng.random() < 0.15
        lines.append(f"{h} " + rng.choice(fix if is_fix else other).format(x=rng.choice(NOUNS)))
        if is_fix:
            gold.append(h)
    (d / "commits.txt").write_text("\n".join(lines) + "\n")
    (d / ".gold.json").write_text(json.dumps(gold))


@checker("bugfix_commits")
def _(d):
    gold = set(json.loads((d / ".gold.json").read_text()))
    got = set(re.findall(r"\b[0-9a-f]{7}\b", _ans(d)))
    rec = len(got & gold) / max(1, len(gold))
    prec = len(got & gold) / max(1, len(got))
    return rec >= 0.95 and prec >= 0.9, f"recall={rec:.2f} precision={prec:.2f}"


# --------------------------------------------------- 10 security findings
@task("security_findings",
      "review.jsonl has 150 code-review findings ({id, text}). Write ANSWER.txt with the ids (one per line) of "
      "findings that describe a confirmed, exploitable security vulnerability. Skip style issues and hypotheticals.")
def _(d):
    rng = random.Random(10)
    vuln = ["SQL injection in {x} sort param; confirmed with payload", "IDOR: {x} returns other tenants' data (reproduced)",
            "Stored XSS in {x} body executes in admin panel", "Hard-coded signing secret for {x} in prod config (verified)",
            "SSRF: {x} fetches arbitrary internal URLs; hit metadata endpoint"]
    other = ["Consider type hints in {x}", "{x} function is too long", "Possibly unsafe if DEBUG enabled later in {x}",
             "Unused import in {x}", "{x} tests miss edge cases", "Rename variable in {x}", "CSP for {x} could be stricter",
             "{x} uses argon2id correctly (OK)", "Rate limiting present on {x} (OK)"]
    rows, gold = [], []
    for i in range(150):
        is_v = rng.random() < 0.1
        rows.append({"id": f"F{i}", "text": rng.choice(vuln if is_v else other).format(x=rng.choice(NOUNS))})
        if is_v:
            gold.append(f"F{i}")
    (d / "review.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (d / ".gold.json").write_text(json.dumps(gold))


@checker("security_findings")
def _(d):
    gold = set(json.loads((d / ".gold.json").read_text()))
    got = _ids(_ans(d), "F")
    rec = len(got & gold) / max(1, len(gold))
    prec = len(got & gold) / max(1, len(got))
    return rec >= 0.95 and prec >= 0.8, f"recall={rec:.2f} precision={prec:.2f}"


# ------------------------------------------------------------ 11 doc search
@task("doc_search",
      "docs/ has 90 markdown pages. Which single page explains how to safely retry a payment request without "
      "charging the customer twice? Write its path to ANSWER.txt.")
def _(d):
    rng = random.Random(11)
    (d / "docs").mkdir()
    topics = ["authentication", "pagination", "rate-limits", "errors", "webhooks", "sdks", "testing", "refunds",
              "disputes", "payouts", "tax", "invoices", "customers", "subscriptions", "coupons"]
    for i in range(89):
        t = topics[i % len(topics)]
        (d / "docs" / f"{t}-{i}.md").write_text(f"# {t.title()} {i}\n\n" + " ".join(
            rng.choice(["payment", "request", "retry", "customer", "charge", "API", "error", "twice", "safely"])
            for _ in range(120)) + "\n")
    (d / "docs" / "idempotency-keys.md").write_text(
        "# Idempotency keys\n\nSend an `Idempotency-Key` header with each POST. If the network fails, retry with the "
        "same key: the server returns the original result instead of creating a second charge.\n")


@checker("doc_search")
def _(d):
    return "idempotency-keys.md" in _ans(d), _ans(d)[:80]


# ------------------------------------------------------- 12 files by concern
@task("migration_files",
      "List every file in this repo that contains a database schema migration (files that change table structure). "
      "Write the paths, one per line, to ANSWER.txt.")
def _(d):
    gold = ["db/migrations/0041_add_orders_index.py", "db/migrations/0042_add_refund_reason.py",
            "alembic/versions/3f2a9c1_create_users_table.py", "prisma/migrations/20260901_init/migration.sql"]
    decoys = ["scripts/migrate_s3_bucket.sh", "docs/migrating-from-v1.md", "src/cli/migrate_config.py",
              "src/workers/data_migration_notifier.py", "tests/test_migrations_helpers.py", "src/db/seed.py"]
    for p in gold:
        f = d / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("ALTER TABLE orders ADD COLUMN x int;\n" if p.endswith(".sql") else
                     "def upgrade():\n    op.add_column('orders', sa.Column('x', sa.Integer()))\n")
    for p in decoys:
        f = d / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("# migrate things (not schema)\nprint('moving data')\n")
    for i in range(120):
        f = d / "src" / f"feature{i % 12}" / f"f{i}.py"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"def f{i}():\n    return {i}\n")
    (d / ".gold.json").write_text(json.dumps(gold))


@checker("migration_files")
def _(d):
    gold = set(json.loads((d / ".gold.json").read_text()))
    got = {l.strip().lstrip("./") for l in _ans(d).splitlines() if l.strip()}
    return got == gold, f"missing={sorted(gold - got)} extra={sorted(got - gold)}"


# ------------------------------------------------------------- controls
@task("control_fix", "src/stats.py has a bug: mean([1,2,3]) should be 2.0. Fix it. `python3 src/stats.py` prints the "
                     "result.", control=True)
def _(d):
    (d / "src").mkdir()
    (d / "src" / "stats.py").write_text("def mean(xs):\n    return sum(xs) / (len(xs) + 1)\n\n\nprint(mean([1, 2, 3]))\n")


@checker("control_fix")
def _(d):
    r = subprocess.run([sys.executable, "src/stats.py"], cwd=d, capture_output=True, text=True)
    return r.stdout.strip() == "2.0", r.stdout.strip()


@task("control_explain", "In one sentence in ANSWER.txt: what does `slugify` in text.py return for 'Hello World!'?",
      control=True)
def _(d):
    (d / "text.py").write_text("import re\n\ndef slugify(s):\n    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')\n")


@checker("control_explain")
def _(d):
    return "hello-world" in _ans(d), _ans(d)[:80]


@task("control_test", "Add tests/test_text.py with at least two passing pytest-style tests (plain asserts) for "
                      "slugify in text.py. Run them with `python3 -m pytest -q` if pytest is available.", control=True)
def _(d):
    (d / "text.py").write_text("import re\n\ndef slugify(s):\n    return re.sub(r'[^a-z0-9]+', '-', s.lower()).strip('-')\n")


@checker("control_test")
def _(d):
    p = d / "tests" / "test_text.py"
    if not p.exists():
        return False, "missing"
    code = p.read_text()
    n = len(re.findall(r"^def test_", code, re.M))
    ns = {}
    try:
        sys.path.insert(0, str(d))
        exec(compile(code, str(p), "exec"), ns)
        for k, v in list(ns.items()):
            if k.startswith("test_"):
                v()
        ok = n >= 2
    except Exception as e:  # noqa: BLE001
        return False, f"error {e}"
    finally:
        sys.path.remove(str(d))
    return ok, f"tests={n}"
