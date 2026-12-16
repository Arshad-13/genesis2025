"""Genesis backend package (FastAPI app in ``app.main``).

Importing anything from ``app`` first switches stdout and stderr to UTF-8 with
``errors="replace"``. Many log and print messages contain emoji, which raise
``UnicodeEncodeError`` on a Windows console or pipe that uses cp1252 (FIX_PLAN P4-8).
This runs before any submodule (some print while they import), and the streams are
reconfigured in place, so logging handlers created later or earlier both benefit.
"""
import sys


def _force_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)  # absent on some replaced streams
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # e.g. a stream that can't change encoding; keep it as it is
            pass


_force_utf8_stdio()
