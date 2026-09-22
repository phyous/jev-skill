import json
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from conftest import FIX, oracle
from jev import auth, hooks as H, parsers
from jev import config as C
from jev import providers as P
from jev.cli import main, parse_labels


# ------------------------------------------------------------------ parsers
def test_parse_claude_read_page():
    els = parsers.parse((FIX / "snapshot_claude_hn.txt").read_text())
    assert parsers.detect((FIX / "snapshot_claude_hn.txt").read_text()) == "claude"
    opus = next(e for e in els if e.name == "Claude Opus 5.5")
    assert opus.ref == "ref_29" and opus.role == "link" and "anthropic.com" in opus.attrs["href"]
    cands = parsers.candidates(els, "click")
    assert all(c.role in parsers.ACTION_ROLES["click"] for c in cands)
    assert not any(c.role == "generic" for c in cands)


def test_parse_chrome_find():
    els = parsers.parse((FIX / "snapshot_chrome_find.txt").read_text())
    assert [e.ref for e in els] == ["ref_101", "ref_102", "ref_103"]
    assert els[0].attrs["href"].startswith("/store/zip-dak")
    assert "first search result" in els[0].context


def test_parse_playwright():
    els = parsers.parse((FIX / "snapshot_playwright_form.yaml").read_text())
    by = {e.name: e for e in els}
    assert by["Where from?"].ref == "e12" and by["Where from?"].attrs["value"] == "San Francisco"
    assert by["Flights"].attrs["url"] == "/flights"
    assert by["Departure date"].attrs["placeholder"] == "YYYY-MM-DD"
    typeable = [e.name for e in parsers.candidates(els, "type")]
    assert typeable == ["Where from?", "Where to?", "Cabin class", "Departure date"]


def test_parse_unknown_raises():
    with pytest.raises(ValueError):
        parsers.parse("just some text")


# -------------------------------------------------------------------- hooks
def _allow_all(n, q, s):
    if q["type"] == "choice":
        return {"type": "choice", "choice": "read_only", "probabilities": {"read_only": .99}, "confidence": .99}
    return {"type": "noul", "noul": .99}


def test_permission_hook_allows_read_only(monkeypatch):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    oracle(_allow_all)
    out = H.run_permission_request(json.dumps({"tool_name": "Bash", "cwd": "/p",
                                               "tool_input": {"command": "git status", "description": "Show status"}}))
    assert json.loads(out) == {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def test_permission_hook_never_denies_and_skips_risky(monkeypatch):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    oracle(_allow_all)
    for cmd in ["git push -f", "rm -rf /"]:
        assert H.run_permission_request(json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})) == ""
    assert H.run_permission_request(json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "x"}})) == ""
    assert H.run_permission_request("not json") == ""


def test_permission_hook_codex_drops_task(monkeypatch):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    asked = []

    def resp(body):
        asked.append(set(body["questions"]))
        return {"model": "t", "answers": {k: _allow_all(k, q, None) for k, q in body["questions"].items()},
                "usage": {"input_tokens": 1}}

    P.set_mock_responder(resp)
    H.run_permission_request(json.dumps({"tool_name": "Bash", "turn_id": "t1", "tool_input": {
        "command": "git add src/a.py", "description": "May I run git add outside the sandbox?"}}))
    assert "serves_task" not in asked[0]


def test_permission_hook_fails_open_without_key():
    out = H.run_permission_request(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}))
    assert out == ""


def test_prompt_submit_hook(monkeypatch):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    oracle(lambda n, q, s: {"type": "choice", "choice": "simple", "probabilities": {"simple": .9}, "confidence": .9})
    out = json.loads(H.run_prompt_submit(json.dumps({"prompt": "what does this return?"})))
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit" and "tier=simple" in ctx
    assert H.run_prompt_submit(json.dumps({"prompt": "/clear"})) == ""


