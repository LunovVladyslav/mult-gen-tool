"""Queue, single worker, and the job state machine (SPEC §6.4, §7).

Exactly one worker thread drains a FIFO queue, so steps run strictly sequentially — no
concurrency, ever (SPEC §7: at 8 GB, concurrency OOMs instead of speeding up). Work items
are whole jobs or single-step reruns; both go through the same worker so a rerun can never
run alongside a job.

The manifest on disk is the source of truth. Every mutation is load -> modify -> save under
a lock, and the manifest is saved after every step (SPEC §6.2). The long-running subprocess
runs *outside* the lock so API reads are never blocked.
"""
from __future__ import annotations

import queue
import secrets
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

from .adapters.base import StepContext, get_adapter
from .analysis import AUDIO_SUFFIXES, analyze, bpm_drift_pct, octave_factor, primary_audio
from .config import conda_exe, timeout_for
from .runners.base import Runner
from .schemas import JobRequest, Manifest, Take
from .workspace import Workspace, step_slug

EMPTY_OUTPUT_EXIT = 125  # tool exited 0 but produced none of its expected outputs


class JobManager:
    def __init__(self, workspace: Workspace, runner: Runner, cfg: dict):
        self.ws = workspace
        self.runner = runner
        self.cfg = cfg
        self._queue: "queue.Queue[tuple]" = queue.Queue()
        self._lock = threading.Lock()            # guards manifest read-modify-write
        self._subs: list["queue.Queue[dict]"] = []
        self._subs_lock = threading.Lock()
        # What the single worker is chewing on right now. A take is only appended to the
        # manifest once its run *finishes*, so during a generation the manifest says
        # `status: running` and nothing else — no take, no log path. That is precisely the
        # window a monitor exists to cover, so the running step is tracked in memory.
        self._current: dict | None = None
        self._worker = threading.Thread(target=self._run_worker, name="worker", daemon=True)
        self._worker.start()

    # --- public API ----------------------------------------------------------
    def submit(self, req: JobRequest) -> Manifest:
        manifest = self.ws.create_job(req)
        self._emit({"type": "job", "job_id": manifest.job_id, "status": "queued"})
        self._queue.put(("job", manifest.job_id))
        return manifest

    def rerun(self, job_id: str, step_index: int) -> None:
        manifest = self.ws.load(job_id)  # raises FileNotFoundError if unknown
        if not 0 <= step_index < len(manifest.steps):
            raise IndexError(f"step {step_index} out of range")
        self._queue.put(("rerun", job_id, step_index))

    def set_selected_take(self, job_id: str, step_index: int, n: int) -> Manifest:
        with self._lock:
            manifest = self.ws.load(job_id)
            step = manifest.steps[step_index]
            if not any(t.n == n for t in step.takes):
                raise ValueError(f"take {n} does not exist for step {step_index}")
            step.selected_take = n
            self.ws.save(manifest)
        self._emit({"type": "step", "job_id": job_id, "step": step_index, "selected_take": n})
        return manifest

    def artifacts(self, job_id: str) -> list[dict]:
        manifest = self.ws.load(job_id)
        out: list[dict] = []
        for i, step in enumerate(manifest.steps):
            sel = self._selected(step)
            if sel is None:
                continue
            for rel in sel.outputs:
                out.append({"step": i, "op": step.op, "take": sel.n, "path": rel})
        return out

    def export(self, job_id: str, dest: Path, all_takes: bool = False) -> dict:
        """Copy each step's selected-take outputs to the DAW exchange folder (SPEC §6.3).

        Copying is the DAW-agnostic baseline and always happens. Generating a REAPER project
        on top is optional and must never be able to break the copy (SPEC §3.3), so it runs
        after the files are safely in place and its failure is reported, not raised.
        """
        manifest = self.ws.load(job_id)
        job_dir = self.ws.job_dir(job_id)
        dest.mkdir(parents=True, exist_ok=True)
        copied: list[Path] = []
        selected_only: list[Path] = []
        for i, step in enumerate(manifest.steps):
            sel = self._selected(step)
            if sel is None:
                continue
            # `all_takes` is what makes auditioning variants possible: the client needs a path to
            # every candidate, not just the one currently selected.
            takes = step.takes if all_takes else [sel]
            for take in takes:
                for rel in take.outputs:
                    src = job_dir / rel
                    if not src.exists():
                        continue
                    prefix = f"{step_slug(i, step)}"
                    name = (f"{prefix}__take_{take.n:02d}__{Path(rel).name}"
                            if all_takes and len(step.takes) > 1
                            else f"{prefix}__{Path(rel).name}")
                    target = dest / name
                    shutil.copy2(src, target)
                    copied.append(target)
                    if take.n == sel.n:
                        selected_only.append(target)

        result: dict = {"copied": [str(p) for p in copied], "project": None, "project_error": None}
        daw = self.cfg.get("daw", {})
        if daw.get("write_rpp") and selected_only:
            from .exporters.reaper import write_rpp

            try:
                bpm = next(
                    (t.bpm_measured for s in manifest.steps for t in s.takes if t.bpm_measured),
                    None,
                )
                # The project always shows the SELECTED takes. Putting every variant on the
                # timeline would stack them at the same position and read as a mistake; variants
                # are for auditioning, and REAPER's own take switcher is where that belongs.
                project = write_rpp(selected_only,
                                    dest / daw.get("project_name", "session.rpp"), bpm=bpm)
                result["project"] = str(project)
            except Exception as exc:  # noqa: BLE001 — the copied files are the deliverable
                result["project_error"] = f"{type(exc).__name__}: {exc}"
        return result

    # --- SSE fan-out ---------------------------------------------------------
    def subscribe(self) -> "queue.Queue[dict]":
        q: "queue.Queue[dict]" = queue.Queue(maxsize=1000)
        with self._subs_lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: "queue.Queue[dict]") -> None:
        with self._subs_lock:
            if q in self._subs:
                self._subs.remove(q)

    def _emit(self, event: dict) -> None:
        with self._subs_lock:
            for q in list(self._subs):
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    # --- worker --------------------------------------------------------------
    def _run_worker(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item[0] == "job":
                    self._process_job(item[1])
                elif item[0] == "rerun":
                    self._do_rerun(item[1], item[2])
            except Exception as exc:  # noqa: BLE001 — never let the worker die
                self._fail(item[1] if len(item) > 1 else "?", exc)
            finally:
                # A step that raised never reaches its own clear, and a monitor showing a
                # phantom "running" forever is worse than showing nothing.
                self._current = None
                self._queue.task_done()

    def _process_job(self, job_id: str) -> None:
        with self._lock:
            manifest = self.ws.load(job_id)
            manifest.status = "running"
            self.ws.save(manifest)
        self._emit({"type": "job", "job_id": job_id, "status": "running"})

        for i in range(len(manifest.steps)):
            # `variants: N` runs the step N times, each with its own seed, so the user gets
            # several options to audition rather than one roll of the dice. Each run appends a
            # take (SPEC §6.3) — the same mechanism as rerun, just requested up front. §6.3
            # already expects generative steps to be run 5-10 times per track.
            variants = max(1, int(manifest.steps[i].params.get("variants", 1) or 1))
            for v in range(variants):
                code = self._execute_step(job_id, i, variant=v)
                if code != 0:
                    # One bad variant should not discard the good ones already produced.
                    if variants > 1 and v > 0:
                        continue
                    self._set_job_status(job_id, "failed")
                    return
        self._set_job_status(job_id, "done")

    def _do_rerun(self, job_id: str, step_index: int) -> None:
        self._execute_step(job_id, step_index)
        with self._lock:
            manifest = self.ws.load(job_id)
            if any(s.status == "failed" for s in manifest.steps):
                status = "failed"
            elif all(s.status == "done" for s in manifest.steps):
                status = "done"
            else:
                status = manifest.status
            manifest.status = status
            self.ws.save(manifest)
        self._emit({"type": "job", "job_id": job_id, "status": status})

    def _execute_step(self, job_id: str, i: int, variant: int = 0) -> int:
        with self._lock:
            manifest = self.ws.load(job_id)
            step = manifest.steps[i]
            step.status = "running"
            self.ws.save(manifest)
        self._emit({"type": "step", "job_id": job_id, "step": i, "status": "running"})

        n, take_dir = self.ws.allocate_take(job_id, i, step)
        log_file = self.ws.log_path(job_id, i, step, n)
        job_dir = self.ws.job_dir(job_id)
        inputs = self._resolve_inputs(manifest, i)
        self._current = {
            "job_id": job_id, "step": i, "op": step.op, "take": n, "variant": variant,
            "started_at": time.time(),
            "log": log_file.relative_to(job_dir).as_posix(),
        }

        # The orchestrator owns the seed: it is written into the tool's config AND into the take,
        # so the recorded value genuinely reproduces the run (SPEC §6.2). Previously a fresh
        # random number was stored after the fact, which never matched what the tool used.
        params = self._inherit_from_upstream(manifest, i, dict(step.params))
        seed = params.get("seed")
        if seed is None:
            seed = secrets.randbelow(2**31)
        elif variant:
            # A pinned seed with several variants would produce the same audio N times, which is
            # the opposite of what variants are for. Offset it deterministically instead, so the
            # set stays reproducible from the one seed the user gave.
            seed = (int(seed) + variant) % (2**31)
        params["seed"] = seed

        ctx = StepContext(
            op=step.op,
            params=params,
            job_dir=job_dir,
            take_dir=take_dir,
            inputs=inputs,
            log_file=log_file,
            timeout_sec=timeout_for(self.cfg, step.op),
        )
        adapter = get_adapter(step.op)
        spec = adapter.build(ctx)
        result = self.runner.execute(spec, list(inputs.values()), log_file)
        code, outputs = result.exit_code, result.output_files

        # Let the adapter reconcile the tool's filenames with the SPEC §5 contract, then re-scan
        # so the take records the final names.
        if code == 0 and hasattr(adapter, "finalize"):
            try:
                adapter.finalize(ctx, outputs)
                outputs = sorted(p for p in take_dir.rglob("*") if p.is_file())
            except Exception as exc:  # noqa: BLE001 — renaming must not lose a good take
                with log_file.open("a", encoding="utf-8", errors="replace") as log:
                    log.write(f"\n[runner] finalize failed ({type(exc).__name__}: {exc}); "
                              "keeping the tool's own filenames.\n")

        # A zero exit code is not proof of success: some tools swallow their own exceptions
        # and still exit 0 (basic-pitch 0.4.0 does exactly that). If the adapter declared what
        # a successful run must produce, enforce it.
        if code == 0 and spec.expect_outputs:
            produced = list(take_dir.rglob(spec.expect_outputs))
            if not produced:
                code = EMPTY_OUTPUT_EXIT
                with log_file.open("a", encoding="utf-8", errors="replace") as log:
                    log.write(
                        f"\n[runner] tool exited 0 but produced no {spec.expect_outputs} "
                        f"in {take_dir.name} — treating the step as FAILED.\n"
                    )

        # SPEC §6.2 fields that only exist once audio does. Never fatal: a measured-less take is
        # still a usable take, so failures are logged and the fields stay None.
        measured: dict = {}
        if code == 0:
            audio = primary_audio(outputs)
            if audio is not None:
                measured = analyze(audio, self.cfg, conda_exe(self.cfg))
                notes = measured.get("errors") or []
                drift = bpm_drift_pct(measured.get("bpm_measured"), ctx.params.get("bpm"))
                fold = octave_factor(measured.get("bpm_measured"), ctx.params.get("bpm"))
                if fold not in (None, 1.0):
                    # Never let a folded reading pass as a direct one.
                    notes.append(
                        f"tempo read at x{fold:g} of the target "
                        f"({measured.get('bpm_measured')} vs {ctx.params.get('bpm')}); "
                        "drift measured against that octave"
                    )
                threshold = self.cfg.get("analysis", {}).get("bpm_drift_pct_threshold")
                if drift is not None and threshold and drift > threshold:
                    # §6.2: over the threshold the take cannot be used for MIDI replacement.
                    notes.append(
                        f"BPM DRIFT {drift}% exceeds the {threshold}% threshold "
                        f"(asked {ctx.params.get('bpm')}, measured {measured.get('bpm_measured')}) "
                        "— unusable for MIDI replacement (SPEC 6.2)"
                    )
                if notes:
                    with log_file.open("a", encoding="utf-8", errors="replace") as log:
                        for note in notes:
                            log.write(f"[analysis] {note}\n")
                measured["bpm_drift"] = drift

        take = Take(
            n=n,
            # POSIX separators: the manifest is consumed by the SPA and the remote runner,
            # so paths stay platform-neutral (SPEC §6.2).
            outputs=[p.relative_to(job_dir).as_posix() for p in outputs],
            seed=seed,  # the seed actually handed to the tool, not a post-hoc guess
            exit_code=code,
            log=log_file.relative_to(job_dir).as_posix(),
            vram_peak_mb=result.vram_peak_mb,  # SPEC §6.2 — the 8 GB diagnostic
            host=result.host,
            cost_usd=result.cost_usd,
            duration_sec=measured.get("duration_sec"),
            bpm_measured=measured.get("bpm_measured"),
            bpm_drift=measured.get("bpm_drift"),
            key=measured.get("key"),
        )
        with self._lock:
            manifest = self.ws.load(job_id)
            step = manifest.steps[i]
            step.takes.append(take)
            step.selected_take = n  # newest take selected by default (SPEC §6.3)
            step.status = "done" if code == 0 else "failed"
            self.ws.save(manifest)
        self._current = None
        self._emit({"type": "step", "job_id": job_id, "step": i, "status": step.status, "take": n})
        return code

    # --- helpers -------------------------------------------------------------
    def _resolve_inputs(self, manifest: Manifest, i: int) -> dict[str, Path]:
        job_dir = self.ws.job_dir(manifest.job_id)
        inputs: dict[str, Path] = {name: job_dir / rel for name, rel in manifest.inputs.items()}
        # `input_key` picks which of the job's inputs this step consumes, so a preset can fan a
        # single op across several inputs (parts_to_midi transcribes one stem per step).
        key = manifest.steps[i].params.get("input_key")
        if key:
            if key not in inputs:
                raise RuntimeError(
                    f"step {i} wants input {key!r}; the job has {sorted(inputs)}")
            inputs["source"] = inputs[key]

        src = manifest.steps[i].params.get("source_step")
        if src is not None:
            upstream = manifest.steps[src]
            sel = self._selected(upstream)
            if sel is None or not sel.outputs:
                raise RuntimeError(f"step {i} needs source_step {src}, which has no selected output")
            # Take the upstream *audio*, not simply its first output. Outputs are sorted, and a
            # step often writes non-audio alongside the take — an ACE-Step step leads with
            # `acestep_config.toml`, which would have been handed to `transcribe` as its audio.
            chosen = next(
                (o for o in sel.outputs if Path(o).suffix.lower() in AUDIO_SUFFIXES),
                sel.outputs[0],
            )
            inputs["source"] = job_dir / chosen
        return inputs

    @staticmethod
    def _inherit_from_upstream(manifest: Manifest, i: int, params: dict) -> dict:
        """A chained step inherits the tempo it was generated against.

        `transcribe` has to stamp the real bpm onto its MIDI or the notes drift off the bar grid
        (basic-pitch hardcodes 120). The step that *knows* the tempo is the generator upstream,
        and asking the caller to repeat it in both steps invites them to disagree. An explicit
        value on the step still wins.
        """
        src = params.get("source_step")
        if src is None or "bpm" in params:
            return params
        upstream_bpm = manifest.steps[src].params.get("bpm")
        if upstream_bpm:
            params = dict(params, bpm=upstream_bpm)
        return params

    @staticmethod
    def _selected(step) -> Optional[Take]:
        if step.selected_take is None:
            return None
        return next((t for t in step.takes if t.n == step.selected_take), None)

    def _set_job_status(self, job_id: str, status: str) -> None:
        with self._lock:
            manifest = self.ws.load(job_id)
            manifest.status = status  # type: ignore[assignment]
            self.ws.save(manifest)
        self._emit({"type": "job", "job_id": job_id, "status": status})

    def _fail(self, job_id: str, exc: Exception) -> None:
        """Record *why* a job died where someone will find it.

        An SSE event reaches whoever happened to be listening and is then gone. SPEC §6.2 makes
        crash-time diagnostics the whole point of the workspace, so the traceback goes to
        logs/job.log on disk — a failure that leaves no trace is the one you cannot fix.
        """
        try:
            log = self.ws.job_dir(job_id) / "logs" / "job.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8", errors="replace") as fh:
                fh.write(f"\n[worker] job failed: {type(exc).__name__}: {exc}\n")
                fh.write(traceback.format_exc())
        except Exception:  # noqa: BLE001 — never let logging mask the original failure
            pass
        try:
            self._set_job_status(job_id, "failed")
            self._emit({"type": "job", "job_id": job_id, "status": "failed", "error": str(exc)})
        except Exception:  # noqa: BLE001
            pass
