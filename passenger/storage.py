"""Bounded local persistence and publishing of finished user artifacts."""
from __future__ import annotations

import copy
import errno
import json
import os
from pathlib import Path

from .state import APP_DIR, atomic_json, fingerprint, load_project

PROJECTS = APP_DIR / "projects"
BACKUPS = APP_DIR / "backups"
WORK = APP_DIR / "work"


def save_project(project):
    """Keep one previous saved version; the project itself stays under the tool."""
    PROJECTS.mkdir(parents=True, exist_ok=True)
    BACKUPS.mkdir(parents=True, exist_ok=True)
    asset_id = str(project["asset_id"])
    if not asset_id.isascii() or not asset_id.replace("_", "").isalnum():
        raise ValueError("不正なプロジェクトIDです。")
    target = PROJECTS / (asset_id + ".json")
    if target.is_file():
        # Preserve the actual previous JSON, including retired feature data.
        previous = json.loads(target.read_text(encoding="utf-8-sig"))
        atomic_json(BACKUPS / "previous_project.json", previous)
    atomic_json(target, project)
    atomic_json(PROJECTS / "last.json", {"project": target.name})
    return target


def load_last_project():
    pointer = PROJECTS / "last.json"
    if not pointer.is_file():
        return None
    name = json.loads(pointer.read_text(encoding="utf-8-sig"))["project"]
    if Path(name).name != name or not name.endswith(".json") or name == "last.json":
        raise ValueError("前回の保存先が不正です。")
    return load_project(PROJECTS / name)


def _identity(stat):
    return stat.st_dev, stat.st_ino


def _same_entry(path, identity):
    try:
        return _identity(path.lstat()) == identity
    except FileNotFoundError:
        return False


def _remove_created(path, identity):
    # 同名が別ファイルへ差し替わっていたら、そのファイルは削除しない。
    if _same_entry(path, identity):
        path.unlink()


def copy_new(source, destination, check_cancel=lambda: None, *, created_files=None):
    """Exclusive creation prevents overwriting a manually chosen external file."""
    source, destination = Path(source), Path(destination)
    if created_files is None:
        destination.parent.mkdir(parents=True, exist_ok=True)
    identity = None
    try:
        check_cancel()
        with destination.open("xb") as output:
            identity = _identity(os.fstat(output.fileno()))
            if created_files is not None:
                # 排他的に作成できた場合だけ登録。部分書込みもロールバック対象。
                created_files[destination] = identity
            with source.open("rb") as data:
                # 大きなZIPも1MiBごとに中止を確認する。
                while True:
                    check_cancel()
                    chunk = data.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
            check_cancel()
            output.flush()
            os.fsync(output.fileno())
            check_cancel()
    except Exception:
        # 公開処理ではまとめて逆順に片付ける。単体コピーはここで片付ける。
        if created_files is None and identity is not None:
            _remove_created(destination, identity)
        raise
    return destination


def publish_build(staging, output, report, check_cancel=lambda: None):
    """外部には完成名だけを作成し、照合後に結果レポートを最後に出す。"""
    staging, output = Path(staging), Path(output)
    check_cancel()
    output.mkdir(parents=True, exist_ok=True)
    destination = output / staging.name
    # 外部の同名フォルダには一切書き込まない。
    published_report = copy.deepcopy(report)
    try:
        destination.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise FileExistsError("出力先に同名フォルダがあります。上書きしません: " + str(destination)) from exc
    directory_identity = _identity(destination.lstat())
    created = {}

    def check_directory():
        if not _same_entry(destination, directory_identity):
            raise OSError("出力先フォルダが処理中に変更されました。")

    def copy_verified(source, name, expected=None):
        check_cancel()
        check_directory()
        expected = expected or fingerprint(source, check_cancel)
        check_directory()
        copied = copy_new(source, destination / name, check_cancel, created_files=created)
        if (not _same_entry(copied, created[copied])
                or fingerprint(copied, check_cancel) != expected
                or not _same_entry(copied, created[copied])):
            raise OSError("完成ファイルのコピー照合に失敗しました: " + name)
        return expected

    try:
        for game_data in published_report["games"].values():
            source = Path(game_data["zip"])
            game_data["zip_sha256"] = copy_verified(source, source.name, game_data.get("zip_sha256"))
            game_data["zip"] = str(destination / source.name)
        copy_verified(staging / "project.json", "project.json")
        # レポートの生成/一時JSONは作業領域内のみ。外部では全成果物の
        # 照合後に完成名でレポートを排他作成する。別ドライブでも同じ手順。
        report_source = staging / "published_report.json"
        atomic_json(report_source, published_report)
        copy_verified(report_source, "build_report.json")
        check_directory()
        check_cancel()
        # レポートの書込み・照合・最終中止確認が済んだ時点で完了確定。
        # フォルダが一括で見える保証はなく、これ以降の中止は完成物を消さない。
        report.update(published_report)
        return destination
    except Exception as exc:
        # 再帰削除は禁止。今回の排他作成に成功したものだけ逆順で除去
        # （レポートを先に）。競合した他者のファイルや既存データを保護。
        cleanup_errors = []
        if _same_entry(destination, directory_identity):
            for path, identity in reversed(list(created.items())):
                try:
                    _remove_created(path, identity)
                except OSError as error:
                    cleanup_errors.append(str(error))
            try:
                destination.rmdir()
            except OSError as error:
                # 他者のファイルがあればフォルダもそのまま残す。
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                    cleanup_errors.append(str(error))
        else:
            cleanup_errors.append("出力先フォルダが変更されたため安全に片付けられません。")
        if cleanup_errors:
            raise OSError("出力を完了できません。作成物の片付けにも失敗しました: "
                          + "; ".join(cleanup_errors)) from exc
        raise
