"""Paths, config file, and key storage.

Keys live at ~/.config/typesafe/keys/<provider> (mode 0600). The agent never
reads them; only this module does, and it never prints them.
"""
from __future__ import annotations

import json
import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

__version__ = "0.1.0"


def home() -> Path:
    return Path(os.environ.get("JEV_HOME", Path.home() / ".config" / "typesafe"))


def keys_dir() -> Path:
    return home() / "keys"


def config_path() -> Path:
    return home() / "config.toml"


def usage_path() -> Path:
    return home() / "usage.jsonl"


def state_path() -> Path:
    """Small JSON file for runtime state: last evaluated model version, etc."""
    return home() / "state.json"


DEFAULT_THRESHOLDS = {
    "filter_min": 0.6,
    "filter_widen_band": 0.15,
    "rank_widen_band": 0.35,
    "pick_needs_review_below": 0.7,
    "classify_low_conf_below": 0.6,
    "guard_allow_min": 0.9,
    "min_items_filter": 20,
    "min_candidates_pick": 10,
}


@dataclass
class Config:
    model: str = "jev-latest"
    providers: list[str] = field(default_factory=lambda: ["typesafe", "openrouter", "vercel"])
    agent_input_price_per_mtok: float = 3.00
    thresholds: dict = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))
    announce: bool = True
    max_items_per_request: int = 48
    item_max_chars: int = 1500
    timeout_s: float = 20.0
    provider_options: dict = field(default_factory=dict)  # e.g. {"cloudflare": {"account_id": ".."}, "litellm": {"base_url": ".."}}

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        p = config_path()
        if p.exists():
            data = tomllib.loads(p.read_text())
            for k in ("model", "providers", "agent_input_price_per_mtok", "max_items_per_request",
                      "item_max_chars", "timeout_s"):
                if k in data:
                    setattr(cfg, k, data[k])
            cfg.thresholds.update(data.get("thresholds", {}))
            if "announce" in data:
                cfg.announce = bool(data["announce"].get("enabled", True)) if isinstance(data["announce"], dict) else bool(data["announce"])
            cfg.provider_options = data.get("provider_options", {})
        if os.environ.get("JEV_QUIET") == "1":
            cfg.announce = False
        if os.environ.get("JEV_PROVIDERS"):
            cfg.providers = [p.strip() for p in os.environ["JEV_PROVIDERS"].split(",") if p.strip()]
        return cfg

    def save(self) -> None:
        home().mkdir(parents=True, exist_ok=True)
        lines = [
            f'model = "{self.model}"',
            "providers = [" + ", ".join(f'"{p}"' for p in self.providers) + "]",
            f"agent_input_price_per_mtok = {self.agent_input_price_per_mtok}",
            f"max_items_per_request = {self.max_items_per_request}",
            f"item_max_chars = {self.item_max_chars}",
            f"timeout_s = {self.timeout_s}",
            "",
            "[thresholds]",
            *[f"{k} = {v}" for k, v in self.thresholds.items()],
            "",
            "[announce]",
            f"enabled = {'true' if self.announce else 'false'}",
        ]
        for prov, opts in self.provider_options.items():
            lines += ["", f"[provider_options.{prov}]", *[f'{k} = "{v}"' for k, v in opts.items()]]
        config_path().write_text("\n".join(lines) + "\n")


ENV_KEYS = {"typesafe": "TYPESAFE_API_KEY"}


def read_key(provider: str) -> str | None:
    env = ENV_KEYS.get(provider)
    if env and os.environ.get(env):
        return os.environ[env].strip()
    p = keys_dir() / provider
    if p.exists():
        return p.read_text().strip() or None
    return None


def write_key(provider: str, key: str) -> Path:
    d = keys_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(home(), 0o700)
    os.chmod(d, 0o700)
    p = d / provider
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.strip() + "\n")
    os.chmod(p, 0o600)
    return p


def key_mode_ok(provider: str) -> bool | None:
    p = keys_dir() / provider
    if not p.exists():
        return None
    return stat.S_IMODE(p.stat().st_mode) == 0o600


def configured_providers(cfg: Config | None = None) -> list[str]:
    cfg = cfg or Config.load()
    return [p for p in cfg.providers if p == "mock" or read_key(p)]


def load_state() -> dict:
    try:
        return json.loads(state_path().read_text())
    except Exception:
        return {}


def save_state(update: dict) -> None:
    s = load_state()
    s.update(update)
    home().mkdir(parents=True, exist_ok=True)
    state_path().write_text(json.dumps(s, indent=2))
