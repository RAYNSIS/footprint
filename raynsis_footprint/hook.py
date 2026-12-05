"""SessionStart hook launcher. Runs from a plain clone (no pip install needed) and can never break a session."""
import os
import sys

try:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from raynsis_footprint import core

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    core.gate(core.home_dir())
except Exception:
    pass
sys.exit(0)
