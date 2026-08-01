"""Providers — remote compute lifecycle (Stage 8).

    vastai.py   search by filters, provision, wait for SSH, destroy.
                Destruction runs in a `finally` block plus a watchdog timeout —
                an instance must never outlive the orchestrator process (SPEC §8).
"""
