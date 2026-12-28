"""Keep one Blender window and expose arm, wrist and finger pose controls."""
import copy
from contextlib import contextmanager
import json
import math
from pathlib import Path
import sys
import time
import traceback

import bpy
from mathutils import Euler, Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blender_pipeline import (allow_bone_translation, apply_finger_pose, bootstrap, character_frame, default_hand_values,
                              elbow_offset_values, finger_chains,
                              hand_target_values, hand_target_world, pose_point,
                              solve_arm_target, wrist_rotation_values, procedural_pose)
from passenger.bone_pose import (snapshot as pose_snapshot, restore as restore_pose,
                                 delta as pose_delta, corrected as corrected_pose)
from passenger.state import BONE_ADJUSTMENT_DELTA, BONE_ADJUSTMENT_LEGACY
from passenger.state import (ARM_CONTROL_TARGETS, BONES, FINGER_JOINTS,
                             FINGER_NAMES, atomic_json, clamp_finger_angles,
                             new_finger_pose, normalized_arm_control, normalized_bone_adjustment)


command = Path(sys.argv[sys.argv.index("--") + 1])
state = {"mtime": None, "loaded_stamp": None, "blend": None, "context": None, "arm": None,
         "mapping": {}, "controls": {}, "finger_controls": {},
         "baseline": {}, "finger_baseline": {}, "last": {},
         "hands": {}, "elbows": {}, "fingers": new_finger_pose(),
         "results": {}, "finger_frames": {}, "setting": False,
         "active_sides": [], "missing_sides": {}, "missing_fingers": {},
         "placement_root": None, "placement_anchor": None, "placement_last": None,
         "aux": {}, "aux_control": None, "aux_baseline": {}, "dirty": False,
         "message": "プレビューを読み込んでいます。"}
bootstrap(json.loads(command.read_text(encoding="utf-8"))["settings"])

FINGER_LABELS = {"thumb": "親指", "index": "人差し指", "middle": "中指",
                 "ring": "薬指", "little": "小指"}
JOINT_LABELS = {"base": "付け根", "middle": "中間", "tip": "先端"}


def current_arm():
    arm = state.get("arm")
    try:
        if arm and bpy.context.view_layer.objects.get(arm.name) == arm and arm.type == "ARMATURE":
            return arm
    except ReferenceError:
        pass
    # Blender undo can replace RNA objects without changing the loaded file or
    # preview ID. Rebind the existing handles by name, preserving pose values.
    context = state.get("context") or {}
    raw = bpy.context.scene.get("passenger_arm_context", "")
    if state["setting"] or not raw or json.loads(raw).get("preview_id") != context.get("preview_id"):
        return None
    arm = bpy.context.view_layer.objects.get(context.get("armature", ""))
    if arm is None or arm.type != "ARMATURE":
        return None
    controls = {key: bpy.data.objects.get(control_name(*key)) for key in state["controls"]}
    fingers = {key: bpy.data.objects.get(finger_control_name(*key)) for key in state["finger_controls"]}
    if any(obj is None for obj in (*controls.values(), *fingers.values())):
        return None
    auxiliary = getattr(bpy.context.scene, "passenger_aux_bone", "") if state.get("aux") else ""
    state.update(arm=arm, controls=controls, finger_controls=fingers,
                 placement_root=bpy.data.objects.get(context.get("placement_root", "")),
                 aux_control=bpy.data.objects.get("助手席_補助ボーン_" + auxiliary))
    return arm


def clear_scene_references():
    # open_mainfile removes every old RNA object, including handles and roots.
    state.update(arm=None, context=None, placement_root=None, placement_anchor=None,
                 placement_last=None, controls={}, finger_controls={}, aux_control=None,
                 baseline={}, finger_baseline={}, aux_baseline={}, last={},
                 aux={}, aux_choices=[], active_sides=[], missing_sides={}, missing_fingers={})


@contextmanager
def view_context():
    # File loading from an app timer invalidates its implicit window context.
    # Obtain the NEW screen/region after loading, never retain the old area.
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next(r for r in area.regions if r.type == "WINDOW")
                with bpy.context.temp_override(window=window, area=area, region=region):
                    yield
                return
    for window in bpy.context.window_manager.windows:
        # Editing in another editor (including the Python console) is valid.
        with bpy.context.temp_override(window=window):
            yield
        return
    if bpy.app.background:
        yield
        return
    raise RuntimeError("3Dビューの準備を待っています。")


def control_name(side, role):
    side_name = "左" if side == "left" else "右"
    return f"助手席_{side_name}{'手' if role == 'hand' else '肘'}_目標"


def finger_control_name(side, finger, joint):
    side_name = "左" if side == "left" else "右"
    return f"助手席_{side_name}{FINGER_LABELS[finger]}_{JOINT_LABELS[joint]}"


def object_orientation(obj):
    return obj.matrix_world.to_quaternion().to_matrix()


def set_object_transform(obj, location, orientation=None):
    matrix = Matrix.Translation(Vector(location))
    if orientation is not None:
        matrix = matrix @ Matrix(orientation).to_4x4()
    obj.matrix_world = matrix


def matrix_changed(first, second, tolerance=1e-5):
    return any(abs(first[row][column] - second[row][column]) > tolerance
               for row in range(4) for column in range(4))


def iter_controls():
    for (side, role), obj in state["controls"].items():
        yield ("arm", side, role), obj
    for (side, finger, joint), obj in state["finger_controls"].items():
        yield ("finger", side, finger, joint), obj
    if state.get("aux_control"):
        yield ("aux", state["aux_control"].get("passenger_aux_bone")), state["aux_control"]


def signal_viewer(name, data):
    destination = state.get("context", {}).get(name) if state.get("context") else None
    if destination:
        atomic_json(Path(destination), {"preview_id": state["context"]["preview_id"], **data})


def mark_dirty():
    if not state["dirty"]:
        state["dirty"] = True
        signal_viewer("dirty_path", {"dirty": True})


def create_control(collection, side, role, location, size):
    obj = bpy.data.objects.new(control_name(side, role), None)
    obj.empty_display_type = "SPHERE" if role == "hand" else "CUBE"
    obj.empty_display_size = size if role == "hand" else size * 1.6
    obj.color = ((0.15, 0.65, 1.0, 1.0) if side == "left" else
                 (1.0, 0.25, 0.45, 1.0))
    obj.show_in_front = True
    obj.location = Vector(location)
    obj["passenger_arm_side"] = side
    obj["passenger_arm_role"] = role
    collection.objects.link(obj)
    return obj


def create_finger_control(collection, side, finger, joint, location, size):
    obj = bpy.data.objects.new(finger_control_name(side, finger, joint), None)
    obj.empty_display_type = "CIRCLE"
    obj.empty_display_size = size * {"base": 0.72, "middle": 0.58, "tip": 0.46}[joint]
    base = (0.15, 0.65, 1.0) if side == "left" else (1.0, 0.25, 0.45)
    brightness = {"base": 1.0, "middle": 0.8, "tip": 0.62}[joint]
    obj.color = (*[min(1.0, channel * brightness) for channel in base], 1.0)
    obj.show_in_front = True
    obj.location = Vector(location)
    obj["passenger_arm_side"] = side
    obj["passenger_arm_role"] = "finger"
    obj["passenger_finger"] = finger
    obj["passenger_joint"] = joint
    collection.objects.link(obj)
    return obj


def configure_gizmo_mode():
    mode = getattr(bpy.context.scene, "passenger_gizmo_mode", "MOVE")
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.show_gizmo = True
                space.show_gizmo_object_translate = mode == "MOVE"
                space.show_gizmo_object_rotate = mode == "ROTATE"
                space.show_gizmo_object_scale = mode == "SCALE"


