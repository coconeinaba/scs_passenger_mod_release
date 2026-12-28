"""Current official def cache, extracted with ConverterPIX into this installation."""
from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from pathlib import Path

from .paths import APP_DIR, check_location, owned_path
from .state import atomic_json


def game_archives(game_folder):
    folder = Path(game_folder)
    if not (folder / "base.scs").is_file() or not (folder / "def.scs").is_file():
        raise ValueError("ゲーム本体のフォルダを選択してください。base.scs と def.scs が必要です。")
    archives = [folder / name for name in ("base.scs", "base_share.scs", "base_vehicle.scs",
                                         "base_cfg.scs", "core.scs", "def.scs")]
    return [p for p in archives if p.is_file()] + sorted(folder.glob("dlc_*.scs"))


def game_fingerprint(archives):
    rows = [(str(p.resolve()), p.stat().st_size, p.stat().st_mtime_ns) for p in archives]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def prepare_game(game, game_folder, converter, runner, root=APP_DIR, force=False):
    if game not in {"ETS2", "ATS"}:
        raise ValueError("不明なゲームです。")
    root = Path(root).resolve()
    archives = game_archives(game_folder)
    binary = Path(converter)
    if not binary.is_file():
        raise ValueError("先にConverterPIXを準備してください。")
    parent = owned_path(root / "work/game_defs" / game.lower(), root)
    parent.mkdir(parents=True, exist_ok=True)
    current = parent / "current"
    identity = game_fingerprint(archives)
    marker = current / "cache.json"
    if not force and marker.is_file() and (current / "def/vehicle/truck").is_dir():
        try:
            if json.loads(marker.read_text(encoding="utf-8")).get("fingerprint") == identity:
                runner.log(game + ": 現行の車種データを使用します。")
                return current
        except (ValueError, OSError):
            pass
    check_location(root, 512 * 1024**2)
    stage = owned_path(parent / ("preparing_" + uuid.uuid4().hex), root)
    previous = owned_path(parent / "previous", root)
    stage.mkdir()
    try:
        runner.log(game + ": ゲーム本体・公式DLCからdefを準備しています。")
        args = [binary]
        for archive in archives:
            args += ["-b", archive]
        runner.run(args + ["-e", stage, "--extract-directory", "/def"], cwd=runner.folder, timeout=1800)
        runner.check_cancel()
        if not any((stage / "def/vehicle/truck").glob("*/interior/*.sii")):
            raise ValueError(game + ": 車内のdefを取得できませんでした。ゲームファイルを確認してください。")
        atomic_json(stage / "cache.json", {"schema": 1, "game": game, "fingerprint": identity,
                                          "packages": [p.name for p in archives]})
        if previous.exists():
            shutil.rmtree(owned_path(previous, root))
        if current.exists():
            current.rename(previous)
        try:
            stage.rename(current)
        except OSError:
            if previous.exists():
                previous.rename(current)
            raise
        if previous.exists():
            shutil.rmtree(owned_path(previous, root))
        runner.log(game + ": 車種データの準備が完了しました。")
        return current
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def definitions_for(game, settings, runner, root=APP_DIR, force=False):
    game_folder = settings.get(game.lower() + "_game", "")
    if game_folder:
        return prepare_game(game, game_folder, settings.get("converter_pix", ""), runner, root, force)
    folder = settings.get(game.lower() + "_defs", "")
    if folder and (Path(folder) / "def/vehicle/truck").is_dir():
        return Path(folder)
    return None


def clear_game_cache(root=APP_DIR):
    path = owned_path(Path(root) / "work/game_defs", root)
    if path.exists():
        shutil.rmtree(path)


def storage_sizes(root=APP_DIR):
    root = Path(root).resolve()
    result = {}
    for name in ("runtime", "work/game_defs", "work", "projects", "backups", "logs", "outputs"):
        size = 0
        directory = root / name
        if directory.is_dir():
            for path in directory.rglob("*"):
                if path.is_file() and path.resolve().is_relative_to(root):
                    size += path.stat().st_size
        result[name] = size
    result["work"] -= result["work/game_defs"]
    return result
