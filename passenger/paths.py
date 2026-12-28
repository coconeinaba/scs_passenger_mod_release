"""Portable writable paths and separately bundled read-only resources."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path


def application_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # Blender runs real source files under _internal/scripts. The launcher
    # explicitly supplies its writable root instead of Blender's executable.
    source = Path(__file__).resolve().parent.parent
    if source.name == "scripts" and os.environ.get("PASSENGER_APP_DIR"):
        return Path(os.environ["PASSENGER_APP_DIR"]).resolve()
    return source


APP_DIR = application_root()
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR)).resolve()
SCRIPT_DIR = RESOURCE_DIR / "scripts" if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def check_location(root=APP_DIR, minimum_free=0):
    """Probe the chosen folder itself, without falling back to another drive."""
    root = Path(root).resolve()
    try:
        with tempfile.TemporaryFile(dir=root):
            pass
        free = shutil.disk_usage(root).free
    except OSError as exc:
        raise OSError("この配置先には書き込めません。ZIPを、書込可能な別のフォルダに展開してください。\n" + str(root)) from exc
    if free < minimum_free:
        raise OSError(f"配置先の空き容量が不足しています。必要 {minimum_free / 1024**3:.1f} GiB / 空き {free / 1024**3:.1f} GiB。\n{root}")
    return free


def owned_path(path, root=APP_DIR):
    path, root = Path(path).resolve(), Path(root).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError("ツールの保存領域外は変更できません: " + str(path))
    return path
