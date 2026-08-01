"""Adapters — one per tool. Operations map to adapters many-to-one (SPEC §5).

An adapter's ONLY job is to build a command spec and map file paths (SPEC §3.1);
no audio processing logic, and no branch on local-vs-remote execution (SPEC §7).

    base.py        Adapter interface                                  (Stage 2)
    acestep.py     ACE-Step 1.5 — serves ops: stemgen, arrange        (Stage 3)
    rvc.py         RVC — serves op: voice (timbre only, SPEC §8.3)     (Stage 3)
    demucs.py      Demucs — serves op: separate (3rd-party only)       (Stage 3)
    basicpitch.py  basic-pitch — serves op: transcribe                (Stage 3)
    matchering.py  matchering — serves op: master                     (Stage 3)
    video.py       ffmpeg — serves ops: visualize(_long), bed         (Stage 3)
"""
