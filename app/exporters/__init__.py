"""Exporters — turn a job's selected takes into something a DAW can open (SPEC §3.3).

The shared folder is the baseline and is DAW-agnostic: it must keep working with no DAW
installed, and is never removed. Anything here is an *addition* on top of those copied files.

    reaper.py   generate a .RPP project placing takes on named tracks
"""
