"""Declarative pipeline presets (SPEC §9, Stage 4).

A preset is YAML in `pipelines/` that expands into the same `steps` list a caller could have
written by hand — §6.1 already allows `steps` to be omitted when `pipeline` names a preset, so
nothing about the job contract changes. Expansion happens once, at submission, and the expanded
steps are what the manifest records: a preset is a *shorthand*, never a hidden runtime layer.
That keeps a job reproducible even if the preset file is edited afterwards.

Expansion features, kept to what the six presets in Stage 4 actually need:

* `vars` — defaults declared by the preset, overridable per job.
* `${name}` substitution in params. A lone `${name}` keeps the value's **type** (so a bpm stays
  a float, not a string). A var that resolves to `None` **drops the key entirely**, so the
  adapter's own default applies rather than an explicit null.
* `for_each: <list var>` — one step per item, exposing `${item}` and `${index}`.
* `repeat: <int or ${var}>` — N copies of a step, exposing `${index}`.
* `source_step: previous | first:<op> | last:<op> | <int>` — resolved to a concrete index after
  expansion, because expansion changes the numbering.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

import yaml

ROOT = Path(__file__).resolve().parents[1]
PIPELINES_DIR = ROOT / "pipelines"

_VAR = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_LONE_VAR = re.compile(r"^\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}$")

_DROP = object()  # marker: this key resolved to nothing and should not be emitted


class PresetError(ValueError):
    """A preset is malformed or asks for something impossible. Raised at submission, so a bad
    preset fails before a job folder exists rather than mid-run."""


def list_presets() -> list[str]:
    if not PIPELINES_DIR.is_dir():
        return []
    return sorted(p.stem for p in PIPELINES_DIR.glob("*.yaml"))


def load_preset(name: str) -> dict:
    path = PIPELINES_DIR / f"{name}.yaml"
    if not path.is_file():
        available = ", ".join(list_presets()) or "none"
        raise PresetError(f"unknown pipeline {name!r}; available: {available}")
    try:
        data = yaml.safe_load(path.read_text("utf-8"))
    except yaml.YAMLError as exc:
        raise PresetError(f"{name}.yaml is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or "steps" not in data:
        raise PresetError(f"{name}.yaml must be a mapping containing `steps`")
    return data


def _substitute(value: Any, scope: dict) -> Any:
    """Replace ${vars}. A lone reference preserves the value's type; embedded ones stringify."""
    if isinstance(value, str):
        lone = _LONE_VAR.match(value)
        if lone:
            if lone.group(1) not in scope:
                raise PresetError(f"undefined variable ${{{lone.group(1)}}}")
            resolved = scope[lone.group(1)]
            return _DROP if resolved is None else resolved

        def repl(m: re.Match) -> str:
            if m.group(1) not in scope:
                raise PresetError(f"undefined variable ${{{m.group(1)}}}")
            return str(scope[m.group(1)])

        return _VAR.sub(repl, value)
    if isinstance(value, dict):
        out = {k: _substitute(v, scope) for k, v in value.items()}
        return {k: v for k, v in out.items() if v is not _DROP}
    if isinstance(value, list):
        return [v for v in (_substitute(v, scope) for v in value) if v is not _DROP]
    return value


def _resolve_source(ref: Any, index: int, ops: list[str]) -> int:
    """Turn a symbolic step reference into an index. Expansion renumbers steps, so presets must
    not hardcode integers for anything that follows a `for_each` or `repeat`."""
    if isinstance(ref, int):
        target = ref
    elif isinstance(ref, str):
        if ref == "previous":
            target = index - 1
        elif ref.startswith(("first:", "last:")):
            kind, _, op = ref.partition(":")
            matches = [i for i, o in enumerate(ops[:index]) if o == op]
            if not matches:
                raise PresetError(f"step {index} references {ref!r}, but no earlier {op!r} step")
            target = matches[0] if kind == "first" else matches[-1]
        else:
            raise PresetError(f"bad source_step {ref!r}")
    else:
        raise PresetError(f"bad source_step {ref!r}")
    if not 0 <= target < index:
        raise PresetError(
            f"step {index} references step {target}, which is not an earlier step")
    return target


def expand(preset: dict, overrides: Optional[dict] = None) -> list[dict]:
    """Expand a preset into a concrete `[{op, params}, ...]` list."""
    scope = dict(preset.get("vars") or {})
    for key, value in (overrides or {}).items():
        scope[key] = value

    raw_steps: list[dict] = []
    for spec in preset["steps"]:
        if not isinstance(spec, dict) or "op" not in spec:
            raise PresetError(f"each step needs an `op`; got {spec!r}")

        if "for_each" in spec:
            var = spec["for_each"]
            items = scope.get(var)
            if items is None:
                raise PresetError(f"for_each refers to ${{{var}}}, which is not defined")
            if not isinstance(items, list):
                raise PresetError(f"for_each variable ${{{var}}} must be a list, got {items!r}")
            for i, item in enumerate(items):
                raw_steps.append({"op": spec["op"],
                                  "params": dict(spec.get("params") or {}),
                                  "_scope": {**scope, "item": item, "index": i}})
        else:
            count = spec.get("repeat", 1)
            if isinstance(count, str):
                count = _substitute(count, scope)
            count = int(count)
            if count < 1:
                raise PresetError(f"repeat must be >= 1, got {count}")
            for i in range(count):
                raw_steps.append({"op": spec["op"],
                                  "params": dict(spec.get("params") or {}),
                                  "_scope": {**scope, "index": i}})

    ops = [s["op"] for s in raw_steps]
    steps: list[dict] = []
    for index, raw in enumerate(raw_steps):
        params = _substitute(raw["params"], raw["_scope"])
        if params is _DROP:
            params = {}
        # Convention: any param named `*_step` holds one step reference, `*_steps` holds a list.
        # Resolving by name keeps presets readable and means a new op needing an upstream
        # reference gets it for free, without touching this module.
        for key, value in list(params.items()):
            if key.endswith("_steps"):
                if isinstance(value, str) and value.startswith("all:"):
                    op = value.split(":", 1)[1]
                    matches = [i for i, o in enumerate(ops[:index]) if o == op]
                    if not matches:
                        raise PresetError(
                            f"step {index} references {value!r}, but no earlier {op!r} step")
                    params[key] = matches
                else:
                    params[key] = [_resolve_source(r, index, ops) for r in value]
            elif key.endswith("_step"):
                params[key] = _resolve_source(value, index, ops)
        steps.append({"op": raw["op"], "params": params})
    return steps


def expand_named(name: str, overrides: Optional[dict] = None) -> list[dict]:
    return expand(load_preset(name), overrides)