def gizmo_mode_changed(_scene, _context):
    if (getattr(bpy.context.scene, "passenger_edit_target", "PERSON") in {"ARMS", "AUX"} and
            bpy.context.scene.passenger_gizmo_mode == "SCALE"):
        bpy.context.scene.passenger_gizmo_mode = "ROTATE" if bpy.context.scene.passenger_edit_target == "AUX" else "MOVE"
        return
    configure_gizmo_mode()


def select_control(obj):
    if obj is None or bpy.context.view_layer.objects.get(obj.name) != obj:
        return False
    with view_context():
        active = bpy.context.view_layer.objects.active
        if active and active.mode != "OBJECT":
            active.hide_viewport = False
            active.hide_set(False)
            # Pose/Edit selection cannot select the Empty used as a handle.
            bpy.ops.object.mode_set(mode="OBJECT")
        for selected in tuple(bpy.context.selected_objects):
            selected.select_set(False)
        obj.hide_viewport = False
        obj.hide_select = False
        obj.hide_set(False)
        obj.show_in_front = True
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        for screen in bpy.data.screens:
            for area in screen.areas:
                if area.type == "VIEW_3D":
                    space = area.spaces.active
                    space.overlay.show_overlays = True
                    space.overlay.show_extras = True
                    space.show_object_viewport_empty = True
                    if space.local_view:
                        obj.local_view_set(space, True)
    return True


def select_edit_target():
    if not current_arm() or state["setting"]:
        return False
    scene = bpy.context.scene
    target = getattr(scene, "passenger_edit_target", "PERSON")
    if target == "PERSON":
        return select_control(state.get("placement_root"))
    if target == "AUX":
        select_bone_for_registration()
        return True
    if state["active_sides"]:
        return select_control(state["controls"].get((state["active_sides"][0], "hand")))
    return False


def edit_target_changed(_scene, _context):
    if state["setting"] or not current_arm():
        return
    if bpy.context.scene.passenger_edit_target == "ARMS" and \
            bpy.context.scene.passenger_gizmo_mode == "SCALE":
        bpy.context.scene.passenger_gizmo_mode = "MOVE"
    if bpy.context.scene.passenger_edit_target == "AUX":
        bpy.context.scene.passenger_gizmo_mode = "ROTATE"
    select_edit_target()
    configure_gizmo_mode()


def placement_transform_values():
    root = state.get("placement_root")
    anchor = state.get("placement_anchor")
    if root is None or anchor is None:
        return dict(state.get("context", {}).get("transform", {}))
    location, rotation, scale = root.matrix_world.decompose()
    euler = rotation.to_euler("XYZ")
    uniform = sum(abs(float(value)) for value in scale) / 3.0
    offset = (location - anchor.translation) * 100.0
    return {
        "scale": uniform * 100.0,
        "right": float(offset.x), "forward": float(offset.y), "up": float(offset.z),
        "pitch": math.degrees(euler.x), "roll": math.degrees(euler.y),
        "yaw": math.degrees(euler.z),
    }


def normalize_placement_root():
    root = state.get("placement_root")
    previous = state.get("placement_last")
    if root is None or previous is None or not matrix_changed(root.matrix_world, previous):
        return False
    location, rotation, scale = root.matrix_world.decompose()
    _old_location, _old_rotation, old_scale = previous.decompose()
    old_uniform = max(0.001, sum(abs(float(value)) for value in old_scale) / 3.0)
    ratios = [abs(float(scale[i])) / max(0.001, abs(float(old_scale[i]))) for i in range(3)]
    factor = max(ratios, key=lambda value: abs(value - 1.0))
    uniform = max(0.001, min(10.0, old_uniform * factor))
    normalized = (Matrix.Translation(location) @ rotation.to_matrix().to_4x4() @
                  Matrix.Scale(uniform, 4))
    delta = normalized @ previous.inverted()
    root.matrix_world = normalized
    for _key, obj in iter_controls():
        obj.matrix_world = delta @ obj.matrix_world
    bpy.context.view_layer.update()
    state["placement_last"] = root.matrix_world.copy()
    for key, obj in iter_controls():
        state["last"][key] = obj.matrix_world.copy()
    state["message"] = "人物全体の配置を変更しました。アプリへ反映してください。"
    mark_dirty()
    return True


def select_elbow_control(side):
    if not current_arm():
        return False
    obj = state["controls"].get((side, "elbow"))
    if obj is None:
        return False
    scene = bpy.context.scene
    scene.passenger_edit_target = "ARMS"
    scene.passenger_gizmo_mode = "MOVE"
    if not select_control(obj):
        return False
    configure_gizmo_mode()
    state["message"] = ("左" if side == "left" else "右") + "肘を選択しました。移動ハンドルで調整してください。"
    return True


def set_elbow_visibility(select_first=False):
    show = bool(getattr(bpy.context.scene, "passenger_show_elbows", False))
    active = bpy.context.view_layer.objects.active
    side = active.get("passenger_arm_side") if active else None
    hidden_active = False
    for (_side, role), obj in state["controls"].items():
        if role == "elbow":
            obj.hide_viewport = not show
            obj.hide_set(not show)
            obj.show_name = show
            hidden_active |= not show and obj == active
    if show and select_first:
        sides = [side] if (side, "elbow") in state["controls"] else state["active_sides"]
        if sides:
            select_elbow_control(sides[0])
    elif hidden_active:
        select_edit_target()


def set_finger_visibility(select_first=False):
    scene = bpy.context.scene
    show = bool(getattr(scene, "passenger_show_fingers", False))
    selected_side = getattr(scene, "passenger_finger_side", "left")
    selected_finger = getattr(scene, "passenger_finger_name", "index")
    visible = []
    for (side, finger, _joint), obj in state["finger_controls"].items():
        enabled = show and side == selected_side and finger == selected_finger
        obj.hide_set(not enabled)
        obj.hide_viewport = not enabled
        if enabled:
            visible.append(obj)
    if show:
        scene.passenger_edit_target = "ARMS"
        scene.passenger_gizmo_mode = "ROTATE"
    if select_first and visible:
        select_control(visible[0])


def show_elbows_changed(_scene, _context):
    if state["setting"] or not current_arm():
        return
    set_elbow_visibility(select_first=True)


def finger_selection_changed(_scene, _context):
    if state["setting"] or not current_arm():
        return
    set_finger_visibility(select_first=True)


def auxiliary_bones(_scene, _context):
    return state.get("aux_choices", []) or [("", "登録なし", "調整行を追加してください")]


def auxiliary_transform(values):
    translation = Vector(tuple(values.get("translation", {}).get(axis, 0) for axis in "xyz"))
    rotation = Euler(tuple(math.radians(values.get(axis, 0)) for axis in "xyz"), "XYZ")
    return Matrix.Translation(translation) @ rotation.to_matrix().to_4x4()


def apply_auxiliary_values():
    for name, values in state['aux'].items():
        bone = state['arm'].pose.bones.get(name)
        if bone and name in state['neutral']:
            bone.matrix_basis = corrected_pose(state['neutral'][name], values)
    bpy.context.view_layer.update()


def select_auxiliary(_scene=None, _context=None):
    if state['setting'] or state.get('registering_aux') or not current_arm():
        return
    select_bone_for_registration()
    name = getattr(bpy.context.scene, 'passenger_aux_bone', '')
    if name in state['arm'].data.bones:
        for bone in state['arm'].data.bones:
            bone.select = bone.name == name
        state['arm'].data.bones.active = state['arm'].data.bones[name]


