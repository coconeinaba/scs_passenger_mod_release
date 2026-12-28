"""Read official extracted SII data. Never alter game files."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from .archives import RESERVED, extract_checked, is_link, check_cancel


def cache_target(root, source_id):
    """Never use a settings-supplied identifier as an unchecked filesystem path."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", source_id) or RESERVED.match(source_id):
        raise ValueError("車両MODの登録IDが不正です。設定画面から登録し直してください。")
    root = Path(root).resolve()
    target = root / source_id
    if target.is_symlink() or (target.exists() and is_link(target)):
        raise ValueError("車両MODのキャッシュにリンクがあります。")
    if target.resolve().parent != root:
        raise ValueError("車両MODのキャッシュが保存領域外です。")
    return target

# Quoted strings are tokens too, so braces/comments in display names stay harmless.
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|@include|[{}():,\[\]]|[^\s{}():,\[\]"]+')
COMMENTS = re.compile(r'"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\n]*|\#[^\n]*', re.S)


def toyseat_locator_names(rhd):
    """Prefer the named passenger locator for the vehicle's driving side."""
    # Older interiors use toyseat for either layout.  Some current right-hand-
    # drive interiors expose only toyseat_uk.
    return ("toyseat_uk", "toyseat") if rhd else ("toyseat", "toyseat_uk")


def no_comments(text):
    return COMMENTS.sub(lambda m: m[0] if m[0].startswith('"') else " ", text)


def unquote(value):
    if value.startswith('"'):
        # SII strings can contain escapes unsupported by JSON. Paths are normalized later.
        return value[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    return value


def units(text):
    tokens = TOKEN.findall(no_comments(text))
    result = []
    i = 0
    while i + 3 < len(tokens):
        if tokens[i + 1] != ":" or tokens[i + 3] != "{":
            i += 1
            continue
        kind, name = tokens[i], tokens[i + 2]
        i += 4
        depth, fields = 1, {}
        while i < len(tokens) and depth:
            if tokens[i] == "{":
                depth += 1
            elif tokens[i] == "}":
                depth -= 1
            elif depth == 1:
                key, pos, array = tokens[i], i + 1, False
                if pos < len(tokens) and tokens[pos] == "[":
                    while pos < len(tokens) and tokens[pos] != "]":
                        pos += 1
                    pos += 1
                    array = True
                if pos + 1 < len(tokens) and tokens[pos] == ":":
                    value = tokens[pos + 1]
                    end = pos + 2
                    if value == "(":
                        parts = []
                        while end < len(tokens) and tokens[end] != ")":
                            if tokens[end] != ",":
                                parts.append(unquote(tokens[end]))
                            end += 1
                        value = parts
                        end += 1
                    else:
                        value = unquote(value)
                    if array:
                        if not isinstance(fields.get(key), list):
                            fields[key] = []
                        fields[key].append(value)
                    else:
                        fields[key] = value
                    i = end
                    continue
            i += 1
        result.append((kind, name, fields))
    return result


def mount_roots(folder):
    base = Path(folder)
    if not base.is_dir():
        return []
    candidates = [base, base / "def"]
    candidates += sorted(p for p in base.glob("dlc_*") if p.is_dir())
    mounts = []
    for path in candidates:
        if (path / "def").is_dir() or (path / "vehicle").is_dir():
            if path not in mounts:
                mounts.append(path)
    return mounts


class VirtualFiles:
    def __init__(self, mounts, check_cancel=None):
        self.check_cancel = check_cancel or (lambda: None)
        self.mounts = []
        for mount in mounts:
            self.check_cancel()
            self.mounts.append(Path(mount).resolve())
            self.check_cancel()

    def resolve(self, relative):
        relative = str(relative).replace("\\", "/").lstrip("/")
        for root in reversed(self.mounts):
            self.check_cancel()
            path = (root / relative).resolve()
            self.check_cancel()
            if not path.is_relative_to(root):
                raise ValueError("ゲームデータの外を参照するパスです: " + relative)
            if path.is_file():
                return path
        return None

    def expand(self, relative, stack=()):
        self.check_cancel()
        relative = str(PurePosixPath(str(relative).replace("\\", "/").lstrip("/")))
        if relative in stack or len(stack) > 40:
            raise ValueError("defのincludeが循環しています: " + relative)
        path = self.resolve(relative)
        if path is None:
            raise FileNotFoundError("参照defがありません: " + relative)
        text = no_comments(path.read_text(encoding="utf-8-sig", errors="replace"))
        self.check_cancel()

        def replace(match):
            name = match[1].replace("\\", "/")
            target = name if name.startswith("/") else str(PurePosixPath(relative).parent / name)
            return self.expand(target, (*stack, relative))

        return re.sub(r'@include\s+"([^"\n]+)"', replace, text)


@dataclass
class Vehicle:
    key: str
    game: str
    truck: str
    interior: str
    label: str
    rhd: bool
    model: str
    variant: str
    look: str
    exterior: str
    ext_variant: str
    ext_look: str
    cabins: list
    mounts: list
    source: str
    source_id: str = "official"
    source_label: str = "公式"
    hand_known: bool = True
    # Def archives are extracted only for safe read-only parsing.  Keep the
    # original package for ConverterPIX so it can resolve MOD model resources.
    converter_mounts: list | None = None

    def to_dict(self):
        return asdict(self)


def vehicle_choice(record):
    """Stable user-facing selection key; interior trims are intentionally omitted."""
    value = record.to_dict() if hasattr(record, "to_dict") else record
    return {"game": str(value["game"]), "truck": str(value["truck"])}


def records_for_vehicle(records, selection):
    """Return every interior trim for one game/truck selection."""
    if not isinstance(selection, dict):
        return []
    game, truck = str(selection.get("game", "")), str(selection.get("truck", ""))
    return sorted((record for record in records
                   if record.game == game and record.truck == truck),
                  key=lambda record: (record.rhd, record.interior, record.key))


def selected_vehicle_entries(project_or_selection):
    """Normalize old single-vehicle and new multi-vehicle selections."""
    value = project_or_selection.get("selected_vehicles") if isinstance(project_or_selection, dict) \
        and "selected_vehicles" in project_or_selection else project_or_selection
    if not isinstance(value, list):
        value = []
    result, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            continue
        choice = (str(item.get("game", "")).strip(), str(item.get("truck", "")).strip())
        if all(choice) and choice not in seen:
            seen.add(choice)
            result.append({"game": choice[0], "truck": choice[1]})
    if result:
        return result
    if isinstance(project_or_selection, dict):
        legacy = project_or_selection.get("vehicle_selection", project_or_selection)
        if not isinstance(legacy, dict):
            legacy = project_or_selection
        game, truck = str(legacy.get("game", "")).strip(), str(legacy.get("truck", "")).strip()
        if game and truck:
            return [{"game": game, "truck": truck}]
    return []


def records_for_selections(records, project_or_selection):
    choices = {(item["game"], item["truck"]) for item in selected_vehicle_entries(project_or_selection)}
    return sorted((record for record in records if (record.game, record.truck) in choices),
                  key=lambda record: (record.game, record.truck, record.rhd, record.interior, record.key))


def legacy_vehicle_selection(records, selected_keys):
    """Infer one vehicle from legacy interior keys without discarding conflicts."""
    by_key = {record.key: record for record in records}
    choices = {(by_key[key].game, by_key[key].truck)
               for key in selected_keys if key in by_key}
    if len(choices) == 1:
        game, truck = next(iter(choices))
        return {"game": game, "truck": truck}, False
    return {}, len(choices) > 1


def records_by_passenger_side(records):
    """Group records into right/left passenger sides and keep a deterministic order."""
    result = {"right": [], "left": []}
    for record in records:
        result["left" if record.rhd else "right"].append(record)
    for side in result:
        result[side].sort(key=lambda record: (record.interior, record.key))
    return result


def records_by_vehicle_side(records):
    """Keep interior trims together, but never merge different truck defs."""
    result = {}
    for record in records:
        side = "left" if record.rhd else "right"
        result.setdefault((record.game, record.truck, side), []).append(record)
    for items in result.values():
        items.sort(key=lambda record: (record.interior, record.key))
    return result


def representative_record(records):
    """The stable trim used for previewing a unified vehicle/side group."""
    return min(records, key=lambda record: (record.interior, record.key)) if records else None


def source_roots(sources, game, cache_folder, cancelled=lambda: False):
    """Return usable directory roots for custom folders and .scs archives."""
    result = []
    cache_folder = Path(cache_folder)
    # VirtualFiles resolves its last mount first.  The settings screen lists the
    # highest-priority source first, so scan low-to-high here.
    for index, item in enumerate(reversed(list(sources or []))):
        check_cancel(cancelled)
        if not isinstance(item, dict) or not item.get("enabled", True) or item.get("game") != game:
            continue
        source = Path(str(item.get("path", "")))
        if not source.exists():
            continue
        token = hashlib.sha256(str(source.resolve()).encode("utf-8")).hexdigest()[:12]
        source_id = str(item.get("id") or "mod_" + token)
        target = cache_target(cache_folder, source_id)
        label = str(item.get("label") or source.stem)
        roots = []
        if source.is_file() and source.suffix.lower() == ".scs":
            marker = target / ".source.json"
            stamp = {"path": str(source.resolve()), "size": source.stat().st_size,
                     "mtime_ns": source.stat().st_mtime_ns}
            try:
                cached = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None
                if cached != stamp:
                    cache_folder.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix=".extract_", dir=cache_folder) as temporary:
                        stage = Path(temporary)
                        incoming, previous = stage / "incoming", stage / "previous"
                        extract_checked(source, incoming, cancelled)
                        incoming.mkdir(exist_ok=True)
                        (incoming / ".source.json").write_text(json.dumps(stamp), encoding="utf-8")
                        check_cancel(cancelled)
                        target = cache_target(cache_folder, source_id)
                        if target.exists():
                            target.rename(previous)
                        try:
                            incoming.rename(target)
                        except BaseException:
                            if previous.exists():
                                previous.rename(target)
                            raise
                roots = [target]
            except InterruptedError:
                raise
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                raise ValueError(f"車両MODを読めません: {source}: {exc}") from exc
        elif source.is_dir():
            roots = [source] if (source / "def/vehicle/truck").is_dir() else [
                child for child in source.iterdir()
                if child.is_dir() and (child / "def/vehicle/truck").is_dir()]
        for root in roots:
            if (root / "def/vehicle/truck").is_dir():
                result.append((root, source_id, label, source if source.is_file() else root))
    return result


def scan_game(game, folder, log=lambda _: None, cancelled=lambda: False, extra_sources=(), source_cache=None):
    mounts = mount_roots(folder)
    if not mounts:
        raise ValueError(f"{game}: 展開済みのdefフォルダがありません: {folder}")
    from .state import APP_DIR
    custom = source_roots(extra_sources, game, source_cache or APP_DIR / "work" / "diagnostic_cache" / game.lower(), cancelled)
    mount_info = [(root, "official", "公式", root) for root in mounts] + custom
    all_mounts = [root for root, _, _, _ in mount_info]
    vfs = VirtualFiles(all_mounts)
    files = {}
    for root, source_id, source_label, _converter_source in mount_info:
        for path in (root / "def/vehicle/truck").glob("*/interior/*.sii"):
            files[path.relative_to(root).as_posix()] = (path, source_id, source_label)
    records, problems = [], []
    for relative in sorted(files):
        if cancelled():
            raise InterruptedError("車種の読み込みを中止しました。")
        try:
            for kind, unit, fields in units(vfs.expand(relative)):
                if kind != "accessory_interior_data" or not fields.get("model"):
                    continue
                truck = PurePosixPath(relative).parts[3]
                path, source_id, source_label = files[relative]
                digest = hashlib.sha256((game + ":" + source_id + ":" + unit).encode()).hexdigest()[:10]
                name = fields.get("name", "")
                if not name or "@@" in name:
                    name = Path(relative).stem.replace("_", " ")
                records.append(Vehicle(
                    "v" + digest, game, truck, unit, name,
                    str(fields.get("left_hand_traffic", "false")).lower() == "true",
                    fields["model"], fields.get("variant", "default"), fields.get("look", "default"),
                    fields.get("ext_model", ""), fields.get("ext_variant", "default"),
                    fields.get("ext_look", "default"), fields.get("suitable_for", []),
                    [str(p) for p in all_mounts], str(path), source_id, source_label,
                    "left_hand_traffic" in fields,
                    [str(package) for _root, item_source_id, _label, package in mount_info
                     if item_source_id != "official"]))
        except (OSError, ValueError) as exc:
            problems.append(f"{relative}: {exc}")
    # Missing includes may contain hand-drive information: never invent a record for them.
    log(f"{game}: {len(records)}車内仕様 / {len({v.truck for v in records})}車種。読込除外 {len(problems)}件")
    for message in problems:
        log(message)
    return records, problems


def cabin_models(record, check_cancel=None):
    check_cancel = check_cancel or (lambda: None)
    vfs = VirtualFiles(record.mounts, check_cancel)
    found = []
    for root in vfs.mounts:
        check_cancel()
        for path in (root / f"def/vehicle/truck/{record.truck}/cabin").glob("*.sii"):
            check_cancel()
            relative = path.relative_to(root).as_posix()
            parsed = units(vfs.expand(relative))
            check_cancel()
            for kind, name, fields in parsed:
                if kind == "accessory_cabin_data" and (not record.cabins or name in record.cabins):
                    model = fields.get("detail_model", fields.get("model", ""))
                    if model:
                        item = {"unit": name, "model": model,
                                "variant": fields.get("variant_uk", fields.get("variant", "default")) if record.rhd else fields.get("variant", "default"),
                                "look": fields.get("look", "default")}
                        if item not in found:
                            found.append(item)
    return found


def codriver_seat_model(record, check_cancel=None):
    """Resolve the interior's default co-driver seat accessory, when present."""
    check_cancel = check_cancel or (lambda: None)
    check_cancel()
    if not record.source:
        return None
    vfs = VirtualFiles(record.mounts, check_cancel)
    source = Path(record.source).resolve()
    relative = next((source.relative_to(root).as_posix() for root in vfs.mounts
                     if source.is_relative_to(root)), None)
    if relative is None:
        return None
    parsed = units(vfs.expand(relative))
    check_cancel()
    interior_fields = next((fields for kind, name, fields in parsed
                            if kind == "accessory_interior_data" and name == record.interior), None)
    if interior_fields is None:
        return None
    defaults = interior_fields.get("defaults", [])
    if not isinstance(defaults, list):
        defaults = [defaults]
    for definition in defaults:
        normalized = str(definition).replace("\\", "/").lstrip("/")
        if "/accessory/codrv_seat/" not in "/" + normalized:
            continue
        try:
            definitions = units(vfs.expand(normalized))
        except (OSError, ValueError):
            continue
        for kind, name, fields in definitions:
            if kind != "accessory_addon_data":
                continue
            model = (fields.get("interior_model_uk") if record.rhd else None) or fields.get("interior_model")
            if not model:
                continue
            variant = (fields.get("variant_uk") if record.rhd else None) or fields.get("variant", "default")
            look = (fields.get("look_uk") if record.rhd else None) or fields.get("look", "default")
            return {"unit": name, "definition": "/" + normalized,
                    "model": model, "variant": variant, "look": look}
    return None
