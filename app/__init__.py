"""Studio Orchestrator — orchestrator package.

The orchestrator NEVER imports an ML tool (SPEC §3.1); it drives them as
subprocesses through the adapters + runners below. Modules (created as each stage
implements them, per SPEC §4):

    main.py       FastAPI app, thin                         (Stage 2)
    jobs.py       queue, state machine, single worker       (Stage 2)
    workspace.py  job folders, manifest, takes              (Stage 2)
    schemas.py    pydantic contracts (SPEC §6)              (Stage 2)
    runners/      Runner interface, local, remote           (Stage 2 / 8)
    providers/    vast.ai instance lifecycle               (Stage 8)
    adapters/     one command-builder per tool             (Stage 2 stubs / 3 real)
"""