def solve_auxiliary(name):
    arm = state["arm"]
    control = state.get("aux_control")
    if not control or control.get("passenger_aux_bone") != name:
        return
    bone = arm.pose.bones[name]
    original = arm.matrix_world @ bone.matrix
    # The handle edits location and orientation, never inherited bone scale.
    requested = Matrix.LocRotScale(control.matrix_world.translation,
                                   control.matrix_world.to_quaternion(), original.to_scale())
    parent = bone.parent
    kwargs = ({"parent_matrix": parent.matrix, "parent_matrix_local": parent.bone.matrix_local}
              if parent else {})
    bone.matrix_basis = bone.bone.convert_local_to_pose(
        arm.matrix_world.inverted() @ requested, bone.bone.matrix_local, invert=True, **kwargs)
    bpy.context.view_layer.update()
    relative = state["aux_baseline"][name].inverted() @ bone.matrix_basis
    euler = relative.to_euler("XYZ")
    values = normalized_bone_adjustment({"bone": name,
        **{axis: math.degrees(value) for axis, value in zip("xyz", euler)},
        "translation": dict(zip("xyz", relative.translation))})
    values.pop("bone")
    state["aux"][name] = values
    bone.matrix_basis = state["aux_baseline"][name] @ auxiliary_transform(values)
    bpy.context.view_layer.update()
    actual = arm.matrix_world @ bone.matrix
    set_object_transform(control, actual.translation, actual.to_quaternion().to_matrix())
    state["message"] = name + "の回転・移動を変更しました。アプリへ反映してください。"


def reset_auxiliary():
    name = getattr(bpy.context.scene, 'passenger_aux_bone', '')
    if name not in state['aux'] or not current_arm():
        return
    state['arm'].pose.bones[name].matrix_basis = state['neutral'][name].copy()
    bpy.context.view_layer.update()
    track_direct_edits()
    mark_dirty()


def select_bone_for_registration():
    arm = current_arm()
    if state["setting"] or arm is None:
        raise ValueError("人物の読み込みが完了していません。プレビューを更新してください。")
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.context.object.hide_viewport = False
        bpy.context.object.hide_set(False)
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    arm.hide_set(False)
    arm.hide_viewport = False
    arm.hide_select = False
    arm.show_in_front = True
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.overlay.show_overlays = True
                if space.local_view:
                    arm.local_view_set(space, True)
    bpy.ops.object.mode_set(mode="POSE")
    arm.data.layers = [True] * 32
    for bone in arm.data.bones:
        bone.hide = False
        bone.hide_select = False
    for bone in arm.pose.bones:
        bone.lock_location = (False, False, False)
        bone.lock_rotation = (False, False, False)
        bone.lock_rotation_w = False
        bone.lock_scale = (True, True, True)
    state["message"] = "ボーンを選んで回転・移動し、アプリへ反映してください。変更した全ボーンを自動登録します。"


def register_selected_auxiliary(context):
    # Retained only for old scripts; the panel no longer needs registration.
    arm = current_arm()
    bone = context.active_pose_bone
    if not arm or context.object != arm or context.mode != 'POSE' or not bone:
        raise ValueError('人物のボーンを選んでください。')
    track_direct_edits()
    state['registered'].add(bone.name)
    collect_adjustments()


def reset_arm_matrices():
    arm, mapping = state["arm"], state["mapping"]
    for side in state["active_sides"]:
        for key in (side + "UpperArm", side + "LowerArm", side + "Hand"):
            arm.pose.bones[mapping[key]].matrix = state["baseline"][key].copy()
            # PoseBone.matrix uses the evaluated parent to derive its local
            # transform. Update the parent before assigning its child.
            bpy.context.view_layer.update()
    for name, basis in state["finger_baseline"].items():
        bone = arm.pose.bones.get(name)
        if bone is not None:
            bone.matrix_basis = Matrix(basis)
    bpy.context.view_layer.update()


def moved_controls():
    changed = []
    for key, obj in iter_controls():
        previous = state["last"].get(key)
        if previous is not None and matrix_changed(obj.matrix_world, previous):
            changed.append(key)
    return changed


def wrist_values_from_control(side, obj):
    solved = state["results"].get(side, {})
    frame_values = solved.get("auto_frame")
    if not frame_values:
        return state["hands"].get(side, {}).get("rotation", {})
    frame = Matrix(frame_values)
    local = frame.transposed() @ object_orientation(obj)
    angles = local.to_euler("XYZ")
    return wrist_rotation_values({
        "bend_deg": math.degrees(angles.x),
        "side_deg": math.degrees(angles.y),
        "twist_deg": math.degrees(angles.z),
    })


def mirrored_wrist_rotation(arm, mapping, source, other, rotation):
    """Mirror the visible wrist rotation across the character centre plane."""
    values = wrist_rotation_values(rotation)
    source_result = state["results"].get(source, {})
    other_result = state["results"].get(other, {})
    if not source_result.get("auto_frame") or not other_result.get("auto_frame"):
        return values
    source_frame = Matrix(source_result["auto_frame"])
    other_frame = Matrix(other_result["auto_frame"])
    source_local = Euler(tuple(math.radians(values[key]) for key in
                               ("bend_deg", "side_deg", "twist_deg")), "XYZ").to_matrix()
    source_world_delta = source_frame @ source_local @ source_frame.transposed()
    right = character_frame(arm, mapping)[0].normalized()
    reflection = Matrix.Identity(3)
    for row in range(3):
        for column in range(3):
            reflection[row][column] -= 2.0 * right[row] * right[column]
    mirrored_world_delta = reflection @ source_world_delta @ reflection
    mirrored_local = other_frame.transposed() @ mirrored_world_delta @ other_frame
    angles = mirrored_local.to_euler("XYZ")
    return wrist_rotation_values({
        "bend_deg": math.degrees(angles.x),
        "side_deg": math.degrees(angles.y),
        "twist_deg": math.degrees(angles.z),
    })


def finger_values_from_control(side, finger, joint, obj):
    frame_info = state["finger_frames"].get(side, {}).get(finger, {}).get(joint)
    if not frame_info:
        return state["fingers"][side][finger][joint], False
    frame = Matrix(frame_info["matrix"])
    local = frame.transposed() @ object_orientation(obj)
    euler = local.to_euler("XYZ")
    raw = {"bend_deg": math.degrees(euler.x),
           "spread_deg": math.degrees(euler.y),
           "twist_deg": math.degrees(euler.z)}
    clamped = clamp_finger_angles(finger, joint, raw)
    limited = any(abs(raw[key] - clamped[key]) > 0.01 for key in raw)
    return clamped, limited



def arm_region(side):
    return {state['mapping'][side + key] for key in ('UpperArm', 'LowerArm', 'Hand')
            if side + key in state['mapping']}


def finger_region(side, finger):
    return set(finger_chains(state['arm'])[side][finger].values())


