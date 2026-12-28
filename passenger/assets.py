from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .catalog import VirtualFiles, cabin_models, codriver_seat_model
from .jobs import JobError
from .state import atomic_json


def repair_preview_tobjs(folder, check_cancel=None):
    """Expand compact cube maps for the Blender Tools TOBJ reader."""
    check_cancel = check_cancel or (lambda: None)
    repaired = 0
    for index, path in enumerate(Path(folder).rglob("*.tobj")):
        if index % 32 == 0:
            check_cancel()
        try:
            text = path.read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            continue
        lines = text.splitlines()
        if not lines or lines[0].strip().lower() != "map cube":
            continue
        addr = next((i for i, line in enumerate(lines[1:], 1)
                     if line.strip().lower() == "addr"), None)
        if addr is None:
            continue
        textures = [line for line in lines[1:addr] if line.strip()]
        if len(textures) != 1:
            continue
        # ConverterPIX emits one DDS for all faces. Blender Tools expects six
        # paths and otherwise mistakes the following ``addr`` token for one.
        lines[1:addr] = textures * 6
        path.write_text("\n".join(lines) + "\n", encoding="ascii")
        repaired += 1
    return repaired


def model_mounts(record, settings, check_cancel=None):
    """Base dependencies first, official vehicle DLC second, supplied sources last."""
    check_cancel = check_cancel or (lambda: None)
    game = Path(settings.get(record.game.lower() + "_game", ""))
    mounts = []
    for name in ("base.scs", "base_share.scs", "base_vehicle.scs", "base_cfg.scs", "core.scs", "def.scs"):
        check_cancel()
        if (game / name).is_file():
            mounts.append(game / name)
    # Only mount official packages; never read the user's mod folder.
    if game.is_dir():
        dlcs = []
        for path in game.glob("dlc_*.scs"):
            check_cancel()
            dlcs.append(path)
        mounts.extend(sorted(dlcs))
    # For a registered .scs, pass the original archive to ConverterPIX.  Def
    # parsing uses an isolated extraction cache, which is not the MOD source.
    for path in (record.converter_mounts or record.mounts):
        check_cancel()
        mounts.append(Path(path))
    return mounts


