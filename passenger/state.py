from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

from .paths import APP_DIR
DEFAULTS = {
    "ets2_defs": str(APP_DIR / "work/game_defs/ets2/current"),
    "ats_defs": str(APP_DIR / "work/game_defs/ats/current"),
    "ets2_game": "", "ats_game": "",
    "blender": str(APP_DIR / "runtime/blender-3.6.23-windows-x64/blender.exe"),
    "addons": str(APP_DIR / "runtime/addons"),
    "scs_addon": str(APP_DIR / "runtime/addons/io_scs_tools"),
    "conversion_tools": str(APP_DIR / "runtime/conversion_tools"),
    "converter_pix": str(APP_DIR / "runtime/converter_pix.exe"),
    "output": str(APP_DIR / "outputs"),
    "work": str(APP_DIR / "work"),
    "vehicle_mod_sources": [],
    "setup_complete": False,
}
BONES = {
    "hips": "腰", "spine": "背骨", "chest": "胸（任意）", "head": "頭",
    "leftUpperLeg": "左太もも", "leftLowerLeg": "左膝", "leftFoot": "左足首",
    "rightUpperLeg": "右太もも", "rightLowerLeg": "右膝", "rightFoot": "右足首",
    "leftUpperArm": "左上腕", "leftLowerArm": "左肘", "leftHand": "左手首",
    "rightUpperArm": "右上腕", "rightLowerArm": "右肘", "rightHand": "右手首",
}
# 人物の骨の長さから着座姿勢を作り、この値はそこからの微調整角度として使う。
POSE_DEFAULTS = {"back": 0.0, "hip": 0.0, "knee": 0.0, "arm": 0.0, "elbow": 0.0}
POSE_MODE_DEFAULT = "adaptive_lap"
POSE_MODE_LEGACY = "legacy_angles"
ARM_CONTROL_TARGETS = "target_handles"
ARM_CONTROL_LEGACY = "legacy_angles"
PROJECT_SCHEMA_VERSION = 13
BONE_ADJUSTMENT_LEGACY = "legacy_local_matrix"
BONE_ADJUSTMENT_DELTA = "pose_channel_delta"
LEGACY_CLOTHING_WARNING = "旧衣服補正は適用されません。ボーンで再調整してください。"
# 手首位置は正規化後の人物座標（X=左右、Y=前後、Z=上下）のcm補正。
WRIST_OFFSET_DEFAULTS = {f"{side}_{axis}": 0.0 for side in ("left", "right") for axis in "xyz"}
WRIST_ROTATION_DEFAULTS = {"bend_deg": 0.0, "side_deg": 0.0, "twist_deg": 0.0}
FINGER_NAMES = ("thumb", "index", "middle", "ring", "little")
FINGER_JOINTS = ("base", "middle", "tip")
FINGER_ANGLE_DEFAULTS = {"bend_deg": 0.0, "spread_deg": 0.0, "twist_deg": 0.0}
FINGER_LIMITS = {
    "thumb": {
        "base": {"bend_deg": (-20.0, 70.0), "spread_deg": (-40.0, 45.0),
                 "twist_deg": (-25.0, 25.0)},
        "middle": {"bend_deg": (0.0, 100.0), "spread_deg": (0.0, 0.0),
                   "twist_deg": (0.0, 0.0)},
        "tip": {"bend_deg": (0.0, 90.0), "spread_deg": (0.0, 0.0),
                "twist_deg": (0.0, 0.0)},
    },
    "finger": {
        "base": {"bend_deg": (-15.0, 100.0), "spread_deg": (-25.0, 25.0),
                 "twist_deg": (-15.0, 15.0)},
        "middle": {"bend_deg": (0.0, 120.0), "spread_deg": (0.0, 0.0),
                   "twist_deg": (0.0, 0.0)},
        "tip": {"bend_deg": (0.0, 90.0), "spread_deg": (0.0, 0.0),
                "twist_deg": (0.0, 0.0)},
    },
}
# toyseat基準点へ腰を置き、座面の厚み分だけ上へ寄せた初期位置。
TRANSFORM_DEFAULTS = {"scale": 100.0, "right": 0.0, "forward": 0.0, "up": 8.0,
                      "yaw": 0.0, "pitch": 0.0, "roll": 0.0}
