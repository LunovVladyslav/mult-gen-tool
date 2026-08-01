# SETUP.md — creating the tool environments

Stage 1 is complete when `python scripts/doctor.py` reports green for every tool.
Each ML tool gets its **own conda env** (SPEC §3.1) — never a shared one. The
orchestrator process never imports these tools; it calls them as subprocesses.

## 0. Prerequisites

- **conda** — installed on this machine via winget (`Anaconda.Miniconda3`) at
  `C:\Users\vlady\miniconda3`. It is **not** on PATH; `doctor.py` and the runners find
  it through `[bin].conda` in `config.toml`, so no `conda init` / profile edit is
  required. (Prefer conda on PATH instead? Run `conda init powershell`, restart the
  shell, and blank out `[bin].conda`.)
- **ffmpeg** — installed via winget (`Gyan.FFmpeg`); on `PATH` after a shell restart.
- An NVIDIA driver new enough for **Blackwell / sm_120**.
- The base (orchestrator) interpreter is **Python 3.14** here — fine for `doctor.py`
  (needs 3.11+ for `tomllib`).

## 1. The critical rule: cu128 torch FIRST

The GPU is compute capability **sm_120**. Most tools' `requirements.txt` pull a
**cu126** torch build that **will not run** on sm_120. In every GPU tool env,
install torch/torchaudio for **cu128 before anything else** — if another package
installs first, pip resolves torch back to an incompatible build.

```bash
# pattern for each GPU tool (run from the repo root)
conda create -p ./tools/<tool>/env -c conda-forge --override-channels python=3.10 -y
conda run -p ./tools/<tool>/env python -m pip install \
    --index-url https://download.pytorch.org/whl/cu128 torch torchaudio
conda run -p ./tools/<tool>/env python -m pip install -r ./tools/<tool>/requirements.txt
```

The env lives at `tools/<tool>/env/` (a conda *prefix* env, kept inside the tool
folder). `doctor.py` and `tools/<tool>/run.ps1` both look for it there.

For the **non-torch** envs (`basicpitch`, `matchering`) skip the torch line:

```bash
conda create -p ./tools/<tool>/env -c conda-forge --override-channels python=3.10 -y
conda run -p ./tools/<tool>/env python -m pip install -r ./tools/<tool>/requirements.txt
```

> **Channels:** we build from **conda-forge** (`-c conda-forge --override-channels`).
> Recent conda blocks the Anaconda *defaults* channels (`pkgs/main`, `pkgs/r`,
> `pkgs/msys2`) behind a Terms-of-Service acceptance, and those terms carry
> commercial-use conditions. conda-forge sidesteps both. Do **not** `conda tos accept`
> the defaults channels unless you've decided you want to use them.
>
> **conda isn't on PATH here** — prefix each command with the full path
> `C:\Users\vlady\miniconda3\Scripts\conda.exe`, or run from an **Anaconda Prompt**.

Already done: `ffmpeg` installed; `matchering` and `demucs` envs built (conda-forge).
The `demucs` build confirmed **torch 2.11.0+cu128 runs on the sm_120 GPU (8151 MB)** —
reuse that exact torch build for the GPU envs below. Three remaining to create:
`acestep`, `rvc`, `basicpitch`.

## 2. Per-tool notes

| tool | env | notes |
|------|-----|-------|
| `acestep` | `tools/acestep/env` | ACE-Step 1.5 — serves `stemgen` + `arrange`. cu128 first. |
| `rvc` | `tools/rvc/env` | `fairseq` is the likely blocker (SPEC §11). If it resists > 1h, switch to Seed-VC / Applio and update `tools/rvc/`. |
| `demucs` | `tools/demucs/env` | Third-party reference material only (SPEC §3.2). |
| `basicpitch` | `tools/basicpitch/env` | TensorFlow/ONNX, **not** torch — no cu128 step needed. |
| `matchering` | `tools/matchering/env` | CPU only, no torch — skip the cu128 step. |
| `video` (ffmpeg) | *(system binary)* | Installed; on `PATH` after a shell restart. |

> Exact dependency pins and CLI entrypoints are filled in at **Stage 3**, when each
> adapter is verified against Stage 0 measurements. The `requirements.txt` files and
> `run.ps1`/`run.sh` wrappers carry `TODO(stage-3)` markers where that applies.

## 3. Point the DAW exchange folder somewhere real

Edit `config.toml` → `[paths] daw_exchange` to a folder you can drag from into
Cubase. `export` copies selected takes there.

## 4. Verify

```bash
python scripts/doctor.py
```

Green for every tool = Stage 1 done. Red lines tell you which env is missing or
which import/CUDA check failed, with the fix.
