"""Download the ACE-Step checkpoints this 8 GB machine actually needs.

Kept a separate, explicit step rather than letting the first job pull several GB inside a
step that has a timeout — a download is not a generation, and hiding it there makes the first
run look like a hang.

Picked for this GPU (vendor's own gpu_config.py, tier3 = 6-8 GB):
  * DiT **base** — `lego`/`stemgen` is base-only upstream, and XL (4B) needs 9.0 GB of weights,
    more than this whole card (SPEC §11)
  * LM **0.6B** — tier3's recommended LM
  * the main model bundle (VAE + text encoder)

Run inside the acestep env, from the ACE-Step repo:

    conda run -p ./tools/acestep/env python scripts/acestep_fetch_models.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

DIT_MODEL = "acestep-v15-base"
LM_MODEL = "acestep-5Hz-lm-0.6B"


def main() -> int:
    repo = os.environ.get("ACESTEP_REPO")
    if not repo:
        # fall back to config.toml so the script is runnable on its own
        try:
            import tomllib
            cfg_path = Path(__file__).resolve().parents[1] / "config.toml"
            with cfg_path.open("rb") as fh:
                cfg = tomllib.load(fh)
            repo = next(t["repo"] for t in cfg["tools"] if t.get("repo"))
        except Exception as exc:  # noqa: BLE001
            sys.exit(f"ACESTEP_REPO not set and config.toml unreadable: {exc}")
    if not (Path(repo) / "cli.py").is_file():
        sys.exit(f"no cli.py under {repo}")
    sys.path.insert(0, repo)
    os.chdir(repo)  # checkpoints resolve relative to the project root

    from acestep.model_downloader import (  # noqa: E402
        ensure_dit_model, ensure_lm_model, ensure_main_model, get_checkpoints_dir,
    )

    target = get_checkpoints_dir()
    print(f"checkpoints dir: {target}\n")

    steps = [
        ("main model (VAE + text encoder)", lambda: ensure_main_model()),
        (f"DiT {DIT_MODEL} (base — required by lego/stemgen)", lambda: ensure_dit_model(DIT_MODEL)),
        (f"LM {LM_MODEL} (tier3 recommendation for 6-8 GB)", lambda: ensure_lm_model(LM_MODEL)),
    ]

    failed = []
    for label, fn in steps:
        print(f"--- {label} ---", flush=True)
        try:
            ok, message = fn()
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"{type(exc).__name__}: {exc}"
        print(f"    {'OK' if ok else 'FAILED'}: {message}\n", flush=True)
        if not ok:
            failed.append(label)

    if failed:
        print("NOT READY: " + "; ".join(failed))
        return 1
    print(f"all checkpoints present under {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