APPEARANCE_DEFAULTS = {"brightness": 100.0, "ambient": 0.0}
PRESETS_PATH = APP_DIR / "model_presets.json"


def new_finger_pose(shape="open"):
    pose = {
        side: {
            finger: {joint: dict(FINGER_ANGLE_DEFAULTS) for joint in FINGER_JOINTS}
            for finger in FINGER_NAMES
        } for side in ("left", "right")
    }
    if shape == "fist":
        for side in pose.values():
            for finger, joints in side.items():
                if finger == "thumb":
                    values = ((35.0, -20.0, 8.0), (70.0, 0.0, 0.0), (65.0, 0.0, 0.0))
                else:
                    values = ((65.0, 0.0, 0.0), (95.0, 0.0, 0.0), (70.0, 0.0, 0.0))
                for joint, (bend, spread, twist) in zip(FINGER_JOINTS, values):
                    joints[joint] = {"bend_deg": bend, "spread_deg": spread,
                                     "twist_deg": twist}
    return pose


def finger_limits(finger, joint):
    return FINGER_LIMITS["thumb" if finger == "thumb" else "finger"][joint]


def clamp_finger_angles(finger, joint, values):
    limits = finger_limits(finger, joint)
    return {key: max(low, min(high, float(values.get(key, 0.0))))
            for key, (low, high) in limits.items()}


def new_arm_control(mode=ARM_CONTROL_TARGETS):
    return {"mode": mode, "linked": True, "hands": {},
            "elbows": {side: {"auto": True} for side in ("left", "right")},
            "fingers": new_finger_pose(),
            "palm_mode": "thigh"}


def normalized_arm_control(value=None, legacy=False, legacy_hand_shape=None):
    """Return a complete copy while keeping optional per-model targets absent."""
    source = value if isinstance(value, dict) else {}
    result = new_arm_control(ARM_CONTROL_LEGACY if legacy else ARM_CONTROL_TARGETS)
    if source.get("mode") in {ARM_CONTROL_TARGETS, ARM_CONTROL_LEGACY}:
        result["mode"] = source["mode"]
    result["linked"] = bool(source.get("linked", True))
    result["palm_mode"] = "thigh"
    hands = source.get("hands", {}) if isinstance(source.get("hands", {}), dict) else {}
    elbows = source.get("elbows", {}) if isinstance(source.get("elbows", {}), dict) else {}
    fingers = source.get("fingers")
    if not isinstance(fingers, dict):
        fingers = new_finger_pose(legacy_hand_shape or "open")
    for side in ("left", "right"):
        hand = hands.get(side)
        if isinstance(hand, dict):
            raw_rotation = hand.get("rotation", {})
            if not isinstance(raw_rotation, dict):
                raw_rotation = {}
            result["hands"][side] = {
                "along_ratio": float(hand.get("along_ratio", 0.6)),
                "outward_cm": float(hand.get("outward_cm", 0.0)),
                "height_cm": float(hand.get("height_cm", 0.0)),
                "rotation": {
                    "bend_deg": float(raw_rotation.get("bend_deg", 0.0)),
                    "side_deg": float(raw_rotation.get("side_deg", 0.0)),
                    "twist_deg": float(raw_rotation.get(
                        "twist_deg", hand.get("twist_deg", 0.0))),
                },
            }
        elbow = elbows.get(side)
        if isinstance(elbow, dict):
            result["elbows"][side] = {
                "auto": bool(elbow.get("auto", True)),
                **({key: float(elbow.get(key, 0.0)) for key in
                    ("outward_cm", "forward_cm", "up_cm")}
                   if not bool(elbow.get("auto", True)) else {}),
            }
        side_fingers = fingers.get(side, {}) if isinstance(fingers.get(side, {}), dict) else {}
        for finger in FINGER_NAMES:
            raw_joints = side_fingers.get(finger, {})
            if not isinstance(raw_joints, dict):
                raw_joints = {}
            for joint in FINGER_JOINTS:
                raw_angles = raw_joints.get(joint, {})
                if not isinstance(raw_angles, dict):
                    raw_angles = {}
                result["fingers"][side][finger][joint] = {
                    key: float(raw_angles.get(key, 0.0)) for key in FINGER_ANGLE_DEFAULTS
                }
    return result


