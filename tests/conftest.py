import json
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def jev_home(tmp_path, monkeypatch):
    home = tmp_path / "typesafe"
    monkeypatch.setenv("JEV_HOME", str(home))
    monkeypatch.setenv("JEV_QUIET", "1")
    for k in ("TYPESAFE_API_KEY", "JEV_PROVIDERS", "JEV_RUN_TAG"):
        monkeypatch.delenv(k, raising=False)
    from jev import providers
    providers.set_mock_responder(None)
    yield home
    providers.set_mock_responder(None)


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    return h


def recorded(name: str) -> dict:
    return json.loads((FIX / "responses" / f"{name}.json").read_text())


@pytest.fixture
def mock_cfg(monkeypatch):
    monkeypatch.setenv("JEV_PROVIDERS", "mock")
    from jev import config as C
    return C.Config.load()


def oracle(fn):
    """Install a mock responder: fn(question_name, question, state) -> answer dict."""
    from jev import providers

    def responder(body):
        answers = {n: fn(n, q, body["state"]) for n, q in body["questions"].items()}
        return {"model": "jev-test", "answers": answers, "usage": {"input_tokens": 100, "output_tokens": 0}}

    providers.set_mock_responder(responder)
