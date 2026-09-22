"""Key onboarding. The agent never sees a key: `jev auth --web` serves a one-shot
page on 127.0.0.1, `jev auth` prompts with echo off in the user's terminal."""
from __future__ import annotations

import getpass
import html
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

from . import config as C
from .providers import PROVIDER_INFO, PROVIDERS, ProviderError, call_provider

VALIDATION_Q = {"ok": {"type": "noul", "instructions": "The text is a greeting."}}


def validate(provider: str, cfg: C.Config) -> tuple[bool, str]:
    try:
        data = call_provider(provider, "hello there", VALIDATION_Q, cfg, max_retries=2)
        return True, data.get("model") or "?"
    except ProviderError as e:
        return False, str(e)


def save_provider(provider: str, key: str, opts: dict | None, cfg: C.Config) -> tuple[bool, str]:
    """Write key (0600), validate it, and add the provider to config order."""
    prev_key = C.read_key(provider) if provider != "typesafe" else None
    path = C.write_key(provider, key)
    if opts:
        cfg.provider_options.setdefault(provider, {}).update({k: v for k, v in opts.items() if v})
    ok, info = validate(provider, cfg)
    if not ok:
        if prev_key:
            C.write_key(provider, prev_key)
        else:
            path.unlink(missing_ok=True)
        return False, info
    if provider not in cfg.providers:
        # direct first, then gateways in the order the user adds them
        cfg.providers = ([provider] + cfg.providers) if provider == "typesafe" else (cfg.providers + [provider])
    cfg.save()
    return True, info


# ------------------------------------------------------------------- terminal
def terminal(cfg: C.Config) -> int:
    names = [p for p in PROVIDER_INFO]
    print("Connect a Jev provider. Your key is stored at ~/.config/typesafe/keys/<provider> (mode 0600).\n")
    for i, p in enumerate(names, 1):
        label, url = PROVIDER_INFO[p]
        print(f"  {i}. {label:30s} keys: {url}")
    choice = input("\nProvider number [1]: ").strip() or "1"
    try:
        provider = names[int(choice) - 1]
    except (ValueError, IndexError):
        print("invalid choice", file=sys.stderr)
        return 3
    opts = {}
    if provider == "cloudflare":
        opts["account_id"] = input("Cloudflare account id: ").strip()
    if provider == "litellm":
        opts["base_url"] = input("LiteLLM proxy base URL: ").strip()
    key = getpass.getpass(f"{PROVIDER_INFO[provider][0]} API key (hidden): ").strip()
    if not key:
        print("no key entered", file=sys.stderr)
        return 3
    ok, info = save_provider(provider, key, opts, cfg)
    if ok:
        print(f"key saved for {provider} · validated · {info}")
        return 0
    print(f"validation failed for {provider}: {info}\nNothing was saved.", file=sys.stderr)
    return 1


# ------------------------------------------------------------------------ web
PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Connect Jev</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{{--bg:#fafaf7;--fg:#1d1d1b;--mut:#6b6b66;--line:#d9d8d2;--acc:#1d1d1b}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161615;--fg:#eceae4;--mut:#9b998f;--line:#34332f;--acc:#eceae4}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;max-width:560px;margin:48px auto;padding:0 16px}}
h1{{font-size:22px;letter-spacing:.02em}} p,li{{color:var(--mut)}} label{{display:block;margin:18px 0 6px}}
select,input{{width:100%;box-sizing:border-box;padding:10px;border:1px solid var(--line);background:transparent;color:var(--fg);font:inherit;border-radius:6px}}
button{{margin-top:22px;padding:10px 18px;border:1px solid var(--acc);background:var(--acc);color:var(--bg);font:inherit;border-radius:6px;cursor:pointer}}
.msg{{padding:12px;border:1px solid var(--line);border-radius:6px;margin-top:18px}} a{{color:var(--fg)}}
</style></head><body>
<h1>CONNECT JEV</h1>
<p>The key goes straight from this page to <code>~/.config/typesafe/keys/</code> (mode 0600). Your coding agent never sees it.</p>
{msg}
<form method="post">
<label for="p">Provider</label>
<select id="p" name="provider">{options}</select>
<label for="k">API key</label>
<input id="k" name="key" type="password" autocomplete="off" required>
<label for="a">Cloudflare account id / LiteLLM base URL (only for those providers)</label>
<input id="a" name="extra" autocomplete="off">
<button type="submit">Save and validate</button>
</form>
<p>Need a key? {links}</p>
</body></html>"""

DONE = """<!doctype html><html><head><meta charset="utf-8"><title>Jev connected</title>
<style>body{{font:15px/1.5 ui-monospace,Menlo,monospace;max-width:560px;margin:48px auto;padding:0 16px;background:#fafaf7;color:#1d1d1b}}
@media (prefers-color-scheme:dark){{body{{background:#161615;color:#eceae4}}}}</style></head>
<body><h1>CONNECTED</h1><p>Key saved for <b>{provider}</b> and validated against <b>{model}</b>.</p>
<p>You can close this tab and return to your agent.</p></body></html>"""


def web(cfg: C.Config, *, open_browser: bool = True, timeout_s: int = 600) -> int:
    token = secrets.token_urlsafe(16)
    result: dict = {}
    done = threading.Event()

    def render(msg: str = "") -> bytes:
        opts = "".join(f'<option value="{p}">{html.escape(PROVIDER_INFO[p][0])}</option>' for p in PROVIDER_INFO)
        links = " · ".join(f'<a href="{u}" target="_blank" rel="noopener">{html.escape(l)}</a>'
                           for l, u in PROVIDER_INFO.values())
        return PAGE.format(msg=f'<div class="msg">{html.escape(msg)}</div>' if msg else "", options=opts,
                           links=links).encode()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _ok_path(self):
            return self.path.split("?")[0] == f"/{token}"

        def _send(self, body: bytes, code=200):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._ok_path():
                return self._send(b"not found", 404)
            self._send(render())

        def do_POST(self):
            if not self._ok_path():
                return self._send(b"not found", 404)
            n = int(self.headers.get("Content-Length", "0"))
            form = urllib.parse.parse_qs(self.rfile.read(min(n, 20000)).decode())
            provider = (form.get("provider") or [""])[0]
            key = (form.get("key") or [""])[0].strip()
            extra = (form.get("extra") or [""])[0].strip()
            if provider not in PROVIDER_INFO or not key:
                return self._send(render("Pick a provider and paste a key."))
            opts = {"account_id": extra} if provider == "cloudflare" else {"base_url": extra} if provider == "litellm" else None
            ok, info = save_provider(provider, key, opts, cfg)
            if not ok:
                return self._send(render(f"Validation failed: {info}. Nothing was saved."))
            result.update(provider=provider, model=info)
            self._send(DONE.format(provider=html.escape(provider), model=html.escape(info)).encode())
            done.set()

    srv = HTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{srv.server_port}/{token}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    print(f"jev auth: opening {url}\n(waiting up to {timeout_s // 60} min for you to paste a key there)", file=sys.stderr)
    if open_browser:
        webbrowser.open(url)
    got = done.wait(timeout_s)
    srv.shutdown()
    if got:
        print(f"key saved for {result['provider']} · validated · {result['model']}")
        return 0
    print("jev auth: timed out with no key saved. Run `jev auth` in your terminal instead.", file=sys.stderr)
    return 1