def atomic_json(path: Path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_settings(path=None):
    path = Path(path or APP_DIR / "settings.json")
    settings = dict(DEFAULTS)
    warning = ""
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(saved, dict):
                raise ValueError("object expected")
            settings.update(saved)
        except (ValueError, OSError) as exc:
            warning = f"設定を読めません。既定値で起動しました: {exc}"
    old_root = settings.get("install_root")
    if old_root and Path(old_root).resolve() != APP_DIR.resolve():
        for key in ("blender", "addons", "scs_addon", "conversion_tools", "converter_pix",
                    "ets2_defs", "ats_defs", "output"):
            value = settings.get(key)
            if value:
                try:
                    relative = Path(value).resolve().relative_to(Path(old_root).resolve())
                except ValueError:
                    continue
                settings[key] = str(APP_DIR / relative)
    sources = settings.get("vehicle_mod_sources", [])
    if not isinstance(sources, list):
        sources = []
    normalized, seen = [], set()
    for item in sources:
        if not isinstance(item, dict):
            continue
        game = str(item.get("game", "")).upper()
        source = str(item.get("path", "")).strip()
        if game not in {"ETS2", "ATS"} or not source:
            continue
        identity = (game, source.casefold())
        if identity in seen:
            continue
        seen.add(identity)
        normalized.append({"id": str(item.get("id") or "mod_" + hashlib.sha256(
            (game + "\\0" + source).encode("utf-8")).hexdigest()[:12]),
                           "game": game, "path": source,
                           "label": str(item.get("label") or Path(source).stem),
                           "enabled": bool(item.get("enabled", True))})
    settings["vehicle_mod_sources"] = normalized
    # Runtime data is always owned by this installation, even for old settings.
    settings["work"] = str(APP_DIR / "work")
    return settings, warning


def save_settings(settings, path=None):
    path = Path(path or APP_DIR / "settings.json")
    settings = {**settings, "work": str(APP_DIR / "work"), "install_root": str(APP_DIR)}
    # 壊れた設定も回復できるよう、一度だけ別名で保存する。
    if path.exists():
        try:
            current = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(current, dict):
                raise ValueError("object expected")
        except (ValueError, OSError):
            backup_dir = APP_DIR / "backups" if path.resolve() == (APP_DIR / "settings.json").resolve() else path.parent
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / "settings.invalid.json"
            backup.write_bytes(path.read_bytes())
            current = {}
    else:
        current = {}
    current.update(settings)
    atomic_json(path, current)


def new_project():
    return {"schema_version": PROJECT_SCHEMA_VERSION, "asset_id": "p" + os.urandom(5).hex(),
            "name": "Passenger", "model": "", "vpd": "", "bone_map": {},
            "pose": dict(POSE_DEFAULTS), "pose_mode": POSE_MODE_DEFAULT, "bone_adjustments": [],
            "bone_adjustment_mode": BONE_ADJUSTMENT_DELTA,
            "hidden_bone_groups": [],
            "wrist_offsets": dict(WRIST_OFFSET_DEFAULTS), "arm_control": new_arm_control(),
            "appearance": dict(APPEARANCE_DEFAULTS), "vehicle_selection": {},
            "selected_vehicles": [], "selected": [], "placements": {},
            "common_reviews": {}, "handedness_overrides": {}}


def load_project(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") not in set(range(1, 14)):
        raise ValueError("対応していないプロジェクト形式です。")
    old_schema = int(data["schema_version"])
    base = new_project()
    # 旧プロジェクトは同じ角度値で同じ見た目になるよう、従来方式を維持する。
    if "pose_mode" not in data:
        base["pose_mode"] = POSE_MODE_LEGACY
    base.update(data)
    if old_schema < 13:
        base["bone_adjustment_mode"] = BONE_ADJUSTMENT_LEGACY
    base["schema_version"] = PROJECT_SCHEMA_VERSION
    base.setdefault("bone_adjustments", [])
    global_clothing = base.pop("clothing_correction", None) is not None
    removed_clothing = global_clothing
    for config in base.get("placements", {}).values():
        if not isinstance(config, dict):
            continue
        has_clothing = config.pop("clothing_correction", None) is not None
        if has_clothing or global_clothing:
            config["confirmed"] = False
            config.pop("review_signature", None)
            config.pop("legacy_direct_review", None)
            removed_clothing = True
    if removed_clothing:
        base["_migration_warning"] = LEGACY_CLOTHING_WARNING
    hidden_groups = base.get("hidden_bone_groups", [])
    if not isinstance(hidden_groups, list):
        hidden_groups = []
    base["hidden_bone_groups"] = list(dict.fromkeys(
        str(name).strip() for name in hidden_groups if str(name).strip()))
    base.setdefault("wrist_offsets", dict(WRIST_OFFSET_DEFAULTS))
    base.setdefault("appearance", dict(APPEARANCE_DEFAULTS))
    selection = base.get("vehicle_selection", {})
    if not isinstance(selection, dict):
        selection = {}
    base["vehicle_selection"] = {
        key: str(selection.get(key, "")) for key in ("game", "truck")
        if str(selection.get(key, "")).strip()
    }
    selected_vehicles = base.get("selected_vehicles", [])
    if not isinstance(selected_vehicles, list):
        selected_vehicles = []
    normalized_vehicles, seen = [], set()
    if base["vehicle_selection"]:
        selected_vehicles.insert(0, base["vehicle_selection"])
    for item in selected_vehicles:
        if not isinstance(item, dict):
            continue
        game, truck = str(item.get("game", "")).strip(), str(item.get("truck", "")).strip()
        if not game or not truck or (game, truck) in seen:
            continue
        seen.add((game, truck))
        normalized_vehicles.append({"game": game, "truck": truck})
    base["selected_vehicles"] = normalized_vehicles
    # Schema 10 requires every vehicle and passenger side to be opened in
    # Blender.  A prior common-review entry marked matching vehicles as
    # confirmed without that direct review, so retain only its actual base.
    if old_schema < 10:
        shared_keys = set()
        for key, review in base.get("common_reviews", {}).items():
            if not isinstance(review, dict) or ":" not in str(key):
                continue
            game, side = str(key).rsplit(":", 1)
            matched = review.get("matched", [])
            if not isinstance(matched, list):
                continue
            for truck in matched:
                placement_key = f"vehicle:{game.lower()}:{str(truck)}:{side}"
                shared_keys.add(placement_key)
                config = base.get("placements", {}).get(placement_key)
                if isinstance(config, dict):
                    config["confirmed"] = False
                    config.pop("review_signature", None)
                    config.pop("legacy_direct_review", None)
        # Schema 9 review signatures did not include hidden_bone_groups.
        # Preserve direct previews without pretending a propagated match was
        # opened in Blender.  The marker is removed on the next formal review.
        for key, config in base.get("placements", {}).items():
            if (isinstance(config, dict) and config.get("confirmed") and
                    key not in shared_keys):
                config["legacy_direct_review"] = True
    base["common_reviews"] = {}
    base.setdefault("handedness_overrides", {})
    base["arm_control"] = normalized_arm_control(
        data.get("arm_control"), legacy=old_schema < 5 and "arm_control" not in data,
        legacy_hand_shape=data.get("hand_shape", "open"))
    for config in base.get("placements", {}).values():
        if isinstance(config, dict) and "arm_control" in config:
            config["arm_control"] = normalized_arm_control(config["arm_control"])
    base.pop("hand_shape", None)
    validate_project(base, require_model=False)
    return base


def placement_key(vehicle):
    """Share one placement across interior trims of the same truck and passenger side."""
    if isinstance(vehicle, str):
        return vehicle
    value = vehicle.to_dict() if hasattr(vehicle, "to_dict") else vehicle
    passenger_side = "left" if bool(value["rhd"]) else "right"
    return f"vehicle:{value['game'].lower()}:{value['truck']}:{passenger_side}"


def placement(project, vehicle):
    key = placement_key(vehicle)
    placements = project.setdefault("placements", {})
    if key not in placements and not isinstance(vehicle, str):
        value = vehicle.to_dict() if hasattr(vehicle, "to_dict") else vehicle
        legacy = placements.get(value.get("key", ""))
        if isinstance(legacy, dict):
            placements[key] = copy.deepcopy(legacy)
    return placements.setdefault(key, {**TRANSFORM_DEFAULTS, "confirmed": False})


def arm_control_for(project, vehicle):
    """Return the pose frozen for a reviewed vehicle, or the project default."""
    config = placement(project, vehicle)
    return normalized_arm_control(config.get("arm_control", project.get("arm_control")))


def load_model_presets(path=None):
    path = Path(path or PRESETS_PATH)
    if not path.exists():
        return {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("presets"), dict):
            raise ValueError("presets object expected")
        return data["presets"], ""
    except (OSError, ValueError) as exc:
        return {}, f"モデルプリセットを読めません: {exc}"


def validate_arm_control(value):
    """Validate a normalized arm target without changing the project default."""
    if not isinstance(value, dict) or value.get("mode", ARM_CONTROL_TARGETS) not in {
            ARM_CONTROL_TARGETS, ARM_CONTROL_LEGACY}:
        raise ValueError("対応していない腕の調整方式です。")
    arm_control = normalized_arm_control(value)
    for hand in arm_control["hands"].values():
        limits = (("along_ratio", -0.5, 1.5), ("outward_cm", -50, 50),
                  ("height_cm", -50, 50))
        if any(not math.isfinite(float(hand[key])) or not low <= float(hand[key]) <= high
               for key, low, high in limits):
            raise ValueError("手の目標位置が範囲外です。")
        for value in hand["rotation"].values():
            if not math.isfinite(float(value)) or not -180 <= value <= 180:
                raise ValueError("手首回転は-180～180度で指定してください。")
    for elbow in arm_control["elbows"].values():
        for key in ("outward_cm", "forward_cm", "up_cm"):
            value = float(elbow.get(key, 0.0))
            if not math.isfinite(value) or not -100 <= value <= 100:
                raise ValueError("肘ハンドルの補正は-100～100cmで指定してください。")
    for side in ("left", "right"):
        for finger in FINGER_NAMES:
            for joint in FINGER_JOINTS:
                angles = arm_control["fingers"][side][finger][joint]
                for key, (low, high) in finger_limits(finger, joint).items():
                    value = float(angles[key])
                    if not math.isfinite(value) or not low <= value <= high:
                        raise ValueError("指関節の回転が自然な可動範囲を超えています。")
    return arm_control


BONE_TRANSLATION_EPSILON = 1e-6
BONE_ROTATION_EPSILON = 1e-5


def normalized_bone_adjustment(row):
    """Keep legacy angles and an optional local translation, without scale."""
    result = {"bone": str(row.get("bone", "")).strip(),
              **{axis: float(row.get(axis, 0)) for axis in "xyz"}}
    translation = row.get("translation", {})
    if not isinstance(translation, dict):
        raise ValueError("補助ボーンの移動量の形式が不正です。")
    values = {axis: float(translation.get(axis, 0)) for axis in "xyz"}
    if any(not math.isfinite(value) for value in values.values()):
        raise ValueError("補助ボーンの移動量は有限の数値で指定してください。")
    if any(value != 0 for value in values.values()):
        result["translation"] = values
    return result


def preserve_bone_roundoff(previous, received):
    """Retain exact saved values when Blender only adds pose rounding noise."""
    def quaternion(row):
        sx, sy, sz = (math.sin(math.radians(row[axis]) / 2) for axis in "xyz")
        cx, cy, cz = (math.cos(math.radians(row[axis]) / 2) for axis in "xyz")
        return (cx * cy * cz + sx * sy * sz, sx * cy * cz - cx * sy * sz,
                cx * sy * cz + sx * cy * sz, cx * cy * sz - sx * sy * cz)

    old = {row["bone"]: row for row in previous}
    result = []
    for raw in received:
        row = normalized_bone_adjustment(raw)
        if any(not math.isfinite(row[axis]) or not -180 <= row[axis] <= 180 for axis in "xyz"):
            result.append(row)
            continue
        saved = old.get(row["bone"])
        if saved is not None:
            base = normalized_bone_adjustment(saved)
            distance = math.sqrt(sum((row.get("translation", {}).get(axis, 0.0) -
                                      base.get("translation", {}).get(axis, 0.0)) ** 2 for axis in "xyz"))
            first, second = quaternion(base), quaternion(row)
            sign = -1 if sum(a * b for a, b in zip(first, second)) < 0 else 1
            chord = math.sqrt(sum((a - sign * b) ** 2 for a, b in zip(first, second)))
            angle = 4 * math.asin(min(1.0, chord / 2))
            if distance <= BONE_TRANSLATION_EPSILON and angle <= BONE_ROTATION_EPSILON:
                row = copy.deepcopy(saved)
        result.append(row)
    # Row ordering also belongs to the old review signature. Keep it when
    # every row is unchanged, without reordering actual edits or registrations.
    if len(result) == len(previous) and {row["bone"] for row in result} == set(old):
        by_name = {row["bone"]: row for row in result}
        if all(by_name[row["bone"]] == row for row in previous):
            return copy.deepcopy(previous)
    return result


def validate_project(project, require_model=True):
    if require_model:
        source = Path(project.get("model", ""))
        if not source.is_file() or source.suffix.lower() not in {".vrm", ".pmx", ".pmd"}:
            raise ValueError("VRM・PMX・PMDのモデルファイルを指定してください。")
    if project.get("vpd") and not Path(project["vpd"]).is_file():
        raise ValueError("VPDファイルが見つかりません。")
    selections = project.get("selected_vehicles", [])
    if not isinstance(selections, list):
        raise ValueError("車種選択の形式が不正です。")
    selected = set()
    for item in selections:
        if not isinstance(item, dict):
            raise ValueError("車種選択の形式が不正です。")
        game, truck = str(item.get("game", "")), str(item.get("truck", ""))
        if game not in {"ETS2", "ATS"} or not truck.strip() or (game, truck) in selected:
            raise ValueError("車種選択が不正です。")
        selected.add((game, truck))
    overrides = project.get("handedness_overrides", {})
    if not isinstance(overrides, dict) or any(value not in {"right", "left"} for value in overrides.values()):
        raise ValueError("助手席側の指定が不正です。")
    if project.get("pose_mode", POSE_MODE_LEGACY) not in {POSE_MODE_DEFAULT, POSE_MODE_LEGACY}:
        raise ValueError("対応していない初期姿勢方式です。")
    raw_arm_control = project.get("arm_control", {})
    if not isinstance(raw_arm_control, dict) or raw_arm_control.get("mode", ARM_CONTROL_TARGETS) not in {
            ARM_CONTROL_TARGETS, ARM_CONTROL_LEGACY}:
        raise ValueError("対応していない腕の調整方式です。")
    arm_control = normalized_arm_control(raw_arm_control)
    for hand in arm_control["hands"].values():
        limits = (("along_ratio", -0.5, 1.5), ("outward_cm", -50, 50),
                  ("height_cm", -50, 50))
        if any(not math.isfinite(float(hand[key])) or not low <= float(hand[key]) <= high
               for key, low, high in limits):
            raise ValueError("手の目標位置が範囲外です。")
        for value in hand["rotation"].values():
            if not math.isfinite(float(value)) or not -180 <= float(value) <= 180:
                raise ValueError("手首回転は-180～180度で指定してください。")
    for elbow in arm_control["elbows"].values():
        for key in ("outward_cm", "forward_cm", "up_cm"):
            value = float(elbow.get(key, 0.0))
            if not math.isfinite(value) or not -100 <= value <= 100:
                raise ValueError("肘ハンドルの補正は-100～100cmで指定してください。")
    for side in ("left", "right"):
        for finger in FINGER_NAMES:
            for joint in FINGER_JOINTS:
                angles = arm_control["fingers"][side][finger][joint]
                for key, (low, high) in finger_limits(finger, joint).items():
                    value = float(angles[key])
                    if not math.isfinite(value) or not low <= value <= high:
                        raise ValueError("指関節の回転が自然な可動範囲を超えています。")
    wrist_offsets = project.get("wrist_offsets", {})
    for key, default in WRIST_OFFSET_DEFAULTS.items():
        value = float(wrist_offsets.get(key, default))
        if not math.isfinite(value) or not -50 <= value <= 50:
            raise ValueError("手首位置は-50～50cmで指定してください。")
    import re
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,11}", project["asset_id"]):
        raise ValueError("内部のモデルIDが不正です。")
    for pose in [project["pose"], project.get("appearance", {}), *project["placements"].values()]:
        for key in (*POSE_DEFAULTS, *TRANSFORM_DEFAULTS):
            if key in pose and not math.isfinite(float(pose[key])):
                raise ValueError(f"{key}: 有限の数値を指定してください。")
        if "scale" in pose and not 0 < float(pose["scale"]) <= 1000:
            raise ValueError("Scaleは0より大きく1000％以下にしてください。")
        if "arm_control" in pose:
            validate_arm_control(pose["arm_control"])
    appearance = project.get("appearance", {})
    brightness = float(appearance.get("brightness", APPEARANCE_DEFAULTS["brightness"]))
    ambient = float(appearance.get("ambient", APPEARANCE_DEFAULTS["ambient"]))
    if not math.isfinite(brightness) or not 50 <= brightness <= 150:
        raise ValueError("明るさは50～150％で指定してください。")
    if not math.isfinite(ambient) or not 0 <= ambient <= 1:
        raise ValueError("暗所補正は0～1で指定してください。")
    if project.get("bone_adjustment_mode", BONE_ADJUSTMENT_LEGACY) not in {
            BONE_ADJUSTMENT_LEGACY, BONE_ADJUSTMENT_DELTA}:
        raise ValueError("対応していないボーン調整方式です。")
    adjustments = project.get("bone_adjustments", [])
    if not isinstance(adjustments, list):
        raise ValueError("補助ボーン角度の形式が不正です。")
    for row in adjustments:
        if not isinstance(row, dict) or not str(row.get("bone", "")).strip():
            raise ValueError("補助ボーン名を指定してください。")
        for axis in ("x", "y", "z"):
            value = float(row.get(axis, 0))
            if not math.isfinite(value) or not -180 <= value <= 180:
                raise ValueError("補助ボーン角度は-180～180度で指定してください。")
        normalized_bone_adjustment(row)
    hidden_groups = project.get("hidden_bone_groups", [])
    if (not isinstance(hidden_groups, list) or
            any(not isinstance(name, str) or not name.strip() for name in hidden_groups)):
        raise ValueError("非表示アクセサリのボーン指定が不正です。")


def fingerprint(path, check_cancel=None):
    with Path(path).open("rb") as stream:
        if check_cancel is None and hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(stream, "sha256").hexdigest()
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            if check_cancel is not None:
                check_cancel()
            digest.update(chunk)
        if check_cancel is not None:
            check_cancel()
        return digest.hexdigest()


def snapshot(project):
    validate_project(project)
    return copy.deepcopy(project)


def review_signature(project, vehicle):
    """Review is invalidated by model/pose/transform changes, including file replacement."""
    def source_state(name):
        path = Path(project.get(name, ""))
        if not path.is_file():
            return [str(path), None]
        info = path.stat()
        return [str(path.resolve()), info.st_size, info.st_mtime_ns]
    transform = placement(project, vehicle)
    arm_control = arm_control_for(project, vehicle)
    pose = {k: float(project["pose"].get(k, v)) for k, v in POSE_DEFAULTS.items()}
    if arm_control["mode"] == ARM_CONTROL_TARGETS:
        # The target-handle workflow does not use these legacy rotations.
        pose["arm"] = pose["elbow"] = 0.0
    payload = {"model": source_state("model"), "vpd": source_state("vpd"),
               "pose_mode": project.get("pose_mode", POSE_MODE_LEGACY),
               "pose": pose,
               "arm_control": arm_control,
               "wrist_offsets": ({k: float(project.get("wrist_offsets", {}).get(k, v))
                                  for k, v in WRIST_OFFSET_DEFAULTS.items()}
                                 if arm_control["mode"] == ARM_CONTROL_LEGACY else {}),
               "bone_map": project["bone_map"],
               "bone_adjustments": project.get("bone_adjustments", []),
               "hidden_bone_groups": project.get("hidden_bone_groups", []),
               "appearance": {k: float(project.get("appearance", {}).get(k, v))
                              for k, v in APPEARANCE_DEFAULTS.items()},
               "transform": {k: float(transform.get(k, v)) for k, v in TRANSFORM_DEFAULTS.items()},
               "vehicle": placement_key(vehicle)}
    # Keep the signature of old projects unchanged until explicit conversion.
    if project.get("bone_adjustment_mode", BONE_ADJUSTMENT_LEGACY) != BONE_ADJUSTMENT_LEGACY:
        payload["bone_adjustment_mode"] = project["bone_adjustment_mode"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