def test_hooks_enable_disable_preserves_existing(fake_home):
    settings = fake_home / ".claude" / "settings.json"
    settings.parent.mkdir()
    existing = {"env": {"A": "1"}, "hooks": {"PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": "other"}]}]}}
    settings.write_text(json.dumps(existing))
    H.set_hook("claude", "guard", True)
    data = json.loads(settings.read_text())
    groups = data["hooks"]["PermissionRequest"]
    assert len(groups) == 2 and groups[0]["hooks"][0]["command"] == "other"
    assert groups[1]["matcher"] == "Bash" and H.TAG in groups[1]["hooks"][0]["command"]
    assert H.status("claude") == {"guard": True, "tier": False}
    H.set_hook("claude", "guard", True)  # idempotent
    assert len(json.loads(settings.read_text())["hooks"]["PermissionRequest"]) == 2
    H.set_hook("claude", "guard", False)
    assert json.loads(settings.read_text()) == existing
    assert list(settings.parent.glob("settings.json.jev-backup-*"))


def test_codex_hooks_file_created(fake_home):
    msg = H.set_hook("codex", "tier", True)
    data = json.loads((fake_home / ".codex" / "hooks.json").read_text())
    entry = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    assert "prompt-submit" in entry["command"] and entry["statusMessage"] and "/hooks" in msg


# ---------------------------------------------------------------------- cli
def test_cli_exit_codes(monkeypatch, capsys, tmp_path):
    f = tmp_path / "items.txt"
    f.write_text("a\nb\n")
    assert main(["filter", "x", "--in", str(f)]) == 2
    assert "jev auth" in capsys.readouterr().err
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    assert main(["classify", "--labels", "one=only", "--in", str(f)]) == 3
    assert main(["filter", "x", "--in", str(f), "--format", "text"]) == 0
    assert "# kept" in capsys.readouterr().out


def test_parse_labels_allows_commas_in_descriptions():
    assert parse_labels("bug=broken, crashes, errors,feature=new capability") == {
        "bug": "broken, crashes, errors", "feature": "new capability"}


def test_cli_announcement_on_stderr(monkeypatch, tmp_path):
    f = tmp_path / "i.txt"
    f.write_text("\n".join(f"line {i}" for i in range(30)))
    env = {**__import__("os").environ, "JEV_PROVIDERS": "mock", "JEV_QUIET": "0",
           "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    r = subprocess.run([sys.executable, "-m", "jev", "filter", "line", "--in", str(f), "--label", "log lines"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0
    assert r.stderr.startswith("jev · filter · 30→") and "log lines" in r.stderr
    json.loads(r.stdout)


def test_usage_log_written(monkeypatch, tmp_path, jev_home):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    monkeypatch.setenv("JEV_RUN_TAG", "t1")
    f = tmp_path / "i.txt"
    f.write_text("a\nb\n")
    main(["filter", "x", "--in", str(f)])
    rec = json.loads((jev_home / "usage.jsonl").read_text().splitlines()[-1])
    assert rec["subcommand"] == "filter" and rec["items_in"] == 2 and rec["tag"] == "t1"


# --------------------------------------------------------------- auth (web)
def test_auth_web_saves_validated_key(monkeypatch, jev_home):
    monkeypatch.setattr(auth, "validate", lambda p, cfg: (True, "jev-1.13.0"))
    urls = []
    monkeypatch.setattr(auth.webbrowser, "open", lambda u: urls.append(u))
    cfg = C.Config.load()
    t = threading.Thread(target=lambda: auth.web(cfg, open_browser=True, timeout_s=10))
    t.start()
    for _ in range(50):
        if urls:
            break
        time.sleep(0.05)
    url = urls[0]
    bad = url.rsplit("/", 1)[0] + "/wrong"
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(bad)
    assert b"CONNECT JEV" in urllib.request.urlopen(url).read()
    data = urllib.parse.urlencode({"provider": "openrouter", "key": "sk-or-secret", "extra": ""}).encode()
    body = urllib.request.urlopen(url, data=data).read()
    assert b"CONNECTED" in body and b"sk-or-secret" not in body
    t.join(5)
    assert C.read_key("openrouter") == "sk-or-secret"
    assert C.key_mode_ok("openrouter")
    assert "openrouter" in C.Config.load().providers


def test_auth_rejects_invalid_key(monkeypatch, jev_home):
    monkeypatch.setattr(auth, "validate", lambda p, cfg: (False, "401 invalid key"))
    ok, info = auth.save_provider("opper", "bad", None, C.Config.load())
    assert not ok and C.read_key("opper") is None