def validate_bone_edits():
    arm = state['arm']
    if arm.mode == 'EDIT':
        # Flush Edit Mode data before comparing; preserve the edited copy.
        bpy.ops.object.mode_set(mode='POSE')
    current = rest_snapshot(arm)
    changed = set(current) ^ set(state['rest'])
    for name in current.keys() & state['rest'].keys():
        before, after = state['rest'][name], current[name]
        if (before['parent'] != after['parent'] or abs(before['length'] - after['length']) > 1e-6 or
                matrix_changed(Matrix(before['matrix']), Matrix(after['matrix']), 1e-6)):
            changed.add(name)
    scaled = [b.name for b in arm.pose.bones if b.name in state['neutral_scales'] and
              (b.scale - Vector(state['neutral_scales'][b.name])).length > 1e-6]
    if changed or scaled:
        details = []
        if changed:
            details.append('骨の基準形状・親子関係・追加/削除: ' + '、'.join(sorted(changed)))
        if scaled:
            details.append('スケール: ' + '、'.join(scaled))
        raise ValueError('回転・移動以外の変更を戻してから反映してください。' + ' / '.join(details))


def rest_snapshot(arm):
    return {b.name: {'parent': b.parent.name if b.parent else None, 'length': b.length,
                     'matrix': [list(row) for row in b.matrix_local]} for b in arm.data.bones}


def collect_adjustments():
    aux = {}
    for bone in state['arm'].pose.bones:
        row = pose_delta(bone.name, state['neutral'][bone.name], bone.matrix_basis)
        if row is None and bone.name in state['registered']:
            row = {'bone': bone.name, 'x': 0.0, 'y': 0.0, 'z': 0.0}
        if row:
            name = row.pop('bone')
            aux[name] = row
    state['aux'] = aux
    state['aux_choices'] = [(name, name, '') for name in aux]


def counterpart_pairs():
    pairs = []
    mapping = state['mapping']
    for key in ('UpperArm', 'LowerArm', 'Hand'):
        pairs.append((mapping.get('left'+key), mapping.get('right'+key)))
    chains = finger_chains(state['arm'])
    for finger in FINGER_NAMES:
        for joint in FINGER_JOINTS:
            pairs.append((chains['left'][finger].get(joint), chains['right'][finger].get(joint)))
    return pairs


def mirror_direct(source, target):
    arm = state['arm']
    row = pose_delta(source, state['neutral'][source], arm.pose.bones[source].matrix_basis)
    if row is None:
        arm.pose.bones[target].matrix_basis = state['neutral'][target].copy()
        return
    # Include the posed parent and Blender's inheritance rules. Rest frames
    # alone drift on rigs with asymmetric shoulders or a bent forearm.
    normal = arm.matrix_world.to_3x3().inverted() @ character_frame(arm, state['mapping'])[0]
    normal.normalize()
    reflection = Matrix.Identity(3)
    for r in range(3):
        for c in range(3):
            reflection[r][c] -= 2 * normal[r] * normal[c]
    def convert(bone, matrix, invert=False):
        parent = ({'parent_matrix': bone.parent.matrix,
                   'parent_matrix_local': bone.parent.bone.matrix_local}
                  if bone.parent else {})
        return bone.bone.convert_local_to_pose(matrix, bone.bone.matrix_local,
                                               invert=invert, **parent)

    src, dst = arm.pose.bones[source], arm.pose.bones[target]
    src_neutral = convert(src, state['neutral'][source])
    dst_neutral = convert(dst, state['neutral'][target])
    src_pose = convert(src, src.matrix_basis)
    rotation = src_pose.to_quaternion().to_matrix() @ src_neutral.to_quaternion().to_matrix().transposed()
    dst_rotation = reflection @ rotation @ reflection @ dst_neutral.to_quaternion().to_matrix()
    dst_location = dst_neutral.translation + reflection @ (src_pose.translation - src_neutral.translation)
    posed = Matrix.LocRotScale(dst_location, dst_rotation.to_quaternion(), dst_neutral.to_scale())
    local = convert(dst, posed, invert=True)
    dst.matrix_basis = Matrix.LocRotScale(local.translation, local.to_quaternion(),
                                         state['neutral'][target].to_scale())
    # The next mirrored child must see this parent's newly posed matrix.
    bpy.context.view_layer.update()


def track_direct_edits():
    validate_bone_edits()
    arm = state['arm']
    changed = {b.name for b in arm.pose.bones if b.name in state['pose_last'] and
               matrix_changed(b.matrix_basis, state['pose_last'][b.name], 1e-8)}
    if not changed:
        return
    if bpy.context.scene.passenger_arm_linked:
        for left, right in counterpart_pairs():
            if left in changed and right in changed:
                continue
            source = left if left in changed else right if right in changed else None
            target = right if source == left else left
            if source and target and target in arm.pose.bones:
                mirror_direct(source, target)
            elif source:
                state['message'] = source + 'の反対側の骨がありません。編集した側を保持します。'
    bpy.context.view_layer.update()
    collect_adjustments()
    state['pose_last'] = pose_snapshot(arm)
    mark_dirty()


def current_control():
    return normalized_arm_control({'mode': ARM_CONTROL_TARGETS,
        'linked': bool(bpy.context.scene.passenger_arm_linked), 'hands': state['hands'],
        'elbows': state['elbows'], 'fingers': state['fingers'], 'palm_mode': 'thigh'})


def remember_control_state():
    # Scene data follows Blender Undo; Python dictionaries do not.
    bpy.context.scene['passenger_direct_control'] = json.dumps(current_control())


@bpy.app.handlers.persistent
def pose_undo_done(_unused):
    if state.get('context') and not state['setting']:
        state['undo_pending'] = True


def restore_after_undo():
    visible = pose_snapshot(state['arm'])
    raw = bpy.context.scene.get('passenger_direct_control', '')
    if raw:
        control = normalized_arm_control(json.loads(raw))
        state.update(hands=control['hands'], elbows=control['elbows'], fingers=control['fingers'])
        rebuild_neutral()
    restore_pose(state['arm'], visible)
    bpy.context.view_layer.update()
    collect_adjustments()
    sync_controls()
    state['pose_last'] = pose_snapshot(state['arm'])
    state['undo_pending'] = False
    mark_dirty()


def rebuild_neutral():
    arm = state['arm']
    project = copy.deepcopy(state['context']['pose_project'])
    project['arm_control'] = current_control()
    project['pose']['arm'] = project['pose']['elbow'] = 0.0
    project['wrist_offsets'] = {}
    previous_world = arm.matrix_world.copy()
    try:
        arm.matrix_world = Matrix(state['context']['source_world'])
        bpy.context.view_layer.update()
        fit, fingers, before = procedural_pose(arm, state['mapping'], project, state['source_pose'])
        state['neutral'] = pose_snapshot(arm)
        state['neutral_scales'] = {bone.name: tuple(bone.scale) for bone in arm.pose.bones}
        state['finger_baseline'] = before
        state['aux_baseline'] = state['neutral']
    finally:
        arm.matrix_world = previous_world
        bpy.context.view_layer.update()
    # Frames returned by the calculation precede placement. Obtain placed
    # solver frames by recalculating arms only, then restore the exact neutral.
    saved = pose_snapshot(arm)
    for side in state['active_sides']:
        target = hand_target_world(arm, state['mapping'], side, state['hands'][side])
        state['results'][side] = solve_arm_target(arm, state['mapping'], side, target,
             state['elbows'][side], 'thigh', state['hands'][side].get('rotation'))
    restore_pose(arm, before)
    bpy.context.view_layer.update()
    fingers = apply_finger_pose(arm, state['mapping'], state['fingers'])
    state['finger_frames'] = fingers['control_frames']
    restore_pose(arm, saved)
    bpy.context.view_layer.update()