def prepare_vehicle(record, settings, runner, include_seat=True, group_records=None):
    runner.check_cancel()
    runner.log(f"車両データを準備しています: {record.game} / {record.truck}")
    converter = Path(settings.get("converter_pix", ""))
    vfs = VirtualFiles(record.mounts, runner.check_cancel)
    cache = runner.folder / "vehicle"
    cache.mkdir(exist_ok=True)
    runner.check_cancel()
    mounts = model_mounts(record, settings, runner.check_cancel)
    runner.log(f"車両モデル候補を確認しています: {len(mounts)}個のパッケージ")
    converted = {}

    def convert(model):
        runner.check_cancel()
        if not model:
            return ""
        middle = str(Path(model).with_suffix(".pim")).replace("\\", "/")
        found = vfs.resolve(middle)
        if found:
            return str(found)
        if model in converted:
            return converted[model]
        if not converter.is_file():
            raise JobError("車両の中間形式がありません。ConverterPIXのパスを設定してください。")
        args = [converter]
        for root in mounts:
            runner.check_cancel()
            args += ["-b", root]
        args += ["-e", cache, "--output-material-format147", "-m", str(Path(model).with_suffix("")).replace("\\", "/")]
        runner.log("車両モデルを変換しています: " + model)
        runner.run(args, timeout=600)
        runner.check_cancel()
        repaired = repair_preview_tobjs(cache, runner.check_cancel)
        if repaired:
            runner.log(f"Blenderプレビュー用TOBJを補正しました: {repaired}件")
        output = cache / middle.lstrip("/")
        if not output.is_file():
            raise JobError("車両モデルを変換できませんでした。ゲームのインストール先とバージョンを確認してください。\n" + model)
        converted[model] = str(output)
        return str(output)

    interior = convert(record.model)
    exterior = convert(record.exterior)
    def project_base(pim, model):
        runner.check_cancel()
        path = Path(pim).resolve()
        for _ in model.replace("\\", "/").strip("/").split("/"):
            path = path.parent
        return str(path)
    group_records = list(group_records or [record])
    cabin_list, cabin_seen = [], set()
    for grouped_record in group_records:
        runner.check_cancel()
        runner.log(f"キャビン定義を確認しています: {grouped_record.truck}")
        for cabin in cabin_models(grouped_record, runner.check_cancel):
            identity = (cabin["unit"], cabin["model"], cabin["variant"], cabin["look"])
            if identity in cabin_seen:
                continue
            cabin_seen.add(identity)
            runner.check_cancel()
            pim = convert(cabin["model"])
            cabin_list.append({**cabin, "pim": pim,
                               "project_base": project_base(pim, cabin["model"])})
    interiors, interior_seen = [], set()
    exteriors, exterior_seen = [], set()
    for grouped_record in group_records:
        runner.check_cancel()
        identity = (grouped_record.model, grouped_record.variant, grouped_record.look)
        if identity not in interior_seen:
            interior_seen.add(identity)
            pim = convert(grouped_record.model)
            interiors.append({"label": grouped_record.label, "interior": grouped_record.interior,
                              "pim": pim, "variant": grouped_record.variant,
                              "look": grouped_record.look,
                              "project_base": project_base(pim, grouped_record.model)})
        if grouped_record.exterior:
            identity = (grouped_record.exterior, grouped_record.ext_variant, grouped_record.ext_look)
            if identity not in exterior_seen:
                exterior_seen.add(identity)
                pim = convert(grouped_record.exterior)
                exteriors.append({"label": grouped_record.label, "interior": grouped_record.interior,
                                  "pim": pim, "variant": grouped_record.ext_variant,
                                  "look": grouped_record.ext_look,
                                  "project_base": project_base(pim, grouped_record.exterior)})
    runner.check_cancel()
    seat = codriver_seat_model(record, runner.check_cancel) if include_seat else None
    if seat:
        runner.check_cancel()
        seat_pim = convert(seat["model"])
        seat = {**seat, "pim": seat_pim,
                "project_base": project_base(seat_pim, seat["model"])}
    info = {"record": record.to_dict(), "interior_pim": interior, "exterior_pim": exterior,
            "cabins": cabin_list, "interiors": interiors, "exteriors": exteriors,
            "seat": seat, "project_base": str(cache),
            "interior_base": project_base(interior, record.model),
            "exterior_base": project_base(exterior, record.exterior) if exterior else str(cache)}
    runner.check_cancel()
    atomic_json(runner.folder / "vehicle.json", info)
    return info


def validate_references(base, expected_models, check_cancel=lambda: None):
    """Check the converted dependency closure, including binary PMD and TOBJ paths."""
    base = Path(base).resolve()
    missing = set()
    for model in expected_models:
        check_cancel()
        for suffix in (".pmd", ".pmg"):
            path = base / str(Path(model).with_suffix(suffix)).replace("\\", "/").lstrip("/")
            if not path.is_file() or not path.stat().st_size:
                missing.add(str(path.relative_to(base)))
    count = 0
    for path in base.rglob("*"):
        check_cancel()
        if not path.is_file():
            continue
        count += 1
        if path.suffix.lower() in {".pmd", ".tobj"}:
            # SCS binary descriptors hold NUL-terminated UTF-8/ASCII resource paths.
            text = path.read_bytes().decode("latin-1")
            refs = re.findall(r'/[a-zA-Z0-9_./-]+\.(?:mat|tobj|dds|pmd|pmg)', text)
        elif path.suffix.lower() in {".sii", ".sui", ".mat"}:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            refs = re.findall(r'"([^"\n]+\.(?:pmd|pmg|mat|tobj|dds|txt|jpg))"', text)
        else:
            continue
        for ref in refs:
            target = (base / ref.lstrip("/")) if ref.startswith("/") else path.parent / ref
            target = target.resolve()
            if not target.is_relative_to(base) or not target.is_file():
                missing.add(f"{path.relative_to(base)} -> {ref}")
    check_cancel()
    if missing:
        raise JobError("出力に参照先の不足があります。ZIPは作成しません。\n" + "\n".join(sorted(missing)[:30]))
    return {"files": count, "missing": []}
