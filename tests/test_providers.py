import pytest

from conftest import recorded
from jev import config as C
from jev import providers as P
from jev.engine import Run


def setup_keys(*names):
    for n in names:
        C.write_key(n, f"test-key-{n}")


def test_model_id_mapping():
    assert P.PROVIDERS["typesafe"].model_id("jev-latest") == "jev-latest"
    assert P.PROVIDERS["openrouter"].model_id("jev-latest") == "~typesafe/jev-latest"
    assert P.PROVIDERS["openrouter"].model_id("jev-1.13.0") == "typesafe/jev-1.13"
    assert P.PROVIDERS["vercel"].model_id("jev-1.13.0") == "typesafe-ai/jev"
    assert not P.PROVIDERS["vercel"].pins_version
    assert P.PROVIDERS["opper"].model_id("jev-latest") == "typesafe/jev-1.13.0"


def test_cloudflare_wrap_unwrap():
    cf = P.PROVIDERS["cloudflare"]
    body = {"state": "s", "model": "typesafe/jev", "questions": {"q": {}}}
    assert cf.wrap(body) == {"model": "typesafe/jev", "input": {"state": "s", "questions": {"q": {}}}}
    assert "answers" in cf.unwrap(recorded("cloudflare"))


@pytest.mark.parametrize("name", ["typesafe", "openrouter", "vercel"])
def test_recorded_responses_normalize(name, monkeypatch):
    setup_keys(name)
    seen = {}

    def fake_post(url, headers, body, timeout):
        seen.update(url=url, auth=headers["Authorization"], model=body["model"])
        return 200, recorded(name)

    monkeypatch.setattr(P, "_post", fake_post)
    cfg = C.Config.load()
    data = P.call_provider(name, "hello", {"ok": {"type": "noul", "instructions": "x"}}, cfg)
    assert 0.9 < data["answers"]["ok"]["noul"] <= 1
    assert seen["auth"] == f"Bearer test-key-{name}"
    assert data["_meta"]["provider"] == name


def test_openrouter_cost_used(monkeypatch):
    setup_keys("openrouter")
    monkeypatch.setattr(P, "_post", lambda *a: (200, recorded("openrouter")))
    monkeypatch.setenv("JEV_PROVIDERS", "openrouter")
    run = Run("t", C.Config.load())
    run.ask("hello", {"ok": {"type": "noul", "instructions": "x"}})
    assert run.cost_usd == pytest.approx(0.000001722)
    assert "typesafe/jev-1.13-20260917" in run.models


def test_failover_on_overload(monkeypatch):
    setup_keys("typesafe", "openrouter")
    calls = []

    def fake_post(url, headers, body, timeout):
        calls.append(url)
        if "typesafe.ai" in url:
            return 529, "overloaded"
        return 200, recorded("openrouter")

    monkeypatch.setattr(P, "_post", fake_post)
    r = P.Router(C.Config.load())
    data = r.call("hi", {"ok": {"type": "noul", "instructions": "x"}})
    assert data["_meta"]["provider"] == "openrouter"
    assert "typesafe" in r.dead
    # the dead provider is skipped for the rest of the invocation
    r.call("hi", {"ok": {"type": "noul", "instructions": "x"}})
    assert sum("typesafe.ai" in c for c in calls) == 1


def test_validation_error_does_not_fail_over(monkeypatch):
    setup_keys("typesafe", "openrouter")
    monkeypatch.setattr(P, "_post", lambda *a: (422, "bad question"))
    r = P.Router(C.Config.load())
    with pytest.raises(P.ProviderError) as e:
        r.call("hi", {"ok": {"type": "noul", "instructions": "x"}})
    assert e.value.status == 422
    assert not r.dead


def test_rate_limit_retries_then_succeeds(monkeypatch):
    setup_keys("typesafe")
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    seq = iter([(429, "slow down"), (429, "slow down"), (200, recorded("typesafe"))])
    monkeypatch.setattr(P, "_post", lambda *a: next(seq))
    data = P.call_provider("typesafe", "hi", {"ok": {"type": "noul", "instructions": "x"}}, C.Config.load())
    assert data["answers"]["ok"]["noul"] == 0.97


def test_no_provider_raises_not_configured():
    r = P.Router(C.Config.load())
    with pytest.raises(P.NotConfigured):
        r.call("hi", {})


def test_env_key_overrides_file(monkeypatch):
    C.write_key("typesafe", "from-file")
    monkeypatch.setenv("TYPESAFE_API_KEY", "from-env")
    assert C.read_key("typesafe") == "from-env"


def test_key_file_mode_0600():
    p = C.write_key("openrouter", "k")
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    assert C.key_mode_ok("openrouter") is True
