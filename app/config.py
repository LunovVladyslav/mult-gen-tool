"""Load config.toml (Stage 1 file) for the orchestrator. Runs in the orchestrator env
(Python 3.12), so `tomllib` is available."""
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_config() -> dict:
    with (ROOT / "config.toml").open("rb") as fh:
        return tomllib.load(fh)


def workspace_root(cfg: dict) -> Path:
    return ROOT / cfg["paths"]["workspace"]


def daw_exchange(cfg: dict) -> Path:
    return Path(cfg["paths"]["daw_exchange"])


def conda_exe(cfg: dict) -> str | None:
    return (cfg.get("bin") or {}).get("conda") or None


def tool_env(cfg: dict) -> dict[str, str]:
    """Machine-specific paths the tool wrappers need, passed as environment variables so no
    adapter ever holds a machine path. Currently: the ACE-Step 1.5 checkout, which lives
    outside this repo."""
    env: dict[str, str] = {}
    for tool in cfg.get("tools", []):
        repo = tool.get("repo")
        if repo:
            env[f"{tool['name'].upper()}_REPO"] = str(repo)
    return env


def timeout_for(cfg: dict, op: str) -> int | None:
    runner = cfg.get("runner", {})
    t = runner.get("timeouts", {}).get(op)
    if t is None:
        t = runner.get("default_timeout_sec")
    return t if t and t > 0 else None  # 0 / None => no local timeout
