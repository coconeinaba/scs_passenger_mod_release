from __future__ import annotations

from collections import defaultdict
import copy
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import uuid
import zipfile

from .assets import prepare_vehicle, validate_references
from .catalog import (legacy_vehicle_selection, records_by_vehicle_side,
                      records_for_selections, records_for_vehicle, representative_record)
from .jobs import JobError, Runner, blender_job
from .state import arm_control_for, atomic_json, fingerprint, placement, validate_project, review_signature


def unique_folder(parent, prefix):
    path = Path(parent) / (prefix + "_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6])
    path.mkdir(parents=True, exist_ok=False)
    return path


def quote(value):
    return json.dumps(str(value), ensure_ascii=False)


def write_definition(base, project, record, models, compatible_records=None):
    asset = project["asset_id"]
    compatible_records = list(compatible_records or [record])
    side = "left" if record.rhd else "right"
    relative = f"def/vehicle/truck/{record.truck}/accessory/toyseat/{asset}_{side}.sii"
    path = Path(base) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["SiiNunit", "{", f"accessory_addon_int_data : {asset}.{side}.toyseat", "{",
             " name: " + quote(project["name"]), " price: 1", " unlock: 0", " part_type: aftermarket",
             " icon: " + quote(asset)]
    for compatible in compatible_records:
        lines.append(" suitable_for[]: " + quote(compatible.interior))
    for view in ("interior", "exterior"):
        lines += [f" {view}_model: " + quote(models[view]), f" {view}_model_uk: " + quote(models[view])]
    lines += ["}", "}", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return relative


def write_manifest(base, project, game):
    Path(base, "manifest.sii").write_text("\n".join([
        "SiiNunit", "{", "mod_package : .passenger {", ' package_version: "1.0"',
        " display_name: " + quote(project["name"] + " - " + game),
        ' category[]: "interior"', ' category[]: "tuning_parts"',
        ' author: "Passenger MOD Builder"', ' icon: "mod_icon.jpg"',
        ' description_file: "description.txt"', "}", "}", ""]), encoding="utf-8")
    Path(base, "description.txt").write_text(
        project["name"] + f"\n{game} 助手席用の固定ポーズ人物。\n"
        "対応車内仕様のアクセサリ画面で助手席を選択してください。\n"
        "車内・車外表示対応。ゲーム内の確認状況はビルドレポートを参照してください。\n", encoding="utf-8")


def conversion_workspace(source, destination, runner):
    source, destination = Path(source), Path(destination)
    binary = source / "bin/win_x64/tools/resconvert.exe"
    if not binary.is_file():
        raise JobError("64bit Conversion Toolsが見つかりません。設定のパスを確認してください。")
    runner.log("専用の変換領域を準備しています")
    # Never consume existing base/extra_mount data from the user's tools.
    for name in ("bin", "rsrc"):
        if not (source / name).is_dir():
            raise JobError("Conversion Toolsに必要なフォルダがありません: " + name)
        def ignore(folder, names):
            runner.check_cancel()
            return [n for n in names if n in {"@cache", "base"} or n.endswith(".log")]
        shutil.copytree(source / name, destination / name, ignore=ignore)
    (destination / "base").mkdir()
    # Conversion Tools ships shader definitions here; copy only these tool resources.
    # User models and extra_mount.txt are deliberately not used.
    effects = source / "base/effect"
    if not (effects / "def/effect_family.sii").is_file():
        raise JobError("Conversion Toolsのbase/effect/def/effect_family.siiがありません。")
    shutil.copytree(effects, destination / "base/effect")
    database = source / "base/material/material.db"
    if database.is_file():
        (destination / "base/material").mkdir(exist_ok=True)
        shutil.copy2(database, destination / "base/material/material.db")
    return destination / "bin/win_x64/tools/resconvert.exe"


def pack_converted(base, archive_path, expected, check_cancel=lambda: None):
    check_cancel()
    report = validate_references(base, expected, check_cancel)
    archive_path = Path(archive_path)
    if archive_path.exists() or archive_path.is_symlink():
        raise JobError("出力先に同名ZIPがあります。上書きしません。")
    pending = archive_path.with_suffix(".zip.partial")
    created = False
    try:
        # 排他的に作成した一時ファイルのみ、失敗・中止時に削除する。
        with pending.open("xb") as stream:
            created = True
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for path in sorted(Path(base).rglob("*")):
                    check_cancel()
                    if path.is_file():
                        if path.suffix.lower() in {".blend", ".vrm", ".pmx", ".pim", ".pit", ".py"}:
                            raise JobError("完成MODに中間ファイルが混入しています: " + path.name)
                        info = zipfile.ZipInfo.from_file(path, path.relative_to(base).as_posix())
                        info.compress_type = zipfile.ZIP_DEFLATED
                        with path.open("rb") as source, archive.open(info, "w") as target:
                            while True:
                                check_cancel()
                                chunk = source.read(1024 * 1024)
                                if not chunk:
                                    break
                                target.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        # 全メンバーをEOFまで読み、zipfileのCRC検査を維持しつつ中止可能にする。
        try:
            with zipfile.ZipFile(pending) as archive:
                for info in archive.infolist():
                    check_cancel()
                    with archive.open(info) as source:
                        while True:
                            check_cancel()
                            if not source.read(1024 * 1024):
                                break
        except zipfile.BadZipFile as exc:
            raise JobError("ZIPの整合性検証に失敗しました。") from exc
        check_cancel()
        # 作業領域のZIPも既存ファイルを置換しない。
        if os.name == "nt":
            pending.rename(archive_path)
        else:
            os.link(pending, archive_path)
    finally:
        if created and pending.exists():
            pending.unlink()
    return report


def build_project(project, records, settings, runner):
    validate_project(project)
    selection = project.get("vehicle_selection", {})
    chosen = records_for_selections(records, project)
    if not chosen and not selection and project.get("selected"):
        selection, conflict = legacy_vehicle_selection(records, project["selected"])
        if conflict:
            raise JobError("旧プロジェクトに複数車種が含まれています。内容は保持されています。出力する1車種を選び直してください。")
        if selection:
            project["vehicle_selection"] = selection
            chosen = records_for_vehicle(records, selection)
    if not chosen:
        if selection:
            raise JobError("選択した車種が見つかりません。車種一覧を再読み込みして選び直してください。")
        raise JobError("出力する車種を選択してください。")
    project["selected"] = [record.key for record in chosen]
    vehicle_sides = records_by_vehicle_side(chosen)
    for record in [representative_record(items) for items in vehicle_sides.values() if items]:
        config = placement(project, record)
        if not config.get("confirmed") or config.get("review_signature") != review_signature(project, record):
            side = "左助手席" if record.rhd else "右助手席"
            raise JobError(f"{record.truck} / {side}: Blenderプレビューで配置を確認してから出力してください。")
    source_hash = fingerprint(project["model"], runner.check_cancel)
    atomic_json(runner.folder / "project.json", project)
    report = {"state": "running", "model_sha256": source_hash, "games": {}, "in_game_verified": False}
    grouped = defaultdict(list)
    for side_records in vehicle_sides.values():
        grouped[side_records[0].game].append(side_records)

    try:
        for game, vehicle_sides in grouped.items():
            conversion = runner.folder / game.lower() / "conversion"
            converter = conversion_workspace(settings["conversion_tools"], conversion, runner)
            base = conversion / "base"
            expected, results = [], []
            vehicle_sides.sort(key=lambda items: (
                representative_record(items).truck, "left" if representative_record(items).rhd else "right"))
            for i, compatible_records in enumerate(vehicle_sides, 1):
                record = representative_record(compatible_records)
                runner.check_cancel()
                side = "左助手席" if record.rhd else "右助手席"
                runner.log(f"{game} {i}/{len(vehicle_sides)}: {record.truck} / {side} "
                           f"({len(compatible_records)}車内仕様)")
                child = Runner(runner.folder / game.lower() / record.key, runner.log)
                child.cancel = runner.cancel
                # The co-driver seat is a Blender positioning reference. It is
                # already supplied by the game and must not be converted for
                # the character-only MOD export.
                vehicle = prepare_vehicle(record, settings, child, include_seat=False,
                                          group_records=compatible_records)
                export_project = copy.deepcopy(project)
                export_project["arm_control"] = arm_control_for(export_project, record)
                result = blender_job(settings, child, {"action": "export", "project": export_project,
                                     "vehicle": vehicle, "transform": placement(project, record), "base": str(base)})
                write_definition(base, project, record, result["models"], compatible_records)
                for model in result["models"].values():
                    if model not in expected:
                        expected.append(model)
                results.append({"vehicle": record.to_dict(), "side": side,
                                "interiors": [item.interior for item in compatible_records],
                                "versions": result["versions"],
                                "shared_from": None,
                                "in_game_verified": False})
            write_manifest(base, project, game)
            runner.log(game + ": ゲーム用形式へ変換しています")
            output = runner.run([converter, "-update", "-root", "base"], cwd=converter.parent)
            log_path = converter.parent / "mass_convert.log"
            log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else output
            if "<error>" in log_text.lower() or "[error]" in log_text.lower():
                raise JobError("Conversion Toolsでエラーが発生しました。ZIPは作成しません。\n" + log_text[-3000:])
            converted = conversion / "rsrc/base/@cache"
            if not converted.is_dir():
                raise JobError("Conversion Toolsの出力フォルダがありません。")
            archive = runner.folder / (project["asset_id"] + "_" + game.lower() + ".zip")
            stats = pack_converted(converted, archive, expected, runner.check_cancel)
            report["games"][game] = {"zip": str(archive), "zip_sha256": fingerprint(archive, runner.check_cancel),
                                     "vehicles": results, **stats}
        if fingerprint(project["model"], runner.check_cancel) != source_hash:
            raise JobError("処理中に元モデルの内容が変わりました。再実行してください。")
        runner.check_cancel()
        report["state"] = "converted"
        runner.log("MODの変換とZIP検証が完了しました。ゲーム内の表示確認は別途必要です。")
        return report
    except Exception as exc:
        report["state"] = "cancelled" if isinstance(exc, InterruptedError) else "failed"
        report["error"] = str(exc)
        raise
    finally:
        atomic_json(runner.folder / "build_report.json", report)
