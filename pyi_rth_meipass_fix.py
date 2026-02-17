"""
Runtime hook: create placeholder files in _MEIPASS to prevent FileNotFoundError.
Some code (e.g. from hooks/deps) expects app_frontend.py etc. in the bundle.
"""
import os
import sys

if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    _placeholders = (
        "app_frontend.py",
        "backend_worker.py",
        "dingtalk_command_listener.py",
    )
    for name in _placeholders:
        path = os.path.join(sys._MEIPASS, name)
        if not os.path.exists(path):
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("# placeholder\n")
            except OSError:
                pass