def sync_controls():
    arm, mapping = state['arm'], state['mapping']
    for side in state['active_sides']:
        hand = state['controls'][(side, 'hand')]
        actual = arm.matrix_world @ arm.pose.bones[mapping[side+'Hand']].matrix
        set_object_transform(hand, actual.translation, Matrix(state['results'][side]['hand_orientation']))
        state['controls'][(side, 'elbow')].location = pose_point(arm, mapping, side+'LowerArm')
    for key, obj in state['finger_controls'].items():
        side, finger, joint = key
        info = state['finger_frames'].get(side, {}).get(finger, {}).get(joint)
        if info:
            angles = state['fingers'][side][finger][joint]
            orientation = Matrix(info['matrix']) @ Euler(tuple(math.radians(angles[n]) for n in
                    ('bend_deg', 'spread_deg', 'twist_deg')), 'XYZ').to_matrix()
            set_object_transform(obj, info['location'], orientation)
    bpy.context.view_layer.update()
    for key, obj in iter_controls():
        state['last'][key] = obj.matrix_world.copy()


def solve_controls(force=False, replace_names=()):
    arm = current_arm()
    if arm is None or state['setting']:
        return
    bpy.context.view_layer.update()
    if state.get('undo_pending'):
        validate_bone_edits()
        restore_after_undo()
        return
    track_direct_edits()
    if normalize_placement_root():
        return
    changed = moved_controls()
    if not force and not changed:
        return
    state['setting'] = True
    try:
        scene, mapping = bpy.context.scene, state['mapping']
        # Work on the neutral pose while interpreting dedicated controls.
        restore_pose(arm, state['neutral'])
        bpy.context.view_layer.update()
        cleared = set(replace_names)
        hand_changes = [k[1] for k in changed if k[0] == 'arm' and k[2] == 'hand']
        elbow_changes = [k[1] for k in changed if k[0] == 'arm' and k[2] == 'elbow' and scene.passenger_show_elbows]
        for side in hand_changes:
            obj = state['controls'][(side, 'hand')]
            if scene.passenger_gizmo_mode == 'ROTATE':
                rotation = wrist_values_from_control(side, obj)
                target = hand_target_world(arm, mapping, side, state['hands'][side])
                obj.location = target
            else:
                rotation = state['hands'][side].get('rotation', {})
                target = obj.location.copy()
            state['hands'][side] = hand_target_values(arm, mapping, side, target, rotation)
        if scene.passenger_arm_linked and len(state['active_sides']) == 2 and hand_changes:
            active = bpy.context.view_layer.objects.active
            source = active.get('passenger_arm_side') if active and active.get('passenger_arm_side') in hand_changes else hand_changes[-1]
            other = 'right' if source == 'left' else 'left'
            state['hands'][other] = copy.deepcopy(state['hands'][source])
            state['hands'][other]['rotation'] = mirrored_wrist_rotation(arm, mapping, source, other, state['hands'][source].get('rotation'))
        for side in elbow_changes:
            automatic = Vector(state['results'][side]['automatic_elbow'])
            offsets = elbow_offset_values(arm, mapping, side, state['controls'][(side, 'elbow')].location - automatic)
            state['elbows'][side] = {'auto': False, **offsets}
        if scene.passenger_arm_linked and len(state['active_sides']) == 2 and elbow_changes:
            active = bpy.context.view_layer.objects.active
            source = active.get('passenger_arm_side') if active and active.get('passenger_arm_side') in elbow_changes else elbow_changes[-1]
            other = 'right' if source == 'left' else 'left'
            state['elbows'][other] = copy.deepcopy(state['elbows'][source])
        affected_sides = set(hand_changes + elbow_changes)
        if scene.passenger_arm_linked and affected_sides:
            affected_sides.update(state['active_sides'])
        for side in affected_sides:
            cleared.update(arm_region(side))
        for key in changed:
            if key[0] != 'finger':
                continue
            _, side, finger, joint = key
            values, _limited = finger_values_from_control(side, finger, joint, state['finger_controls'][(side, finger, joint)])
            state['fingers'][side][finger][joint] = values
            cleared.update(finger_region(side, finger))
            if scene.passenger_arm_linked:
                other = 'right' if side == 'left' else 'left'
                state['fingers'][other][finger][joint] = copy.deepcopy(values)
                cleared.update(finger_region(other, finger))
        for name in cleared:
            state['aux'].pop(name, None)
        rebuild_neutral()
        apply_auxiliary_values()
        sync_controls()
        remember_control_state()
        state['pose_last'] = pose_snapshot(arm)
        collect_adjustments()
        state['message'] = 'ボーン・手・肘・指を調整し、アプリへ反映してください。'
        mark_dirty()
    finally:
        state['setting'] = False


def reset_to_thigh():
    arm, mapping = state["arm"], state["mapping"]
    skeleton_height = max(0.01, pose_point(arm, mapping, "head", True).z - min(
        pose_point(arm, mapping, "leftFoot").z, pose_point(arm, mapping, "rightFoot").z))
    state["setting"] = True
    try:
        for side in state["active_sides"]:
            values = default_hand_values(arm, mapping, side, skeleton_height)
            state["hands"][side] = values
            state["elbows"][side] = {"auto": True}
            state["controls"][(side, "hand")].location = hand_target_world(
                arm, mapping, side, values)
    finally:
        state["setting"] = False
    solve_controls(force=True, replace_names=set().union(*(arm_region(s) for s in state['active_sides'])))
    mark_dirty()


def reanchor_hand_controls():
    """Put detached hand controls back on the currently posed wrists."""
    arm, mapping = state["arm"], state["mapping"]
    state["setting"] = True
    try:
        for side in state["active_sides"]:
            wrist = pose_point(arm, mapping, side + "Hand")
            rotation = state["hands"][side].get("rotation", {})
            state["hands"][side] = hand_target_values(
                arm, mapping, side, wrist, rotation)
            orientation = state["results"].get(side, {}).get("hand_orientation")
            set_object_transform(state["controls"][(side, "hand")], wrist,
                                 Matrix(orientation) if orientation else None)
    finally:
        state["setting"] = False
    solve_controls(force=True)
    mark_dirty()
    state["message"] = "手ハンドルを現在の手首位置へ戻しました。"


def reset_selected_finger():
    scene = bpy.context.scene
    side, finger = scene.passenger_finger_side, scene.passenger_finger_name
    defaults = new_finger_pose()
    state["fingers"][side][finger] = copy.deepcopy(defaults[side][finger])
    if scene.passenger_arm_linked:
        other = "right" if side == "left" else "left"
        state["fingers"][other][finger] = copy.deepcopy(defaults[other][finger])
    sides = state['active_sides'] if scene.passenger_arm_linked else [side]
    solve_controls(force=True, replace_names=set().union(*(finger_region(s, finger) for s in sides)))
    mark_dirty()


def reset_all_fingers():
    state["fingers"] = new_finger_pose()
    solve_controls(force=True, replace_names=set().union(*(finger_region(s, f) for s in state['active_sides'] for f in FINGER_NAMES)))
    mark_dirty()


def reset_placement():
    root = state.get("placement_root")
    anchor = state.get("placement_anchor")
    values = state.get("context", {}).get("transform", {})
    if root is None or anchor is None or not values:
        return
    scale = float(values.get("scale", 100.0)) / 100.0
    offset = Vector((float(values.get("right", 0.0)),
                     float(values.get("forward", 0.0)),
                     float(values.get("up", 8.0)))) / 100.0
    rotation = Euler(tuple(math.radians(float(values.get(key, 0.0)))
                           for key in ("pitch", "roll", "yaw")), "XYZ").to_matrix().to_4x4()
    previous = root.matrix_world.copy()
    target = (Matrix.Translation(anchor.translation + offset) @ rotation @ Matrix.Scale(scale, 4))
    delta = target @ previous.inverted()
    root.matrix_world = target
    for _key, obj in iter_controls():
        obj.matrix_world = delta @ obj.matrix_world
    bpy.context.view_layer.update()
    state["placement_last"] = root.matrix_world.copy()
    for key, obj in iter_controls():
        state["last"][key] = obj.matrix_world.copy()
    state["message"] = "人物全体の配置をプレビュー開始時へ戻しました。"
    mark_dirty()


