"""Job folders, takes, and manifest I/O (SPEC §4, §6.2, §6.3).

Invariants enforced here:
- Every step writes to output/<step>/take_NN/; re-running a step **appends** a take and
  never overwrites (SPEC §6.3).
- The manifest is rewritten after every step, not at job end (SPEC §6.2) — callers save()
  after each mutation.
"""
from __future__ import annotations

import os
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from .schemas import JobRequest, Manifest, ManifestStep


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def step_slug(i: int, step: ManifestStep) -> str:
    """Stable, collision-free folder name for a step: index + op + discriminator.
    e.g. `00_stemgen_drums`. The index guarantees uniqueness even for repeated ops."""
    disc = step.params.get("target_instrument")
    base = f"{i:02d}_{step.op}"
    return f"{base}_{disc}" if disc else base


class Workspace:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def manifest_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "manifest.json"

    def create_job(self, req: JobRequest) -> Manifest:
        # A job id is a timestamp to the second plus two random bytes, so two jobs created in
        # the same second collide once in ~65k. `exist_ok=True` made that collision silent:
        # the second job adopted the first one's directory and overwrote its manifest, and the
        # symptom was a caller polling its own job id and being told about someone else's
        # steps. Claim the directory exclusively instead, and re-roll if it is taken.
        for _ in range(20):
            job_id = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
            jd = self.job_dir(job_id)
            try:
                jd.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError("could not allocate an unused job id after 20 attempts")
        for sub in ("input", "logs", "output"):
            (jd / sub).mkdir(parents=True, exist_ok=True)
        steps = [ManifestStep(op=s.op, params=dict(s.params)) for s in (req.steps or [])]
        now = _now()
        manifest = Manifest(
            job_id=job_id,
            pipeline=req.pipeline,
            status="queued",
            inputs=self._ingest_inputs(jd, req.inputs),
            steps=steps,
            created_at=now,
            updated_at=now,
        )
        self.save(manifest)
        return manifest

    @staticmethod
    def _ingest_inputs(job_dir: Path, inputs: dict[str, str]) -> dict[str, str]:
        """Copy any absolute input path into the job's input/ folder.

        Clients that already hold a file somewhere on disk — the REAPER ReaScript hands us a
        rendered take, for instance — can pass its absolute path instead of having to place the
        file themselves. The manifest keeps **relative** paths either way (SPEC §6.2), so the
        job folder stays self-contained and portable to the remote runner.
        """
        resolved: dict[str, str] = {}
        for name, raw in inputs.items():
            path = Path(raw)
            if path.is_absolute() and path.is_file():
                target = job_dir / "input" / path.name
                target.parent.mkdir(parents=True, exist_ok=True)
                if path.resolve() != target.resolve():
                    shutil.copy2(path, target)
                resolved[name] = target.relative_to(job_dir).as_posix()
            else:
                resolved[name] = raw
        return resolved

    def load(self, job_id: str, _attempts: int = 8) -> Manifest:
        """Read the manifest, tolerating the atomic-write window.

        `save()` swaps the file in with os.replace(). On Windows that swap briefly makes the
        path unopenable, so a concurrent reader (an API request while the worker is saving)
        gets PermissionError. Observed as a random 500 on GET /jobs/{id} under load, not
        theoretical. Retry briefly rather than surfacing it; a genuinely missing manifest
        still raises FileNotFoundError on the first try.
        """
        path = self.manifest_path(job_id)
        for attempt in range(_attempts):
            try:
                return Manifest.model_validate_json(path.read_text("utf-8"))
            except PermissionError:
                if attempt == _attempts - 1:
                    raise
                time.sleep(0.02 * (attempt + 1))
        raise AssertionError("unreachable")

    def save(self, manifest: Manifest, _attempts: int = 10) -> None:
        """Atomic write: temp file + os.replace, so a crash never leaves a half-written
        manifest (SPEC §6.2 crash-time diagnostics).

        Retries the swap for the same reason `load()` retries the read. On Windows `os.replace`
        raises PermissionError (WinError 5) if *anything* holds the destination open — including
        an API thread reading the manifest at that instant. Only the read side was guarded at
        first, which left the worker able to die mid-job with `step: pending` and no takes;
        under load that happened often enough to fail the suite roughly one run in three.
        """
        manifest.updated_at = _now()
        path = self.manifest_path(manifest.job_id)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        for attempt in range(_attempts):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == _attempts - 1:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def allocate_take(self, job_id: str, i: int, step: ManifestStep) -> tuple[int, Path]:
        """Create and return the next take dir (1-based). Appends; never reuses a number."""
        step_dir = self.job_dir(job_id) / "output" / step_slug(i, step)
        step_dir.mkdir(parents=True, exist_ok=True)
        used = [
            int(p.name[len("take_"):])
            for p in step_dir.glob("take_*")
            if p.is_dir() and p.name[len("take_"):].isdigit()
        ]
        n = (max(used) + 1) if used else 1
        take_dir = step_dir / f"take_{n:02d}"
        take_dir.mkdir(exist_ok=False)
        return n, take_dir

    def log_path(self, job_id: str, i: int, step: ManifestStep, n: int) -> Path:
        return self.job_dir(job_id) / "logs" / f"{step_slug(i, step)}_t{n}.log"
