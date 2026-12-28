"""Start external programs without inheriting the frozen app's DLL search path."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

_launch_lock = threading.RLock()


def clean_environment(env=None):
    env = dict(os.environ if env is None else env)
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        root = Path(bundle).resolve()
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                      if p and not Path(p).resolve().is_relative_to(root))
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
    if "LD_LIBRARY_PATH_ORIG" in env:
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    elif bundle:
        env.pop("LD_LIBRARY_PATH", None)
    return env


def external_popen(args, **kwargs):
    kwargs["env"] = clean_environment(kwargs.get("env"))
    # SetDllDirectory is process-global. Restore it immediately after CreateProcess
    # so later Tk/extension imports in our app still find bundled dependencies.
    with _launch_lock:
        frozen_windows = os.name == "nt" and getattr(sys, "frozen", False)
        if frozen_windows:
            import ctypes
            setter = ctypes.windll.kernel32.SetDllDirectoryW
            setter.argtypes = [ctypes.c_wchar_p]
            setter.restype = ctypes.c_int
            if not setter(None):
                raise ctypes.WinError()
        try:
            return subprocess.Popen(args, **kwargs)
        finally:
            if frozen_windows and not setter(str(sys._MEIPASS)):
                raise ctypes.WinError()