def result_payload():
    context = state["context"]
    control = normalized_arm_control({
        "mode": ARM_CONTROL_TARGETS,
        "linked": bool(bpy.context.scene.passenger_arm_linked),
        "hands": state["hands"], "elbows": state["elbows"],
        "fingers": state["fingers"], "palm_mode": "thigh",
    })
    track_direct_edits()
    return {"schema_version": 5, "revision": time.time_ns(),
            "preview_id": context["preview_id"],
            "review_signature": context.get("review_signature", ""),
            "vehicle_key": context.get("vehicle_key", ""),
            "model": context.get("model", ""), "arm_control": control,
            "transform": placement_transform_values(),
            "bone_adjustment_mode": BONE_ADJUSTMENT_DELTA,
            "bone_adjustments": [{"bone": name, **angles} for name, angles in state["aux"].items()]}


class PASSENGER_OT_select_edit_target(bpy.types.Operator):
    bl_idname = "passenger.select_edit_target"
    bl_label = "編集対象を選択"
    target: bpy.props.EnumProperty(items=(("PERSON", "人物全体", "人物全体の配置"),
                                         ("ARMS", "腕・指", "手ハンドル"),
                                         ("AUX", "補助", "髪・しっぽ・耳・服")))

    def execute(self, context):
        if state["setting"] or not current_arm():
            self.report({"WARNING"}, "人物の読み込みが完了していません。")
            return {"CANCELLED"}
        context.scene.passenger_edit_target = self.target
        # Enum update callbacks alone cannot reselect an unchanged target.
        if not select_edit_target():
            self.report({"WARNING"}, "この編集対象のハンドルを利用できません。")
            return {"CANCELLED"}
        configure_gizmo_mode()
        return {"FINISHED"}


class PASSENGER_OT_select_elbow(bpy.types.Operator):
    bl_idname = "passenger.select_elbow"
    bl_label = "肘ハンドルを選択"
    side: bpy.props.EnumProperty(items=(("left", "左肘", "左肘を調整"),
                                       ("right", "右肘", "右肘を調整")))

    def execute(self, context):
        if not context.scene.passenger_show_elbows:
            context.scene.passenger_show_elbows = True
        if not select_elbow_control(self.side):
            self.report({"WARNING"}, "この側の腕の骨が不足しています。")
            return {"CANCELLED"}
        return {"FINISHED"}


class PASSENGER_OT_reset_auxiliary(bpy.types.Operator):
    bl_idname = "passenger.reset_auxiliary"
    bl_label = "選択ボーンを戻す"

    def execute(self, _context):
        reset_auxiliary()
        return {"FINISHED"}


class PASSENGER_OT_select_auxiliary_bone(bpy.types.Operator):
    bl_idname = "passenger.select_auxiliary_bone"
    bl_label = "ボーンを選択"

    def execute(self, context):
        try:
            select_bone_for_registration()
        except ValueError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class PASSENGER_OT_register_auxiliary(bpy.types.Operator):
    bl_idname = "passenger.register_auxiliary"
    bl_label = "選択ボーンを調整に追加"

    def execute(self, context):
        try:
            register_selected_auxiliary(context)
        except ValueError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class PASSENGER_OT_reset_placement(bpy.types.Operator):
    bl_idname = "passenger.reset_placement"
    bl_label = "人物全体の配置を戻す"
    bl_description = "人物全体の位置・回転・Scaleをプレビュー開始時へ戻します"

    def execute(self, _context):
        reset_placement()
        return {"FINISHED"}


class PASSENGER_OT_reset_arms(bpy.types.Operator):
    bl_idname = "passenger.reset_arm_targets"
    bl_label = "太もも上へ戻す"
    bl_description = "左右の手を自動計算した太もも上の位置と向きへ戻します"

    def execute(self, _context):
        reset_to_thigh()
        return {"FINISHED"}


class PASSENGER_OT_reanchor_hand_controls(bpy.types.Operator):
    bl_idname = "passenger.reanchor_hand_controls"
    bl_label = "手ハンドルを手首へ戻す"
    bl_description = "腕の姿勢を保ったまま、外れた手ハンドルを現在の手首位置へ戻します"

    def execute(self, _context):
        reanchor_hand_controls()
        return {"FINISHED"}


class PASSENGER_OT_reset_selected_finger(bpy.types.Operator):
    bl_idname = "passenger.reset_selected_finger"
    bl_label = "選択した指を戻す"

    def execute(self, _context):
        reset_selected_finger()
        return {"FINISHED"}


class PASSENGER_OT_reset_all_fingers(bpy.types.Operator):
    bl_idname = "passenger.reset_all_fingers"
    bl_label = "全指を戻す"

    def execute(self, _context):
        reset_all_fingers()
        return {"FINISHED"}


class PASSENGER_OT_apply_arms(bpy.types.Operator):
    bl_idname = "passenger.apply_arm_targets"
    bl_label = "アプリへ反映"
    bl_description = "人物全体の配置と腕・手首・指をアプリへ送り、正式なプレビューを再生成します"

    def execute(self, _context):
        try:
            solve_controls()
            payload = result_payload()
        except ValueError as exc:
            mark_dirty()
            state["message"] = str(exc)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        destination_value = state["context"].get("result_path", "") if state["context"] else ""
        if not destination_value:
            self.report({"ERROR"}, "反映先が設定されていません。")
            return {"CANCELLED"}
        atomic_json(Path(destination_value), payload)
        state['registered'].update(state['aux'])
        state["dirty"] = False
        signal_viewer("dirty_path", {"dirty": False})
        state["message"] = "アプリへ反映しました。正式なプレビューを再生成します。"
        self.report({"INFO"}, state["message"])
        return {"FINISHED"}


