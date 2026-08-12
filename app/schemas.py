"""Pydantic contracts — the frozen SPEC §6 data model.

These types are the wire + on-disk shape of a job. `manifest.json` is a serialized
`Manifest`. Fields and their rationale are frozen in SPEC §6.2 — do not add/rename/drop
fields here without amending SPEC §6 first (SPEC §10: "silently changing a frozen
contract" is an anti-pattern).

Note on Optional take fields: audio-analysis values (`key`, `bpm_*`, `vram_peak_mb`,
`duration_sec`) are computed by real adapters at Stage 3. Stage 2 stub adapters return
correctly-shaped takes with those left `None`. The fields still exist — only their
values are deferred.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

# --- Operation registry (SPEC §5) — fixed vocabulary --------------------------
Op = Literal[
    "stemgen",
    "arrange",
    "voice",
    "transcribe",
    "separate",
    "extract",
    "bed",
    "longform",
    "master",
    "visualize",
    "visualize_long",
    "train_lora",
]

# --- Job / step lifecycle (SPEC §6.4) ----------------------------------------
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]
StepStatus = Literal["pending", "running", "done", "failed"]


# --- Request shapes (SPEC §6.1) ----------------------------------------------
class StepRequest(BaseModel):
    """One requested step. `params` are op-specific (validated by the adapter and the
    SPEC §8 domain rules), so they stay a free-form mapping here."""

    op: Op
    params: dict[str, Any] = Field(default_factory=dict)


class JobRequest(BaseModel):
    """POST /jobs body. `steps` may be omitted when `pipeline` names a preset (Stage 4);
    until presets exist, `steps` is required in practice and the queue rejects an empty
    job. `inputs` maps a logical name -> a path under the job's input/ folder."""

    pipeline: Optional[str] = None
    inputs: dict[str, str] = Field(default_factory=dict)
    steps: Optional[list[StepRequest]] = None
    # Stage 4: overrides for a preset's declared `vars`. Ignored when `steps` is given
    # explicitly, since there is no preset to parameterise.
    vars: dict[str, Any] = Field(default_factory=dict)


# --- Result shapes (SPEC §6.2, §6.3) -----------------------------------------
class Take(BaseModel):
    """One run of a step. Re-running a step appends a new Take; takes are never
    overwritten (SPEC §6.3)."""

    n: int  # 1-based take number; matches the take_NN folder
    outputs: list[str] = Field(default_factory=list)  # paths under the job workspace
    seed: Optional[int] = None  # the only way to reproduce a good take (SPEC §6.2)
    log: Optional[str] = None  # path to the streamed step log
    exit_code: Optional[int] = None
    host: str = "local"  # "local" | remote host id (SPEC §6.2)
    cost_usd: float = 0.0  # populated by the remote runner
    # --- computed by real adapters at Stage 3; None from Stage 2 stubs ---
    key: Optional[str] = None  # required by longform crossfades (SPEC §6.2, §8.5)
    duration_sec: Optional[float] = None
    vram_peak_mb: Optional[int] = None  # primary 8 GB diagnostic (SPEC §6.2)
    bpm_measured: Optional[float] = None
    bpm_drift: Optional[float] = None  # drift over threshold => unusable for MIDI (SPEC §6.2)


class ManifestStep(BaseModel):
    """A step as recorded in the manifest, with all of its takes."""

    op: Op
    status: StepStatus = "pending"
    params: dict[str, Any] = Field(default_factory=dict)
    selected_take: Optional[int] = None  # the take `n` downstream steps read (SPEC §6.3)
    takes: list[Take] = Field(default_factory=list)


class Manifest(BaseModel):
    """The whole job record. Serialized to workspace/<job_id>/manifest.json and
    rewritten after every step, not at job end (SPEC §6.2)."""

    job_id: str
    pipeline: Optional[str] = None
    status: JobStatus = "queued"
    inputs: dict[str, str] = Field(default_factory=dict)
    steps: list[ManifestStep] = Field(default_factory=list)
    created_at: str  # ISO-8601 UTC
    updated_at: str  # ISO-8601 UTC
