"""Verified per-installation tools. Partial downloads/installations are never ready."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import urllib.request
import uuid
from pathlib import Path

from .archives import TOOL_LIMITS, extract_checked as _extract_checked

from .paths import APP_DIR, RESOURCE_DIR, check_location, owned_path
from .state import atomic_json


def manifest():
    return json.loads((RESOURCE_DIR / "toolchain.lock.json").read_text(encoding="utf-8"))["tools"]


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def cancelled(check):
    if check():
        raise InterruptedError("準備を中止しました。再試行すると未完了分を取得します。")


def verified_download(tool, directory, log=lambda _: None, check=lambda: False, opener=urllib.request.urlopen):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / tool["filename"]
    part = target.with_name(target.name + ".part")
    try:
        cancelled(check)
        if target.is_file() and digest(target) == tool["sha256"]:
            return target
        target.unlink(missing_ok=True)
        request = urllib.request.Request(tool["url"], headers={"User-Agent": "PassengerModBuilder/1.1"})
        # Short read timeout bounds cancellation during a disconnected transfer.
        with opener(request, timeout=15) as response, part.open("wb") as output:
            length = int(response.headers.get("Content-Length", 0))
            received, reported = 0, -1
            hasher = hashlib.sha256()
            while True:
                cancelled(check)
                block = response.read(1024 * 1024)
                if not block:
                    break
                output.write(block)
                hasher.update(block)
                received += len(block)
                percent = int(received * 100 / length) if length else received // (10 * 1024**2)
                if percent != reported:
                    reported = percent
                    log(f"{tool['id']} を取得中: {percent}%" if length else f"{tool['id']} を取得中: {received // 1024**2} MiB")
            output.flush()
            os.fsync(output.fileno())
        cancelled(check)
        if (length and received != length) or hasher.hexdigest() != tool["sha256"]:
            raise ValueError(f"{tool['id']}: SHA-256照合に失敗しました。再試行してください。")
        part.replace(target)
        return target
    finally:
        part.unlink(missing_ok=True)


def extract_checked(archive, destination, check=lambda: False):
    return _extract_checked(archive, destination, check, TOOL_LIMITS)


def install_tool(tool, root=APP_DIR, log=lambda _: None, check=lambda: False):
    root = Path(root).resolve()
    runtime = owned_path(root / "runtime", root)
    runtime.mkdir(parents=True, exist_ok=True)
    target = owned_path(runtime / tool["target"], runtime)
    marker = runtime / (tool["id"] + ".installed.json")
    ready = False
    if marker.is_file():
        try:
            saved = json.loads(marker.read_text(encoding="utf-8"))
            if target.is_file():
                ready = saved.get("archive_sha256") == tool["sha256"] and digest(target) == tool["sha256"]
            else:
                ready = saved.get("archive_sha256") == tool["sha256"] and bool(saved.get("files")) and all(
                    (target / name).is_file() and digest(target / name) == expected
                    for name, expected in saved.get("files", {}).items())
        except (OSError, ValueError):
            pass
    if ready:
        log(f"{tool['id']} {tool['version']}: 導入済み")
        return target
    downloads = root / "work/setup_downloads"
    archive = verified_download(tool, downloads, log, check)
    stage = owned_path(root / "work" / ("install_" + uuid.uuid4().hex), root)
    old = owned_path(runtime / (".previous_" + tool["id"]), runtime)
    stage.mkdir(parents=True)
    try:
        if tool["filename"].endswith(".zip"):
            extract_checked(archive, stage, check)
            incoming = stage / tool.get("archive_root", "")
            if not all((incoming / name).is_file() for name in tool["required"]):
                raise ValueError(tool["id"] + ": 必要なファイルがZIP内にありません。")
            checks = {name: digest(incoming / name) for name in tool["required"]}
        else:
            incoming = stage / target.name
            shutil.copyfile(archive, incoming)
            checks = {".": digest(incoming)}
        cancelled(check)
        if old.exists():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.rename(old)
        try:
            incoming.rename(target)
            atomic_json(marker, {"archive_sha256": tool["sha256"], "version": tool["version"], "files": checks})
        except BaseException:
            if target.exists():
                shutil.rmtree(target) if target.is_dir() else target.unlink()
            if old.exists():
                old.rename(target)
            raise
        if old.exists():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        archive.unlink(missing_ok=True)
        log(f"{tool['id']} {tool['version']}: SHA-256照合・導入完了")
        return target
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def install_all(root=APP_DIR, log=lambda _: None, check=lambda: False):
    check_location(root, 3 * 1024**3)
    for tool in manifest():
        cancelled(check)
        install_tool(tool, root, log, check)
    downloads = Path(root) / "work/setup_downloads"
    if downloads.is_dir() and not any(downloads.iterdir()):
        downloads.rmdir()
    return tool_settings(root)


def tool_settings(root=APP_DIR):
    root = Path(root)
    return {"blender": str(root / "runtime/blender-3.6.23-windows-x64/blender.exe"),
            "addons": str(root / "runtime/addons"), "scs_addon": str(root / "runtime/addons/io_scs_tools"),
            "converter_pix": str(root / "runtime/converter_pix.exe"),
            "conversion_tools": str(root / "runtime/conversion_tools")}