class PASSENGER_PT_arm_controls(bpy.types.Panel):
    bl_label = "助手席ポーズ"
    bl_idname = "PASSENGER_PT_arm_controls"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    # Generated previews open the built-in Item tab in Blender 3.6.
    bl_category = "Item"
    bl_order = -100

    def draw(self, context):
        layout = self.layout
        if not current_arm():
            layout.label(text="腕ハンドルを利用できません。", icon="ERROR")
            return
        apply_button = layout.column()
        apply_button.scale_y = 1.5
        apply_button.operator("passenger.apply_arm_targets", icon="CHECKMARK")
        layout.separator()
        layout.label(text="人物全体・腕・指・補助ボーンを調整")
        targets = layout.row(align=True)
        for value, label in (("PERSON", "人物全体"), ("ARMS", "腕・指"), ("AUX", "補助")):
            targets.operator("passenger.select_edit_target", text=label,
                             depress=context.scene.passenger_edit_target == value).target = value
        layout.prop(context.scene, "passenger_gizmo_mode", text="操作", expand=True)
        if context.scene.passenger_edit_target == "PERSON":
            layout.operator("passenger.reset_placement", icon="LOOP_BACK")
            layout.label(text="Scaleは均一に補正されます。")
            layout.separator()
        layout.separator()
        layout.label(text="ボーン直接編集（全車種で共通）")
        layout.operator("passenger.select_auxiliary_bone")
        if state["aux"]:
            layout.prop(context.scene, "passenger_aux_bone", text="ボーン")
            layout.operator("passenger.reset_auxiliary", icon="LOOP_BACK")
            layout.label(text="ボーンの回転・移動を自動登録")
            layout.separator()
        layout.label(text="青: 左手 / 赤: 右手")
        linked_row = layout.row()
        linked_row.prop(context.scene, "passenger_arm_linked", text="左右を連動")
        layout.prop(context.scene, "passenger_show_elbows", text="肘ハンドルを表示")
        if context.scene.passenger_show_elbows:
            row = layout.row(align=True)
            for side, label in (("left", "左肘を選択"), ("right", "右肘を選択")):
                button = row.row(align=True)
                button.enabled = side in state["active_sides"]
                button.operator("passenger.select_elbow", text=label).side = side
        layout.prop(context.scene, "passenger_show_fingers", text="指ハンドルを表示")
        if context.scene.passenger_show_fingers:
            row = layout.row(align=True)
            row.prop(context.scene, "passenger_finger_side", text="")
            row.prop(context.scene, "passenger_finger_name", text="")
            reset = layout.row(align=True)
            reset.operator("passenger.reset_selected_finger")
            reset.operator("passenger.reset_all_fingers")
            missing = state["missing_fingers"].get(
                (context.scene.passenger_finger_side, context.scene.passenger_finger_name), [])
            if missing:
                layout.label(text="不足: " + "、".join(JOINT_LABELS[j] for j in missing), icon="ERROR")
        action_row = layout.column()
        action_row.enabled = bool(state["active_sides"])
        action_row.operator("passenger.reanchor_hand_controls")
        action_row.operator("passenger.reset_arm_targets", icon="LOOP_BACK")
        for side, missing in state["missing_sides"].items():
            label = "左" if side == "left" else "右"
            layout.label(text=label + "腕は無効: " + ", ".join(BONES[key] for key in missing), icon="ERROR")
        layout.separator()
        for part in [state["message"][i:i + 28] for i in range(0, len(state["message"]), 28)]:
            layout.label(text=part)


def register_ui():
    classes = (PASSENGER_OT_select_edit_target, PASSENGER_OT_reset_placement, PASSENGER_OT_reset_arms, PASSENGER_OT_reanchor_hand_controls,
               PASSENGER_OT_reset_selected_finger,
               PASSENGER_OT_reset_all_fingers, PASSENGER_OT_select_elbow,
               PASSENGER_OT_reset_auxiliary, PASSENGER_OT_select_auxiliary_bone,
               PASSENGER_OT_register_auxiliary, PASSENGER_OT_apply_arms,
               PASSENGER_PT_arm_controls)
    for cls in classes:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            pass
    if not hasattr(bpy.types.Scene, "passenger_arm_linked"):
        bpy.types.Scene.passenger_arm_linked = bpy.props.BoolProperty(name="左右を連動", default=True)
    if not hasattr(bpy.types.Scene, "passenger_gizmo_mode"):
        bpy.types.Scene.passenger_gizmo_mode = bpy.props.EnumProperty(
            name="操作", items=(("MOVE", "移動", "位置を調整"),
                                ("ROTATE", "回転", "向きを調整"),
                                ("SCALE", "Scale", "大きさを均一に調整")),
            default="MOVE", update=gizmo_mode_changed)
    if not hasattr(bpy.types.Scene, "passenger_edit_target"):
        bpy.types.Scene.passenger_edit_target = bpy.props.EnumProperty(
            name="編集対象", items=(("PERSON", "人物全体", "人物全体の配置を調整"),
                                    ("ARMS", "腕・指", "腕・手首・指を調整"),
                                    ("AUX", "補助", "髪・しっぽ・耳・服を調整")),
            default="PERSON", update=edit_target_changed)
    if not hasattr(bpy.types.Scene, "passenger_aux_bone"):
        bpy.types.Scene.passenger_aux_bone = bpy.props.EnumProperty(
            name="補助ボーン", items=auxiliary_bones, update=select_auxiliary)
    if not hasattr(bpy.types.Scene, "passenger_show_elbows"):
        bpy.types.Scene.passenger_show_elbows = bpy.props.BoolProperty(
            name="肘ハンドルを表示", default=False, update=show_elbows_changed)
    if not hasattr(bpy.types.Scene, "passenger_show_fingers"):
        bpy.types.Scene.passenger_show_fingers = bpy.props.BoolProperty(
            name="指ハンドルを表示", default=False, update=finger_selection_changed)
    if not hasattr(bpy.types.Scene, "passenger_finger_side"):
        bpy.types.Scene.passenger_finger_side = bpy.props.EnumProperty(
            name="手", items=(("left", "左手", ""), ("right", "右手", "")),
            default="left", update=finger_selection_changed)
    if not hasattr(bpy.types.Scene, "passenger_finger_name"):
        bpy.types.Scene.passenger_finger_name = bpy.props.EnumProperty(
            name="指", items=tuple((key, label, "") for key, label in FINGER_LABELS.items()),
            default="index", update=finger_selection_changed)


def setup_controls():
    raw = bpy.context.scene.get("passenger_arm_context", "")
    if not raw:
        state.update(context=None, arm=None, message="このプレビューには腕調整情報がありません。")
        return
    context = json.loads(raw)
    if not all(key in context for key in ("source_pose", "source_world", "pose_project")):
        raise ValueError("この旧プレビューは直接編集に対応していません。アプリからプレビューを再生成してください。")
    arm = bpy.data.objects.get(context.get("armature", ""))
    placement_root = bpy.data.objects.get(context.get("placement_root", ""))
    placement_anchor = Matrix(context.get("placement_anchor", Matrix.Identity(4)))
    mapping = context.get("mapping", {})
    required = [side + key for side in ("left", "right")
                for key in ("UpperLeg", "LowerLeg", "Foot")]
    required.extend(("hips", "head"))
    missing = [key for key in required if key not in mapping or not arm or mapping[key] not in arm.pose.bones]
    if missing:
        state.update(context=context, arm=None, message="必要な骨がありません: " + ", ".join(missing))
        return
    active_sides, missing_sides = [], {}
    for side in ("left", "right"):
        side_keys = [side + key for key in ("UpperArm", "LowerArm", "Hand")]
        side_missing = [key for key in side_keys if key not in mapping or mapping[key] not in arm.pose.bones]
        if side_missing:
            missing_sides[side] = side_missing
        else:
            active_sides.append(side)
    previous = bpy.data.collections.get("Passenger Pose Controls")
    if previous:
        for obj in list(previous.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.collections.remove(previous)
    collection = bpy.data.collections.new("Passenger Pose Controls")
    bpy.context.scene.collection.children.link(collection)
    control = normalized_arm_control(context.get("arm_control"))
    chains = finger_chains(arm)
    supplied_baseline = context.get("finger_baseline", {})
    finger_baseline = {}
    for side in chains.values():
        for chain in side.values():
            for name in chain.values():
                finger_baseline[name] = supplied_baseline.get(
                    name, [[float(v) for v in row] for row in arm.pose.bones[name].matrix_basis])
    aux = {}
    for row in context.get("bone_adjustments", []):
        if row.get("bone") in arm.pose.bones:
            values = normalized_bone_adjustment(row)
            name = values.pop("bone")
            aux[name] = values
    displayed_pose = pose_snapshot(arm)
    allow_bone_translation(arm, list(arm.data.bones.keys()))
    aux_baseline = {name: Matrix(value) for name, value in context["neutral_pose"].items()}
    state.update(context=context, arm=arm, mapping=mapping, controls={}, finger_controls={},
                 baseline={}, finger_baseline=finger_baseline, last={}, hands={},
                 elbows={}, fingers=copy.deepcopy(control["fingers"]), results={},
                 finger_frames={}, setting=True, active_sides=active_sides,
                 missing_sides=missing_sides, missing_fingers={},
                 placement_root=placement_root, placement_anchor=placement_anchor,
                 placement_last=placement_root.matrix_world.copy() if placement_root else None,
                 aux=aux, aux_baseline=aux_baseline, aux_control=None,
                 aux_choices=[(name, name, "") for name in aux], dirty=False,
                 registered=set(aux), neutral=aux_baseline, pose_last=displayed_pose,
                 source_pose={name: Matrix(value) for name, value in context["source_pose"].items()},
                 rest=rest_snapshot(arm))
    state['undo_pending'] = False
    if context.get('bone_adjustment_mode') == BONE_ADJUSTMENT_DELTA:
        # Empty dedicated targets mean the procedural defaults, not the already
        # corrected wrists.  Infer them from the neutral pose, so a saved hip
        # edit never registers arm corrections merely through parent follow.
        restore_pose(arm, aux_baseline)
        bpy.context.view_layer.update()
    bpy.context.scene.passenger_arm_linked = control["linked"]
    height = max(0.01, pose_point(arm, mapping, "head", True).z - min(
        pose_point(arm, mapping, "leftFoot").z, pose_point(arm, mapping, "rightFoot").z))
    for side in active_sides:
        for key in (side + "UpperArm", side + "LowerArm", side + "Hand"):
            state["baseline"][key] = arm.pose.bones[mapping[key]].matrix.copy()
        hand_position = pose_point(arm, mapping, side + "Hand")
        elbow_position = pose_point(arm, mapping, side + "LowerArm")
        state["controls"][(side, "hand")] = create_control(
            collection, side, "hand", hand_position, height * 0.022)
        state["controls"][(side, "elbow")] = create_control(
            collection, side, "elbow", elbow_position, height * 0.022)
        rotation = control["hands"].get(side, {}).get("rotation", {})
        state["hands"][side] = (copy.deepcopy(control["hands"][side])
                                if control["mode"] == ARM_CONTROL_TARGETS and side in control["hands"] else
                                hand_target_values(arm, mapping, side, hand_position, rotation))
        state["elbows"][side] = control["elbows"].get(side, {"auto": True})
        if control["mode"] != ARM_CONTROL_TARGETS:
            automatic = solve_arm_target(arm, mapping, side, hand_position,
                                         {"auto": True}, "thigh", rotation)
            offsets = elbow_offset_values(
                arm, mapping, side, elbow_position - Vector(automatic["automatic_elbow"]))
            state["elbows"][side] = {"auto": False, **offsets}
            for key in (side + "UpperArm", side + "LowerArm", side + "Hand"):
                arm.pose.bones[mapping[key]].matrix = state["baseline"][key].copy()
            bpy.context.view_layer.update()
    for side in ("left", "right"):
        for finger in FINGER_NAMES:
            chain = chains[side][finger]
            missing_joints = (list(FINGER_JOINTS) if side not in active_sides else
                              [joint for joint in FINGER_JOINTS if joint not in chain])
            if missing_joints:
                state["missing_fingers"][(side, finger)] = missing_joints
            if side not in active_sides:
                continue
            for joint, name in chain.items():
                bone = arm.pose.bones[name]
                state["finger_controls"][(side, finger, joint)] = create_finger_control(
                    collection, side, finger, joint, arm.matrix_world @ bone.head, height * 0.018)
    rebuild_neutral()
    restore_pose(arm, displayed_pose)
    bpy.context.view_layer.update()
    collect_adjustments()
    sync_controls()
    state["pose_last"] = pose_snapshot(arm)
    remember_control_state()
    state["setting"] = False
    if aux:
        bpy.context.scene.passenger_aux_bone = next(iter(aux))
        select_auxiliary()
    set_elbow_visibility()
    set_finger_visibility()
    bpy.context.scene.passenger_edit_target = "PERSON" if placement_root else "ARMS"
    select_edit_target()


def configure_view():
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            space = area.spaces.active
            space.region_3d.view_perspective = "CAMERA"
            space.overlay.show_overlays = True
            space.overlay.show_floor = False
            space.overlay.show_axis_x = False
            space.overlay.show_axis_y = False
            space.overlay.show_axis_z = False
            space.overlay.show_relationship_lines = False
    # Loading a blend from the refresh timer clears the current window context.
    # Sidebar visibility updates need a real window/area in Blender 3.6.
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                with bpy.context.temp_override(window=window, area=area):
                    area.spaces.active.show_region_ui = True
    configure_gizmo_mode()


def apply_from_app(data):
    """Reflect the currently loaded preview without reopening or resetting it."""
    context = state.get("context") or {}
    error = ""
    if (not data.get("request_id") or state["setting"] or not state.get("blend") or
            data.get("preview_id") != context.get("preview_id") or
            Path(data.get("blend", "")).resolve() != Path(state["blend"]).resolve()):
        error = "表示中のBlenderが確認対象と一致しません。現在のプレビューを表示し直してください。"
    else:
        try:
            with view_context():
                result = bpy.ops.passenger.apply_arm_targets()
            if result != {"FINISHED"}:
                error = state["message"]
        except (RuntimeError, ValueError) as exc:
            error = state["message"] if state["dirty"] else str(exc)
    if error:
        state["message"] = error
    signal_viewer("ack_path", {"blend": str(Path(state["blend"]).resolve()) if state["blend"] else "",
                  "apply_request_id": data.get("request_id"), "apply_error": error})


def refresh():
    stamp = None
    try:
        stamp = command.stat().st_mtime_ns
        if stamp != state["mtime"]:
            data = json.loads(command.read_text(encoding="utf-8"))
            if data.get("action") == "apply":
                state["mtime"] = stamp
                apply_from_app(data)
                return 0.08
            path = Path(data["blend"])
            if path.is_file():
                state["setting"] = True
                if stamp != state["loaded_stamp"]:
                    clear_scene_references()
                    state["blend"] = str(path)
                    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=True, use_scripts=False)
                    state["loaded_stamp"] = stamp
                    from io_scs_tools.internals.persistent import loop_check
                    if loop_check.object_data_check in bpy.app.handlers.depsgraph_update_pre:
                        bpy.app.handlers.depsgraph_update_pre.remove(loop_check.object_data_check)
                    from io_scs_tools.utils import get_scs_globals
                    get_scs_globals().display_locators = False
                    get_scs_globals().display_connections = False
                with view_context():
                    setup_controls()
                    configure_view()
                # Acknowledgement and the completed stamp follow initialization.
                # If the new UI is not ready, retry setup without loading again.
                state["mtime"] = stamp
                state["setting"] = False
                signal_viewer("ack_path", {"blend": str(path.resolve())})
                signal_viewer("dirty_path", {"dirty": False})
        else:
            with view_context():
                solve_controls()
    except Exception as exc:
        if stamp != state["mtime"]:
            clear_scene_references()
        state.update(setting=False, message="人物配置・腕・手・指の調整エラー: " + str(exc))
        if state.get('arm'):
            mark_dirty()
        print("[passenger] Preview update: " + str(exc), flush=True)
        traceback.print_exc()
    return 0.08


register_ui()
for handler_list in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
    if pose_undo_done not in handler_list:
        handler_list.append(pose_undo_done)
bpy.app.timers.register(refresh, first_interval=0.2, persistent=True)
