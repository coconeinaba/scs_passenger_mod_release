"""Runs exclusively inside the private Blender process started by the desktop app."""
from __future__ import annotations

import importlib
import json
import math
import os
from pathlib import Path
import re
import sys
import traceback

import bpy
from mathutils import Matrix, Quaternion, Vector, Euler

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from passenger.state import (ARM_CONTROL_TARGETS, BONES, FINGER_JOINTS,
                             FINGER_NAMES, POSE_MODE_DEFAULT,
                             WRIST_ROTATION_DEFAULTS, atomic_json,
                             clamp_finger_angles, normalized_arm_control)
from passenger.catalog import toyseat_locator_names
from passenger.state import BONE_ADJUSTMENT_DELTA, BONE_ADJUSTMENT_LEGACY
from passenger.bone_pose import snapshot as pose_snapshot, restore as restore_pose, apply as apply_pose_deltas


def log(message):
    print("[passenger] " + str(message), flush=True)


def check_cancel(config):
    """Stop between Blender operations when the desktop app requests it."""
    marker = config.get("cancel_file")
    if marker and Path(marker).is_file():
        raise InterruptedError("処理を中止しました。")


def bootstrap(settings):
    if bpy.app.version[:2] != (3, 6):
        raise RuntimeError("この版のツールはBlender 3.6系を使用してください。")
    folder = Path(settings["addons"])
    sys.path.insert(0, str(folder))
    scs = folder / "io_scs_tools"
    if not scs.is_dir():
        sys.path.insert(0, str(Path(settings["scs_addon"])))
    vrm_names = [p.name for p in folder.iterdir() if p.is_dir() and (p / "__init__.py").exists()
                 and ("vrm" in p.name.lower() or p.name == "io_scene_vrm")]
    modules = ["io_scs_tools", "mmd_tools", *(vrm_names[:1])]
    versions = {"blender": bpy.app.version_string}
    for name in modules:
        result = bpy.ops.preferences.addon_enable(module=name)
        if "FINISHED" not in result:
            raise RuntimeError("アドオンを有効化できません: " + name)
        module = importlib.import_module(name)
        versions[name] = list(getattr(module, "bl_info", {}).get("version", ()))
    for namespace, operator in (("import_scene", "vrm"), ("mmd_tools", "import_model"),
                                 ("scs_tools", "export_pim"), ("scs_tools", "import_pim")):
        try:
            getattr(getattr(bpy.ops, namespace), operator).get_rna_type()
        except Exception as exc:
            raise RuntimeError(f"必要な操作がありません: {namespace}.{operator}") from exc
    from io_scs_tools.utils import get_scs_globals
    globals_ = get_scs_globals()
    # The interactive object-name watcher assumes every mesh was created by SCS.
    # MMD/VRM importers create objects in bulk; disable only that watcher in our process.
    from io_scs_tools.internals.persistent import loop_check
    if loop_check.object_data_check in bpy.app.handlers.depsgraph_update_pre:
        bpy.app.handlers.depsgraph_update_pre.remove(loop_check.object_data_check)
    if bpy.app.background:
        # SCS's progress logger otherwise invokes redraw/report operators with no screen.
        # Keep its console/file errors, suppress only the interactive presentation.
        from io_scs_tools.utils import printout
        original = printout.lprint
        def background_log(string, values=(), report_errors=0, report_warnings=0, immediate_timeout=-1):
            return original(string, values, -1 if report_errors == -1 else 0,
                            -1 if report_warnings == -1 else 0, -1)
        for name, module in list(sys.modules.items()):
            if name.startswith("io_scs_tools") and getattr(module, "lprint", None) is original:
                module.lprint = background_log
    globals_.config_storage_place = "BlendFile"
    globals_.import_scale = 1.0
    globals_.export_scale = 1.0
    globals_.import_pis_file = False
    globals_.import_pia_file = False
    globals_.import_pic_file = False
    globals_.export_scope = "selection"
    globals_.display_locators = False
    globals_.display_connections = False
    return versions


def clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)


def imported_model(path, vpd=""):
    path = Path(path)
    before = set(bpy.data.objects)
    if path.suffix.lower() == ".vrm":
        result = bpy.ops.import_scene.vrm(filepath=str(path))
    else:
        result = bpy.ops.mmd_tools.import_model(filepath=str(path), scale=0.08)
    if "FINISHED" not in result:
        raise RuntimeError("3Dモデルを読み込めませんでした。")
    objects = set(bpy.data.objects) - before
    armatures = [o for o in objects if o.type == "ARMATURE"]
    if len(armatures) != 1:
        raise RuntimeError(f"人物のArmatureが1つ必要です（検出: {len(armatures)}）。")
    arm = armatures[0]
    if vpd:
        if path.suffix.lower() == ".vrm":
            raise RuntimeError("VPDはMMDモデル（PMX・PMD）用です。VRMではVPDを解除してください。")
        bpy.ops.object.select_all(action="DESELECT")
        arm.select_set(True)
        bpy.context.view_layer.objects.active = arm
        vpd_path = Path(vpd).resolve()
        # MMD Tools' UI operator depends on Blender's removed pose_library API.
        # Use its parser and coordinate converter, then apply directly to pose bones.
        from mmd_tools.core import vpd as vpd_module
        from mmd_tools.core.vmd.importer import BoneConverter
        document = vpd_module.File()
        document.load(filepath=str(vpd_path))
        bone_names = {b.mmd_bone.name_j: b for b in arm.pose.bones}
        assigned = 0
        for entry in document.bones:
            bone = bone_names.get(entry.bone_name)
            if bone is not None:
                converter = BoneConverter(bone, 0.08)
                bone.matrix_basis = Matrix.Translation(converter.convert_location(entry.location)) @ converter.convert_rotation(entry.rotation).to_matrix().to_4x4()
                assigned += 1
        if not assigned:
            raise RuntimeError("VPD内の骨名がモデルと一致しません。")
        for obj in objects:
            if obj.type == "MESH" and obj.data.shape_keys:
                for morph in document.morphs:
                    key = obj.data.shape_keys.key_blocks.get(morph.morph_name)
                    if key:
                        key.value = morph.weight
        bpy.context.view_layer.update()
    for obj in objects:
        obj["passenger_character"] = True
    return arm, objects


MMD_NAMES = {
    "hips": ["下半身", "腰", "hips", "pelvis"], "spine": ["上半身", "spine"],
    "chest": ["上半身2", "上半身２", "chest"], "head": ["頭", "head"],
    "leftUpperLeg": ["左足", "左足D", "leftleg", "thigh_l", "左太もも"],
    "leftLowerLeg": ["左ひざ", "左ひざD", "leftknee", "calf_l"],
    "leftFoot": ["左足首", "左足首D", "leftankle", "foot_l"],
    "rightUpperLeg": ["右足", "右足D", "rightleg", "thigh_r", "右太もも"],
    "rightLowerLeg": ["右ひざ", "右ひざD", "rightknee", "calf_r"],
    "rightFoot": ["右足首", "右足首D", "rightankle", "foot_r"],
    "leftUpperArm": ["左腕", "leftarm", "upperarm_l"],
    "leftLowerArm": ["左ひじ", "leftelbow", "forearm_l"],
    "leftHand": ["左手首", "leftwrist", "hand_l"],
    "rightUpperArm": ["右腕", "rightarm", "upperarm_r"],
    "rightLowerArm": ["右ひじ", "rightelbow", "forearm_r"],
    "rightHand": ["右手首", "rightwrist", "hand_r"],
}


def bone_mapping(arm, overrides):
    mapping = {}
    extension = getattr(arm.data, "vrm_addon_extension", None)
    if extension:
        if extension.is_vrm1():
            mapping.update({str(key): value.node.bone_name
                            for key, value in extension.vrm1.humanoid.human_bones.human_bone_name_to_human_bone().items()
                            if value.node.bone_name})
        else:
            mapping.update({bone.bone: bone.node.bone_name for bone in extension.vrm0.humanoid.human_bones
                            if bone.node.bone_name})
    names = {}
    for bone in arm.pose.bones:
        names[bone.name.lower()] = bone.name
        if getattr(bone, "mmd_bone", None):
            names[bone.mmd_bone.name_j.lower()] = bone.name
            names[bone.mmd_bone.name_e.lower()] = bone.name
    for key in BONES:
        if key not in mapping:
            for name in [key, *MMD_NAMES.get(key, [])]:
                if name.lower() in names:
                    mapping[key] = names[name.lower()]
                    break
    mapping.update({k: v for k, v in overrides.items() if v})
    return {k: v for k, v in mapping.items() if k in BONES and v in arm.pose.bones}


def inspect_character(arm, objects, mapping):
    missing_images = []
    for image in bpy.data.images:
        if image.source == "FILE" and not image.packed_file:
            path = bpy.path.abspath(image.filepath)
            if not path or not Path(path).is_file():
                missing_images.append(image.name + ": " + path)
    points = [obj.matrix_world @ Vector(corner) for obj in objects if obj.type == "MESH" for corner in obj.bound_box]
    height = max((p.z for p in points), default=0) - min((p.z for p in points), default=0)
    return {"bones": [p.name for p in arm.pose.bones], "mapping": mapping,
            "missing_bones": [k for k in BONES if k != "chest" and k not in mapping],
            "missing_images": missing_images, "height_m": height,
            "mesh_count": sum(o.type == "MESH" for o in objects),
            "warnings": ["衣服・髪の座席との干渉はプレビューで確認してください。"]}


def prepare_character_materials(objects, appearance):
    """Build a simple Cycles-compatible preview while retaining source metadata."""
    brightness = float(appearance.get("brightness", 100.0)) / 100.0
    ambient = float(appearance.get("ambient", 0.0))
    materials = {slot.material for obj in objects if obj.type == "MESH"
                 for slot in obj.material_slots if slot.material}
    for material in materials:
        image, color = None, list(material.diffuse_color)
        extension = getattr(material, "vrm_addon_extension", None)
        if extension and extension.mtoon1.enabled:
            pbr = extension.mtoon1.pbr_metallic_roughness
            color = list(pbr.base_color_factor)
            image = pbr.base_color_texture.index.source
        elif getattr(material, "mmd_material", None):
            color = [*material.mmd_material.diffuse_color, material.mmd_material.alpha]
        if material.use_nodes and image is None:
            image_nodes = [n for n in material.node_tree.nodes if n.type == "TEX_IMAGE" and n.image]
            ranked = sorted(image_nodes, key=lambda n: 0 if any(
                token in (n.name + n.label).lower() for token in ("base", "main", "diffuse")) else 1)
            image = ranked[0].image if ranked else None
        material.use_nodes = True
        tree = material.node_tree
        tree.nodes.clear()
        output = tree.nodes.new("ShaderNodeOutputMaterial")
        shader = tree.nodes.new("ShaderNodeBsdfPrincipled")
        shader.inputs["Roughness"].default_value = 0.6
        tree.links.new(shader.outputs["BSDF"], output.inputs["Surface"])
        multiplier = tuple(max(0.0, float(channel) * brightness) for channel in color[:3]) + (1.0,)
        color_output = None
        if image:
            texture = tree.nodes.new("ShaderNodeTexImage")
            texture.image = image
            mix = tree.nodes.new("ShaderNodeMixRGB")
            mix.blend_type = "MULTIPLY"
            mix.inputs[0].default_value = 1.0
            mix.inputs[2].default_value = multiplier
            tree.links.new(texture.outputs["Color"], mix.inputs[1])
            tree.links.new(mix.outputs["Color"], shader.inputs["Base Color"])
            tree.links.new(texture.outputs["Alpha"], shader.inputs["Alpha"])
            color_output = mix.outputs["Color"]
        else:
            shader.inputs["Base Color"].default_value = multiplier
        shader.inputs["Alpha"].default_value = max(0.0, min(1.0, float(color[3])))
        if ambient and "Emission" in shader.inputs:
            if color_output:
                tree.links.new(color_output, shader.inputs["Emission"])
            else:
                shader.inputs["Emission"].default_value = multiplier
            shader.inputs["Emission Strength"].default_value = ambient


def allow_bone_translation(arm, names):
    """Unpin connected joints in the working rig, preserving its rest shape."""
    names = [name for name in names if name in arm.data.bones and arm.data.bones[name].use_connect]
    if not names:
        return
    active = bpy.context.view_layer.objects.active
    selected = list(bpy.context.selected_objects)
    mode = active.mode if active else "OBJECT"
    if active and mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    hidden, viewport = arm.hide_get(), arm.hide_viewport
    arm.hide_set(False)
    arm.hide_viewport = False
    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    try:
        bpy.ops.object.mode_set(mode="EDIT")
        for name in names:
            arm.data.edit_bones[name].use_connect = False
    finally:
        if arm.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
        for obj in selected:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = active
        arm.hide_viewport = viewport
        arm.hide_set(hidden)
        if active and mode != "OBJECT":
            bpy.ops.object.mode_set(mode=mode)
    bpy.context.view_layer.update()


def apply_bone_adjustments(arm, adjustments, mode=BONE_ADJUSTMENT_LEGACY):
    allow_bone_translation(arm, [row.get("bone", "") for row in adjustments
                               if any(float(value) != 0 for value in row.get("translation", {}).values())])
    if mode == BONE_ADJUSTMENT_DELTA:
        missing = apply_pose_deltas(arm, adjustments)
        bpy.context.view_layer.update()
        return missing
    missing = []
    for row in adjustments:
        name = str(row.get("bone", "")).strip()
        bone = arm.pose.bones.get(name)
        if bone is None:
            missing.append(name)
            continue
        rotation = Euler(tuple(math.radians(float(row.get(axis, 0)))
                               for axis in ("x", "y", "z")), "XYZ").to_matrix().to_4x4()
        translation = Matrix.Translation(Vector(tuple(float(row.get("translation", {}).get(axis, 0))
                                                     for axis in "xyz")))
        # Post-multiplication applies both corrections in the bone's local axes.
        bone.matrix_basis = bone.matrix_basis @ translation @ rotation
    bpy.context.view_layer.update()
    return missing


def procedural_pose(arm, mapping, project, source):
    """Rebuild the same neutral pose for the pipeline and dedicated handles."""
    restore_pose(arm, source)
    bpy.context.view_layer.update()
    fit = sit(arm, mapping, project["pose"], preserve_pose=bool(project.get("vpd")),
              pose_mode=project.get("pose_mode", "legacy_angles"),
              wrist_offsets=project.get("wrist_offsets", {}), arm_control=project.get("arm_control"))
    before_fingers = pose_snapshot(arm)
    control = normalized_arm_control(project.get("arm_control"), legacy="arm_control" not in project,
                                     legacy_hand_shape=project.get("hand_shape", "open"))
    fingers = apply_finger_pose(arm, mapping, control["fingers"])
    return fit, fingers, before_fingers


def hidden_bone_members(arm, groups, check_cancelled=None):
    """Expand selected accessory bones into their numbered name families."""
    check_cancelled = check_cancelled or (lambda: None)
    members, missing = set(), []
    bones = arm.data.bones
    for raw_name in groups:
        check_cancelled()
        name = str(raw_name).strip()
        root = bones.get(name)
        if root is None:
            missing.append(name)
            continue
        stem = re.sub(r"\.\d+$", "", name)
        family = []
        for index, bone in enumerate(bones):
            if index % 512 == 0:
                check_cancelled()
            if (bone.name == stem or bone.name.startswith(stem + ".")
                    or bone.name.startswith(stem + "_")):
                family.append(bone)
        for bone in family:
            check_cancelled()
            members.add(bone.name)
            for child_index, child in enumerate(bone.children_recursive):
                if child_index % 512 == 0:
                    check_cancelled()
                members.add(child.name)
    return members, missing


def hide_accessory_bone_groups(arm, objects, groups, check_cancelled=None):
    """Remove faces owned by selected accessory-bone families.

    A mesh whose vertices are mostly owned by the selected family is itself an
    accessory and is removed in full.  This handles hats whose brim shares a
    few head-weighted vertices, while a body mesh or a separate accessory with
    only a small connected portion remains intact.  Each Blender job imports
    fresh character meshes, so the user's source VRM/PMX/PMD is never changed.
    """
    check_cancelled = check_cancelled or (lambda: None)
    check_cancelled()
    selected = list(dict.fromkeys(str(name).strip() for name in groups if str(name).strip()))
    members, missing = hidden_bone_members(arm, selected, check_cancelled)
    report = {"requested": selected, "bones": sorted(members), "missing": missing,
              "faces": 0, "objects": []}
    if not members:
        return report
    import bmesh
    arm_bones = {bone.name for bone in arm.data.bones}
    mesh_objects = [obj for obj in objects if obj.type == "MESH" and obj.data.polygons]
    for object_index, obj in enumerate(mesh_objects, 1):
        check_cancelled()
        log(f"非表示アクセサリを処理中: {object_index}/{len(mesh_objects)} / {obj.name}")
        if obj.type != "MESH" or not obj.data.polygons:
            continue
        groups_by_index = {group.index: group.name for group in obj.vertex_groups}
        if not members.intersection(groups_by_index.values()):
            continue
        owners = []
        vertex_progress_step = max(10000, len(obj.data.vertices) // 10)
        for vertex_index, vertex in enumerate(obj.data.vertices):
            if vertex_index % 1024 == 0:
                check_cancelled()
            if vertex_index and vertex_index % vertex_progress_step == 0:
                log(f"非表示アクセサリ頂点: {obj.name} {vertex_index}/{len(obj.data.vertices)}")
            weights = [(weight.weight, groups_by_index.get(weight.group, ""))
                       for weight in vertex.groups
                       if groups_by_index.get(weight.group, "") in arm_bones]
            owners.append(max(weights, default=(0.0, ""), key=lambda item: item[0])[1])
        hidden_vertices = sum(owner in members for owner in owners)
        if not hidden_vertices:
            continue
        mesh = obj.data
        whole_accessory = hidden_vertices * 2 > len(owners)
        if whole_accessory:
            selected_faces = None
        else:
            selected_faces = []
            face_progress_step = max(20000, len(mesh.polygons) // 10)
            for face_index, face in enumerate(mesh.polygons):
                if face_index % 2048 == 0:
                    check_cancelled()
                if face_index and face_index % face_progress_step == 0:
                    log(f"非表示アクセサリ面: {obj.name} {face_index}/{len(mesh.polygons)}")
                if face.vertices and all(owners[index] in members for index in face.vertices):
                    selected_faces.append(face_index)
            if not selected_faces:
                continue
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            check_cancelled()
            # A dedicated accessory can include seam vertices weighted to
            # the head. When selected-family ownership is a majority, remove
            # the complete object; otherwise remove fully selected faces.
            if selected_faces is None:
                faces = list(bm.faces)
            else:
                bm.faces.ensure_lookup_table()
                faces = [bm.faces[index] for index in selected_faces]
            check_cancelled()
            if faces:
                count = len(faces)
                bmesh.ops.delete(bm, geom=faces, context="FACES_ONLY")
                check_cancelled()
                bm.to_mesh(mesh)
                mesh.update()
                report["faces"] += count
                report["objects"].append({"name": obj.name, "faces": count,
                                          "whole_accessory": whole_accessory})
                if not mesh.polygons:
                    obj.hide_render = True
                    obj.hide_set(True)
        finally:
            bm.free()
        check_cancelled()
    bpy.context.view_layer.update()
    check_cancelled()
    return report


def normalize_character(arm, objects, mapping):
    # Anatomical axes remove importer-specific forward direction without guessing bone roll.
    def head(key):
        return arm.matrix_world @ arm.data.bones[mapping[key]].head_local
    origin = arm.matrix_world @ arm.pose.bones[mapping["hips"]].head
    up = (head("head") - head("hips")).normalized()
    right = (head("rightUpperArm") - head("leftUpperArm")).normalized()
    right = (right - up * right.dot(up)).normalized()
    forward = up.cross(right).normalized()
    basis = Matrix((right, forward, up)).transposed().to_4x4()
    transform = basis.inverted() @ Matrix.Translation(-origin)
    for obj in objects:
        if obj.parent not in objects:
            obj.matrix_world = transform @ obj.matrix_world
    bpy.context.view_layer.update()


def pose_point(arm, mapping, key, tail=False):
    bone = arm.pose.bones[mapping[key]]
    return arm.matrix_world @ (bone.tail if tail else bone.head)


def pose_length(arm, mapping, key):
    return (pose_point(arm, mapping, key, True) - pose_point(arm, mapping, key)).length


def character_unit_scale(arm):
    """Return the uniform placement scale used for stored centimetre offsets."""
    scale = arm.matrix_world.to_scale()
    return max(1e-6, (abs(scale.x) + abs(scale.y) + abs(scale.z)) / 3.0)


def character_frame(arm, mapping):
    """Return right, forward and up axes in the currently placed character."""
    up = (pose_point(arm, mapping, "head", True) - pose_point(arm, mapping, "hips")).normalized()
    right = (pose_point(arm, mapping, "rightUpperLeg") -
             pose_point(arm, mapping, "leftUpperLeg")).normalized()
    right = (right - up * right.dot(up)).normalized()
    return right, up.cross(right).normalized(), up


def thigh_frame(arm, mapping, side):
    hip = pose_point(arm, mapping, side + "UpperLeg")
    knee = pose_point(arm, mapping, side + "LowerLeg")
    along_vector = knee - hip
    along = along_vector.normalized()
    right, forward, up = character_frame(arm, mapping)
    outward = right * (-1.0 if side == "left" else 1.0)
    outward = outward - along * outward.dot(along)
    if outward.length < 1e-6:
        outward = forward.cross(along)
    outward.normalize()
    normal = up - along * up.dot(along) - outward * up.dot(outward)
    if normal.length < 1e-6:
        normal = along.cross(outward)
    normal.normalize()
    if normal.dot(up) < 0:
        normal.negate()
    return {"origin": hip, "length": along_vector.length, "along": along,
            "outward": outward, "normal": normal, "right": right,
            "forward": forward, "up": up}


def hand_target_world(arm, mapping, side, values):
    frame = thigh_frame(arm, mapping, side)
    unit = character_unit_scale(arm) / 100.0
    return (frame["origin"] + frame["along"] * frame["length"] * float(values["along_ratio"]) +
            frame["outward"] * float(values.get("outward_cm", 0.0)) * unit +
            frame["normal"] * float(values.get("height_cm", 0.0)) * unit)


def hand_target_values(arm, mapping, side, target, rotation=None):
    frame = thigh_frame(arm, mapping, side)
    delta = Vector(target) - frame["origin"]
    centimetres = 100.0 / character_unit_scale(arm)
    return {"along_ratio": delta.dot(frame["along"]) / max(frame["length"], 1e-6),
            "outward_cm": delta.dot(frame["outward"]) * centimetres,
            "height_cm": delta.dot(frame["normal"]) * centimetres,
            "rotation": {key: float((rotation or {}).get(key, value))
                         for key, value in WRIST_ROTATION_DEFAULTS.items()}}


def elbow_offset_world(arm, mapping, side, outward_cm=0.0, forward_cm=0.0, up_cm=0.0):
    frame = thigh_frame(arm, mapping, side)
    unit = character_unit_scale(arm) / 100.0
    return (frame["outward"] * float(outward_cm) + frame["forward"] * float(forward_cm) +
            frame["up"] * float(up_cm)) * unit


def elbow_offset_values(arm, mapping, side, offset):
    frame = thigh_frame(arm, mapping, side)
    offset = Vector(offset)
    centimetres = 100.0 / character_unit_scale(arm)
    return {"outward_cm": offset.dot(frame["outward"]) * centimetres,
            "forward_cm": offset.dot(frame["forward"]) * centimetres,
            "up_cm": offset.dot(frame["up"]) * centimetres}


def rotate_pose_bone_world(arm, bone, axis, angle):
    local_axis = arm.matrix_world.to_3x3().inverted() @ Vector(axis)
    if local_axis.length < 1e-8 or not angle:
        return
    rotation = Quaternion(local_axis.normalized(), angle).to_matrix().to_4x4()
    bone.matrix = (Matrix.Translation(bone.head) @ rotation @
                   Matrix.Translation(-bone.head) @ bone.matrix)
    bpy.context.view_layer.update()


def matrix_values(matrix):
    return [[float(value) for value in row] for row in matrix]


def wrist_rotation_values(value=None):
    source = value if isinstance(value, dict) else {}
    return {key: max(-180.0, min(180.0, float(source.get(key, default))))
            for key, default in WRIST_ROTATION_DEFAULTS.items()}


def rotation_matrix(values, keys):
    return Euler(tuple(math.radians(float(values.get(key, 0.0))) for key in keys),
                 "XYZ").to_matrix()


def rotate_pose_bone_in_frame(arm, bone, frame, values, keys):
    local_rotation = rotation_matrix(values, keys)
    world_rotation = frame @ local_rotation @ frame.transposed()
    arm_basis = arm.matrix_world.to_3x3()
    arm_rotation = arm_basis.inverted() @ world_rotation @ arm_basis
    bone.matrix = (Matrix.Translation(bone.head) @ arm_rotation.to_4x4() @
                   Matrix.Translation(-bone.head) @ bone.matrix)
    bpy.context.view_layer.update()


def hand_surface_axes(arm, mapping, side):
    """Infer finger and back-of-hand directions from proximal finger bones."""
    fingers = finger_mapping(arm).get(side, {})
    names = {}
    for finger in ("index", "middle", "little"):
        chain = fingers.get(finger, {})
        segment = min((index for index in chain if index > 0), default=None)
        if segment is not None:
            names[finger] = chain[segment]
    if not all(name in names for name in ("index", "little")):
        return None
    wrist = pose_point(arm, mapping, side + "Hand")
    points = {key: arm.matrix_world @ arm.pose.bones[name].head for key, name in names.items()}
    centre = sum(points.values(), Vector()) / len(points)
    finger = centre - wrist
    across = points["index"] - points["little"]
    if finger.length < 1e-6 or across.length < 1e-6:
        return None
    finger.normalize()
    across = across - finger * across.dot(finger)
    if across.length < 1e-6:
        return None
    across.normalize()
    sign = -1.0 if side == "left" else 1.0
    dorsal = finger.cross(across) * sign
    if dorsal.length < 1e-6:
        return None
    return finger, dorsal.normalized()


def wrist_control_frame(arm, mapping, side):
    axes = hand_surface_axes(arm, mapping, side)
    if axes is None:
        hand = arm.pose.bones[mapping[side + "Hand"]]
        finger = arm.matrix_world.to_3x3() @ (hand.tail - hand.head)
        if finger.length < 1e-8:
            finger = thigh_frame(arm, mapping, side)["along"].copy()
        finger.normalize()
        dorsal = thigh_frame(arm, mapping, side)["normal"]
        dorsal = dorsal - finger * dorsal.dot(finger)
        if dorsal.length < 1e-8:
            dorsal = thigh_frame(arm, mapping, side)["outward"].cross(finger)
        dorsal.normalize()
    else:
        finger, dorsal = axes
    across = dorsal.cross(finger)
    if across.length < 1e-8:
        across = thigh_frame(arm, mapping, side)["outward"].copy()
    across.normalize()
    dorsal = finger.cross(across).normalized()
    return Matrix((across, dorsal, finger)).transposed()


def wrist_orientation(arm, mapping, side, rotation=None):
    frame = wrist_control_frame(arm, mapping, side)
    return frame @ rotation_matrix(wrist_rotation_values(rotation),
                                   ("bend_deg", "side_deg", "twist_deg"))


def orient_hand_to_thigh(arm, mapping, side):
    hand = arm.pose.bones[mapping[side + "Hand"]]
    desired_finger = thigh_frame(arm, mapping, side)["along"]
    axes = hand_surface_axes(arm, mapping, side)
    if axes is None:
        current = (arm.matrix_world.to_3x3() @ (hand.tail - hand.head)).normalized()
        rotation = current.rotation_difference(desired_finger)
        rotate_pose_bone_world(arm, hand, rotation.axis, rotation.angle)
        return False
    finger, _dorsal = axes
    rotation = finger.rotation_difference(desired_finger)
    rotate_pose_bone_world(arm, hand, rotation.axis, rotation.angle)
    axes = hand_surface_axes(arm, mapping, side)
    if axes is None:
        return False
    _finger, dorsal = axes
    desired_dorsal = thigh_frame(arm, mapping, side)["normal"]
    current = dorsal - desired_finger * dorsal.dot(desired_finger)
    desired = desired_dorsal - desired_finger * desired_dorsal.dot(desired_finger)
    if current.length < 1e-6 or desired.length < 1e-6:
        return False
    current.normalize()
    desired.normalize()
    angle = math.atan2(desired_finger.dot(current.cross(desired)), current.dot(desired))
    rotate_pose_bone_world(arm, hand, desired_finger, angle)
    return True


def solve_arm_target(arm, mapping, side, target, elbow=None, palm_mode="thigh", rotation=None):
    """Solve one two-bone arm chain to a world-space hand target."""
    upper_key, lower_key, hand_key = (side + "UpperArm", side + "LowerArm", side + "Hand")
    shoulder = pose_point(arm, mapping, upper_key)
    upper_length, lower_length = pose_length(arm, mapping, upper_key), pose_length(arm, mapping, lower_key)
    direction = Vector(target) - shoulder
    distance = max(direction.length, 1e-8)
    minimum = abs(upper_length - lower_length) + 1e-6
    # Keep a visible bend at the elbow.  A nearly straight arm tends to pass
    # through the torso even when its bend direction is outward.
    maximum = (upper_length + lower_length) * 0.94
    clamped = False
    if distance > maximum:
        target = shoulder + direction.normalized() * maximum
        clamped = True
    elif distance < minimum:
        target = shoulder + direction.normalized() * minimum
        clamped = True
    target = Vector(target)
    shoulder_to_target = target - shoulder
    distance = shoulder_to_target.length
    along = shoulder_to_target / distance
    along_distance = (upper_length * upper_length - lower_length * lower_length + distance * distance) / (2.0 * distance)
    bend_height = math.sqrt(max(0.0, upper_length * upper_length - along_distance * along_distance))
    frame = thigh_frame(arm, mapping, side)
    bend_hint = frame["outward"] * 0.8 - frame["forward"] * 0.35 - frame["up"] * 0.08
    perpendicular = bend_hint - along * bend_hint.dot(along)
    if perpendicular.length < 1e-6:
        perpendicular = frame["outward"]
    # Build a conservative same-side band from the torso centre and shoulder
    # width.  Prefer the natural forward/down hint, but strengthen its outward
    # component when that candidate would fold the elbow into the torso.
    torso_centre = pose_point(arm, mapping, "hips")
    if all(key in mapping for key in ("leftUpperArm", "rightUpperArm")):
        left_shoulder = pose_point(arm, mapping, "leftUpperArm")
        right_shoulder = pose_point(arm, mapping, "rightUpperArm")
        torso_centre = (left_shoulder + right_shoulder) * 0.5
        shoulder_half_width = abs((right_shoulder - left_shoulder).dot(frame["right"])) * 0.5
    else:
        shoulder_half_width = abs((shoulder - torso_centre).dot(frame["outward"]))
    safe_outward = max(shoulder_half_width * 0.55, upper_length * 0.15)
    circle_centre = shoulder + along * along_distance
    candidate = circle_centre + perpendicular.normalized() * bend_height
    if (candidate - torso_centre).dot(frame["outward"]) < safe_outward:
        outward_perpendicular = frame["outward"] - along * frame["outward"].dot(along)
        if outward_perpendicular.length >= 1e-6:
            perpendicular = outward_perpendicular
    automatic_elbow = shoulder + along * along_distance + perpendicular.normalized() * bend_height
    elbow_outside_safe_zone = ((automatic_elbow - torso_centre).dot(frame["outward"]) >=
                               safe_outward - 1e-6)
    pole = automatic_elbow
    if elbow and not bool(elbow.get("auto", True)):
        pole = automatic_elbow + elbow_offset_world(
            arm, mapping, side, elbow.get("outward_cm", 0.0),
            elbow.get("forward_cm", 0.0), elbow.get("up_cm", 0.0))
    pole_direction = pole - (shoulder + along * (pole - shoulder).dot(along))
    if pole_direction.length < 1e-6:
        pole_direction = perpendicular
    elbow_target = shoulder + along * along_distance + pole_direction.normalized() * bend_height

    def aim_at(key, destination):
        bone = arm.pose.bones[mapping[key]]
        desired = arm.matrix_world.to_3x3().inverted() @ (Vector(destination) - pose_point(arm, mapping, key))
        current = bone.tail - bone.head
        if desired.length > 1e-8 and current.length > 1e-8:
            rotation = current.normalized().rotation_difference(desired.normalized()).to_matrix().to_4x4()
            bone.matrix = (Matrix.Translation(bone.head) @ rotation @
                           Matrix.Translation(-bone.head) @ bone.matrix)
            bpy.context.view_layer.update()

    aim_at(upper_key, elbow_target)
    aim_at(lower_key, target)
    palm_aligned = orient_hand_to_thigh(arm, mapping, side) if palm_mode == "thigh" else False
    auto_frame = wrist_control_frame(arm, mapping, side)
    rotation = wrist_rotation_values(rotation)
    hand = arm.pose.bones[mapping[hand_key]]
    rotate_pose_bone_in_frame(arm, hand, auto_frame, rotation,
                              ("bend_deg", "side_deg", "twist_deg"))
    return {"target": list(target), "elbow": list(elbow_target), "automatic_elbow": list(automatic_elbow),
            "target_error": (pose_point(arm, mapping, hand_key) - target).length,
            "clamped": clamped, "palm_aligned": palm_aligned,
            "elbow_outside_safe_zone": elbow_outside_safe_zone,
            "auto_frame": matrix_values(auto_frame),
            "hand_orientation": matrix_values(auto_frame @ rotation_matrix(
                rotation, ("bend_deg", "side_deg", "twist_deg")))}


def default_hand_values(arm, mapping, side, skeleton_height):
    shoulder = pose_point(arm, mapping, side + "UpperArm")
    reach = (pose_length(arm, mapping, side + "UpperArm") +
             pose_length(arm, mapping, side + "LowerArm")) * 0.94
    clearance = skeleton_height / character_unit_scale(arm) * 0.012 * 100.0
    for ratio in (0.78, 0.72, 0.66, 0.60, 0.54, 0.48, 0.45):
        values = {"along_ratio": ratio, "outward_cm": 0.0,
                  "height_cm": clearance, "rotation": dict(WRIST_ROTATION_DEFAULTS)}
        if (hand_target_world(arm, mapping, side, values) - shoulder).length <= reach:
            return values
    return {"along_ratio": 0.45, "outward_cm": 0.0,
            "height_cm": clearance, "rotation": dict(WRIST_ROTATION_DEFAULTS)}


def apply_target_arms(arm, mapping, arm_control, skeleton_height):
    control = normalized_arm_control(arm_control)
    result = {"mode": ARM_CONTROL_TARGETS, "hands": {}, "warnings": [],
              "disabled_sides": {}}
    for side in ("left", "right"):
        needed = [side + key for key in ("UpperArm", "LowerArm", "Hand")]
        missing = [key for key in needed if key not in mapping]
        if missing:
            label = "左" if side == "left" else "右"
            result["disabled_sides"][side] = missing
            result["warnings"].append(label + "腕を操作できません。必要な骨: " +
                                      ", ".join(BONES[key] for key in missing))
            continue
        values = control["hands"].get(side) or default_hand_values(arm, mapping, side, skeleton_height)
        solved = solve_arm_target(arm, mapping, side, hand_target_world(arm, mapping, side, values),
                                  control["elbows"].get(side), control["palm_mode"],
                                  values.get("rotation"))
        result["hands"][side] = {**values, **solved}
        if solved["clamped"]:
            result["warnings"].append(("左" if side == "left" else "右") + "手は腕が届く範囲へ制限しました。")
        if not solved["elbow_outside_safe_zone"]:
            result["warnings"].append(("左" if side == "left" else "右") +
                                      "肘を胴体外側の安全範囲まで曲げられませんでした。")
        if not solved["palm_aligned"]:
            result["warnings"].append(("左" if side == "left" else "右") + "手のひら面を推定できませんでした。")
    return result


def sit(arm, mapping, pose, preserve_pose=False, pose_mode="legacy_angles", wrist_offsets=None,
        arm_control=None):
    wrist_offsets = wrist_offsets or {}
    target_mode = normalized_arm_control(arm_control)["mode"] == ARM_CONTROL_TARGETS
    visual_pose = {bone.name: bone.matrix.copy() for bone in arm.pose.bones} if preserve_pose else {}
    for bone in arm.pose.bones:
        for constraint in bone.constraints:
            constraint.mute = True
    if not preserve_pose:
        for bone in arm.pose.bones:
            bone.matrix_basis = Matrix.Identity(4)
    else:
        for bone in arm.pose.bones:
            bone.matrix = visual_pose[bone.name]
    bpy.context.view_layer.update()

    def aim(key, direction):
        if key not in mapping:
            return
        bone = arm.pose.bones[mapping[key]]
        desired = (arm.matrix_world.to_3x3().inverted() @ Vector(direction)).normalized()
        current = (bone.tail - bone.head).normalized()
        rotation = current.rotation_difference(desired).to_matrix().to_4x4()
        bone.matrix = Matrix.Translation(bone.head) @ rotation @ Matrix.Translation(-bone.head) @ bone.matrix
        bpy.context.view_layer.update()

    def point(key, tail=False):
        bone = arm.pose.bones[mapping[key]]
        return arm.matrix_world @ (bone.tail if tail else bone.head)

    def length(key):
        return (point(key, True) - point(key)).length

    def aim_at(key, target):
        aim(key, Vector(target) - point(key))

    def wrist_offset(side):
        return Vector(tuple(float(wrist_offsets.get(f"{side}_{axis}", 0.0)) / 100.0 for axis in "xyz"))

    def move_legacy_wrists():
        inverse = arm.matrix_world.to_3x3().inverted()
        for side in ("left", "right"):
            offset = wrist_offset(side)
            if offset.length:
                bone = arm.pose.bones[mapping[side + "Hand"]]
                bone.matrix = Matrix.Translation(inverse @ offset) @ bone.matrix
        bpy.context.view_layer.update()

    radians = math.radians
    back = radians(float(pose.get("back", 8)))
    hip = radians(float(pose.get("hip", 0)))
    knee = radians(float(pose.get("knee", 0)))
    arm_angle = radians(float(pose.get("arm", 0)))
    elbow = radians(float(pose.get("elbow", 0)))
    if preserve_pose:
        corrections = [("spine", back), ("leftUpperLeg", hip), ("rightUpperLeg", hip),
                       ("leftLowerLeg", knee), ("rightLowerLeg", knee)]
        if not target_mode:
            corrections.extend((("leftUpperArm", arm_angle), ("rightUpperArm", arm_angle),
                                ("leftLowerArm", elbow), ("rightLowerArm", elbow)))
        for key, angle in corrections:
            if key in mapping:
                bone = arm.pose.bones[mapping[key]]
                bone.rotation_mode = "QUATERNION"
                bone.rotation_quaternion = bone.rotation_quaternion @ Quaternion((1, 0, 0), angle)
        if target_mode:
            skeleton_height = max(0.01, point("head", True).z - min(
                point("leftFoot").z, point("rightFoot").z))
            result = apply_target_arms(arm, mapping, arm_control, skeleton_height)
            result["mode"] = "vpd_target_handles"
            return result
        move_legacy_wrists()
        return {"mode": "vpd_adjustment"}
    elif pose_mode == POSE_MODE_DEFAULT:
        aim("spine", (0, -math.sin(back), math.cos(back)))
        aim("chest", (0, -math.sin(back), math.cos(back)))
        aim("head", (0, 0, 1))

        left_hip = point("leftUpperLeg")
        right_hip = point("rightUpperLeg")
        hip_center_x = (left_hip.x + right_hip.x) * 0.5
        hip_half_width = abs(right_hip.x - left_hip.x) * 0.5
        skeleton_height = max(0.01, point("head", True).z - min(
            point("leftFoot").z, point("rightFoot").z))
        # Joint centres remain just apart so legs look closed without crossing the meshes.
        knee_half_gap = max(skeleton_height * 0.018, hip_half_width * 0.45)
        fit = {"mode": POSE_MODE_DEFAULT, "skeleton_height": skeleton_height,
               "knee_gap": knee_half_gap * 2.0, "hands": {}}

        for side, sign in (("left", -1), ("right", 1)):
            upper = side + "UpperLeg"
            lower = side + "LowerLeg"
            foot = side + "Foot"
            thigh_head = point(upper)
            thigh_length = length(upper)
            knee_target = Vector((hip_center_x + sign * knee_half_gap,
                                  thigh_head.y + thigh_length * math.cos(hip),
                                  thigh_head.z - thigh_length * math.sin(hip)))
            aim_at(upper, knee_target)
            knee_head = point(lower)
            shin_length = length(lower)
            ankle_target = Vector((hip_center_x + sign * knee_half_gap,
                                   knee_head.y + shin_length * math.sin(knee),
                                   knee_head.z - shin_length * math.cos(knee)))
            aim_at(lower, ankle_target)
            aim(foot, (0, 1, 0))

        if target_mode:
            arm_fit = apply_target_arms(arm, mapping, arm_control, skeleton_height)
            fit["hands"] = arm_fit["hands"]
            fit["warnings"] = arm_fit["warnings"]
            fit["arm_mode"] = ARM_CONTROL_TARGETS
            return fit

        for side, sign in (("left", -1), ("right", 1)):
            upper_arm = side + "UpperArm"
            lower_arm = side + "LowerArm"
            hand = side + "Hand"
            upper_leg = side + "UpperLeg"
            lower_leg = side + "LowerLeg"
            shoulder = point(upper_arm)
            hip_point = point(upper_leg)
            knee_point = point(lower_leg)
            thigh = knee_point - hip_point
            upper_length = length(upper_arm)
            lower_length = length(lower_arm)
            clearance = skeleton_height * 0.012
            reach_limit = (upper_length + lower_length) * 0.985
            target = None
            fraction = 0.45
            # Choose the point nearest the knee that this model's arm can reach.
            for candidate in (0.78, 0.72, 0.66, 0.60, 0.54, 0.48, 0.45):
                proposed = hip_point + thigh * candidate + Vector((0, 0, clearance)) + wrist_offset(side)
                if (proposed - shoulder).length <= reach_limit:
                    target, fraction = proposed, candidate
                    break
            if target is None:
                proposed = hip_point + thigh * fraction + Vector((0, 0, clearance)) + wrist_offset(side)
                direction = proposed - shoulder
                target = shoulder + direction.normalized() * reach_limit

            shoulder_to_target = target - shoulder
            distance = max(1e-6, shoulder_to_target.length)
            minimum = abs(upper_length - lower_length) + 1e-6
            if distance < minimum:
                target = shoulder + shoulder_to_target.normalized() * minimum
                shoulder_to_target = target - shoulder
                distance = minimum
            along = shoulder_to_target / distance
            along_distance = (upper_length * upper_length - lower_length * lower_length +
                              distance * distance) / (2.0 * distance)
            bend_height = math.sqrt(max(0.0, upper_length * upper_length - along_distance * along_distance))
            bend_hint = Vector((sign * 0.25, -1.0, -0.1))
            perpendicular = bend_hint - along * bend_hint.dot(along)
            if perpendicular.length < 1e-6:
                perpendicular = Vector((sign, 0, 0))
            elbow_target = shoulder + along * along_distance + perpendicular.normalized() * bend_height
            aim_at(upper_arm, elbow_target)
            aim_at(lower_arm, target)
            aim(hand, (0, 1, 0))

            # These sliders remain available as small per-model corrections from the fitted pose.
            for key, angle in ((upper_arm, arm_angle), (lower_arm, elbow)):
                if angle:
                    bone = arm.pose.bones[mapping[key]]
                    bone.matrix_basis = bone.matrix_basis @ Quaternion((1, 0, 0), angle).to_matrix().to_4x4()
                    bpy.context.view_layer.update()
            fit["hands"][side] = {"thigh_fraction": fraction,
                                   "offset_cm": [float(wrist_offsets.get(f"{side}_{axis}", 0.0))
                                                 for axis in "xyz"],
                                   "target_error": (point(hand) - target).length}
        return fit
    else:
        aim("spine", (0, -math.sin(back), math.cos(back)))
        aim("chest", (0, -math.sin(back), math.cos(back)))
        aim("head", (0, 0, 1))
        for side, sign in (("left", -1), ("right", 1)):
            aim(side + "UpperLeg", (sign * 0.05, math.cos(hip), -math.sin(hip)))
            aim(side + "LowerLeg", (0, math.sin(knee), -math.cos(knee)))
            aim(side + "Foot", (0, 1, 0))
            aim(side + "UpperArm", (sign * 0.09, math.sin(arm_angle + 0.18), -math.cos(arm_angle + 0.18)))
            aim(side + "LowerArm", (0, math.cos(elbow), math.sin(elbow)))
            aim(side + "Hand", (0, 1, 0))
        move_legacy_wrists()
        return {"mode": "legacy_angles"}
    bpy.context.view_layer.update()


def finger_mapping(arm):
    """Return finger chains using VRM English and common MMD Japanese bone names."""
    result = {"left": {}, "right": {}}
    finger_tokens = {"thumb": ("thumb", "親指"), "index": ("index", "人指"),
                     "middle": ("middle", "中指"), "ring": ("ring", "薬指"),
                     "little": ("little", "小指")}
    segment_tokens = {0: ("metacarpal", "中手"), 1: ("proximal", "１", "1"),
                      2: ("intermediate", "２", "2"), 3: ("distal", "３", "3")}
    for bone in arm.pose.bones:
        aliases = [bone.name]
        if getattr(bone, "mmd_bone", None):
            aliases.extend((bone.mmd_bone.name_j, bone.mmd_bone.name_e))
        text = " ".join(filter(None, aliases))
        lowered = text.lower()
        if "左" in text or "left" in lowered or bone.name.lower().endswith((".l", "_l")):
            side = "left"
        elif "右" in text or "right" in lowered or bone.name.lower().endswith((".r", "_r")):
            side = "right"
        else:
            continue
        finger = next((key for key, tokens in finger_tokens.items()
                       if any(token in lowered for token in tokens)), None)
        segment = next((index for index, tokens in segment_tokens.items()
                        if any(token in lowered for token in tokens)), None)
        if finger is not None and segment is not None:
            result[side].setdefault(finger, {})[segment] = bone.name
    return result


def finger_chains(arm):
    """Map importer-specific segment names to the three user-facing joints."""
    detected = finger_mapping(arm)
    result = {"left": {}, "right": {}}
    for side in result:
        for finger in FINGER_NAMES:
            names = [name for _segment, name in sorted(detected[side].get(finger, {}).items())]
            result[side][finger] = dict(zip(FINGER_JOINTS, names[:3]))
    return result


def finger_control_frame(arm, bone, palm_dorsal, side):
    along = arm.matrix_world.to_3x3() @ (bone.tail - bone.head)
    if along.length < 1e-8:
        along = Vector((0.0, 1.0, 0.0))
    along.normalize()
    dorsal = Vector(palm_dorsal) - along * Vector(palm_dorsal).dot(along)
    if dorsal.length < 1e-8:
        reference = Vector((0.0, 0.0, 1.0))
        if abs(reference.dot(along)) > 0.9:
            reference = Vector((1.0, 0.0, 0.0))
        dorsal = reference - along * reference.dot(along)
    dorsal.normalize()
    bend = dorsal.cross(along).normalized()
    mirror = -1.0 if side == "left" else 1.0
    return Matrix((bend, dorsal * mirror, along * mirror)).transposed()


def apply_finger_pose(arm, mapping, finger_values):
    """Apply semantic bend/spread/twist rotations without translating joints."""
    chains = finger_chains(arm)
    result = {"detected_finger_bones": 0, "posed_finger_bones": 0,
              "missing_joints": {}, "warnings": [], "control_frames": {}}
    for side in ("left", "right"):
        result["control_frames"][side] = {}
        side_label = "左" if side == "left" else "右"
        if side + "Hand" not in mapping:
            for finger in FINGER_NAMES:
                result["control_frames"][side][finger] = {}
                result["missing_joints"][side + "." + finger] = list(FINGER_JOINTS)
            result["warnings"].append(side_label + "手首ボーンがないため指を操作できません。")
            continue
        axes = hand_surface_axes(arm, mapping, side) if side + "Hand" in mapping else None
        palm_dorsal = axes[1] if axes else (
            thigh_frame(arm, mapping, side)["normal"] if side + "UpperLeg" in mapping
            else Vector((0.0, 0.0, 1.0)))
        for finger in FINGER_NAMES:
            result["control_frames"][side][finger] = {}
            chain = chains[side][finger]
            missing = [joint for joint in FINGER_JOINTS if joint not in chain]
            if missing:
                result["missing_joints"][side + "." + finger] = missing
            values = finger_values.get(side, {}).get(finger, {})
            for joint in FINGER_JOINTS:
                name = chain.get(joint)
                if not name:
                    continue
                result["detected_finger_bones"] += 1
                bone = arm.pose.bones[name]
                frame = finger_control_frame(arm, bone, palm_dorsal, side)
                raw = values.get(joint, {}) if isinstance(values, dict) else {}
                angles = clamp_finger_angles(finger, joint, raw)
                if any(abs(float(raw.get(key, 0.0)) - value) > 1e-6
                       for key, value in angles.items()):
                    result["warnings"].append(
                        f"{side_label}{finger}.{joint}は自然な可動範囲へ制限しました。")
                result["control_frames"][side][finger][joint] = {
                    "matrix": matrix_values(frame),
                    "location": list(arm.matrix_world @ bone.head),
                    "bone": name,
                }
                rotate_pose_bone_in_frame(arm, bone, frame, angles,
                                          ("bend_deg", "spread_deg", "twist_deg"))
                if any(abs(value) > 1e-6 for value in angles.values()):
                    result["posed_finger_bones"] += 1
    if result["missing_joints"]:
        result["warnings"].append("一部の指関節ボーンがないため、そのハンドルを無効化しました。")
    return result


def scs_import(path, variant, look, project_base, locator_names=("toyseat",)):
    from io_scs_tools.utils import get_scs_globals
    from io_scs_tools.internals import looks
    globals_ = get_scs_globals()
    globals_.scs_project_path = str(Path(project_base).resolve())
    before = set(bpy.data.objects)
    from io_scs_tools.imp import pix
    globals_.import_in_progress = True
    try:
        result = pix.load(bpy.context, str(Path(path).resolve().with_suffix("")), suppress_reports=True)
    finally:
        globals_.import_in_progress = False
    if not result:
        raise RuntimeError("車両モデルを読み込めません: " + str(path))
    objects = set(bpy.data.objects) - before
    roots = [o for o in objects if o.scs_props.empty_object_type == "SCS_Root"]
    if len(roots) != 1:
        raise RuntimeError("車両モデルのSCS Rootを特定できません: " + str(path))
    root = roots[0]
    variants = list(root.scs_object_variant_inventory)
    selected = next((v for v in variants if v.name.lower() == variant.lower()), None)
    if variants and not selected:
        raise RuntimeError(f"車両モデルにvariant {variant} がありません: {path}")
    visible = {item.name for item in selected.parts if item.include} if selected else None
    for index, item in enumerate(root.scs_object_look_inventory):
        if item.name.lower() == look.lower():
            root.scs_props.active_scs_look = index
            looks.apply_active_look(root, force_apply=True)
            break
    for obj in objects:
        obj["passenger_vehicle"] = True
        if visible is not None and obj.type == "MESH" and obj.scs_props.scs_part not in visible:
            obj.hide_render = True
            obj.hide_set(True)
    for locator_name in locator_names:
        locators = [o for o in objects if o.type == "EMPTY"
                    and o.name.split(".")[0].casefold() == locator_name.casefold()
                    and (visible is None or o.scs_props.scs_part in visible)]
        if len(locators) > 1:
            raise RuntimeError(f"助手席の取り付け基準点 {locator_name} が複数あります。車内仕様を確認してください。")
        if locators:
            log("助手席の取り付け基準点: " + locator_name)
            return objects, locators[0].matrix_world.copy()
    return objects, None


def vehicle_scene(info, require_exterior=True):
    record = info["record"]
    locator_names = toyseat_locator_names(record["rhd"])
    locator_text = " または ".join(locator_names)
    objects, interior = scs_import(info["interior_pim"], record["variant"], record["look"],
                                   info.get("interior_base", info["project_base"]), locator_names)
    if interior is None:
        raise RuntimeError(f"車内モデルに {locator_text} 取り付け基準点がありません。仮配置で出力できません。")
    result = {"interior": interior, "exterior": None, "cabins": [], "seat_visible": False}
    reference_interior = interior.copy()
    for candidate in info.get("interiors", [])[1:]:
        candidate_objects, candidate_anchor = scs_import(
            candidate["pim"], candidate["variant"], candidate["look"], candidate["project_base"], locator_names)
        for obj in candidate_objects:
            obj.hide_set(True)
            obj.hide_render = True
        if candidate_anchor is None:
            raise RuntimeError(f"{candidate['label']}: {locator_text} 取り付け基準点がありません。")
        if max(abs(candidate_anchor[i][j] - reference_interior[i][j])
               for i in range(4) for j in range(4)) > 0.0001:
            raise RuntimeError(
                f"{candidate['label']}: 同じ車種・助手席側でもtoyseat基準点が異なります。")
    seat = info.get("seat")
    if seat:
        seat_mounts = [obj for obj in objects if obj.type == "EMPTY"
                       and obj.name.split(".")[0] == "codrv_seat"
                       and not obj.hide_get() and not obj.hide_viewport]
        if seat_mounts:
            seat_objects, _unused = scs_import(
                seat["pim"], seat.get("variant", "default"), seat.get("look", "default"),
                seat.get("project_base", info["project_base"]))
            mount = seat_mounts[0].matrix_world.copy()
            for obj in seat_objects:
                obj["passenger_seat_preview"] = True
                if obj.parent not in seat_objects:
                    obj.matrix_world = mount @ obj.matrix_world
            result["seat_visible"] = any(obj.type == "MESH" and not obj.hide_get()
                                         for obj in seat_objects)
            bpy.context.view_layer.update()
    if info.get("exterior_pim"):
        outside_objects, outside = scs_import(
            info["exterior_pim"], record["ext_variant"], record["ext_look"],
            info.get("exterior_base", info["project_base"]), locator_names)
        for obj in outside_objects:
            obj.hide_set(True)
            obj.hide_render = True
        result["exterior"] = outside
        for candidate in info.get("exteriors", [])[1:]:
            candidate_objects, candidate_anchor = scs_import(
                candidate["pim"], candidate["variant"], candidate["look"], candidate["project_base"], locator_names)
            for obj in candidate_objects:
                obj.hide_set(True)
                obj.hide_render = True
            if outside is not None and candidate_anchor is not None and max(
                    abs(candidate_anchor[i][j] - outside[i][j])
                    for i in range(4) for j in range(4)) > 0.0001:
                raise RuntimeError(
                    f"{candidate['label']}: 同じ車種・助手席側でも車外toyseat基準点が異なります。")
    for cabin in info["cabins"]:
        identity = (cabin["pim"], cabin["variant"], cabin["look"])
        cached = next((c for c in result["cabins"] if c.get("identity") == identity), None)
        if cached:
            outside = cached["anchor"]
        else:
            cabin_objects, outside = scs_import(
                cabin["pim"], cabin["variant"], cabin["look"],
                cabin.get("project_base", info["project_base"]), locator_names)
            for obj in cabin_objects:
                obj.hide_set(True)
                obj.hide_render = True
        result["cabins"].append({"unit": cabin["unit"], "anchor": outside, "identity": identity})
    # Cabin toyseat locators are the normal exterior attachment site; explicit exterior
    # interior-model locators are accepted when the cabin does not have one.
    anchors = [c["anchor"] for c in result["cabins"] if c["anchor"] is not None]
    if anchors:
        result["exterior"] = anchors[0]
        if any(max(abs(a[i][j] - anchors[0][i][j]) for i in range(4) for j in range(4)) > 0.0001 for a in anchors[1:]):
            raise RuntimeError("同じ車内仕様でもキャビン別の基準点が異なります。対象キャビンを絞ってください。")
    if result["exterior"] is None:
        if require_exterior:
            raise RuntimeError("車外側にtoyseat基準点がありません。車外表示を確認できないため出力を停止しました。")
        log("車外側にtoyseat基準点がないため、車内プレビューだけを作成します。")
    return result


def place_character(objects, anchor, transform):
    scale = float(transform["scale"]) / 100.0
    offset = Vector((float(transform["right"]), float(transform["forward"]), float(transform["up"]))) / 100
    rotation = Euler(tuple(math.radians(float(transform[k])) for k in ("pitch", "roll", "yaw")), "XYZ").to_matrix().to_4x4()
    # World +Y is forward after SCS's coordinate conversion. Never mirror a character.
    matrix = Matrix.Translation(anchor.translation + offset) @ rotation @ Matrix.Scale(scale, 4)
    root = bpy.data.objects.new("助手席_人物全体_配置", None)
    root.empty_display_type = "ARROWS"
    root.empty_display_size = 0.18
    root.show_in_front = True
    root["passenger_placement_root"] = True
    bpy.context.scene.collection.objects.link(root)
    root.matrix_world = matrix
    for obj in objects:
        if obj.parent not in objects:
            local = obj.matrix_world.copy()
            obj.parent = root
            obj.matrix_parent_inverse = Matrix.Identity(4)
            obj.matrix_world = matrix @ local
    bpy.context.view_layer.update()
    return root


def belongs_to_character(obj, root):
    current = obj
    while current is not None:
        if current == root:
            return True
        current = current.parent
    return False


def clear_preview_sightline(camera, target, character_root):
    """Hide only vehicle meshes directly in front of the seated character."""
    scene = bpy.context.scene
    hidden = []
    # Check torso, head, and lap so a dashboard or an imported cabin panel
    # cannot cover the character in either the PNG or the editable viewer.
    offsets = (Vector((0, 0, 0)), Vector((0, 0, 0.25)), Vector((0, 0, -0.2)))
    for offset in offsets:
        for _ in range(8):
            direction = target + offset - camera.location
            distance = direction.length
            if distance <= 0.001:
                break
            hit, _location, _normal, _index, obj, _matrix = scene.ray_cast(
                bpy.context.evaluated_depsgraph_get(), camera.location, direction.normalized(), distance=distance)
            if not hit or obj is None:
                break
            original = getattr(obj, "original", obj)
            if belongs_to_character(original, character_root):
                break
            original.hide_render = True
            original.hide_set(True)
            hidden.append(original.name)
            bpy.context.view_layer.update()
    if hidden:
        log("プレビュー視線上の車両メッシュを非表示: " + "、".join(dict.fromkeys(hidden)))
    return hidden


def camera_for(anchor, output, character_root):
    # A close, reproducible QA view.  It frames the seated person first and
    # keeps enough of the cabin to identify the selected vehicle.
    target = anchor.translation + Vector((0, 0.10, 0.45))
    camera_data = bpy.data.cameras.new("Passenger preview")
    camera = bpy.data.objects.new("Passenger preview", camera_data)
    bpy.context.scene.collection.objects.link(camera)
    toward_driver = 0.58 if anchor.translation.x < 0 else -0.58
    camera.location = anchor.translation + Vector((toward_driver, 0.22, 0.76))
    camera.rotation_euler = (target - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.type = "PERSP"
    camera.data.lens = 32
    camera.data.clip_start = 0.025
    bpy.context.scene.camera = camera
    clear_preview_sightline(camera, target, character_root)
    scene = bpy.context.scene
    # CPU rendering avoids opening an OpenGL offscreen context in the background worker.
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 16
    scene.cycles.use_denoising = True
    scene.world.color = (0.35, 0.35, 0.35)
    for index, offset in enumerate(((-2, 2, 3), (2, 1, 2))):
        data = bpy.data.lights.new("Preview light", "AREA")
        data.energy = 500
        data.size = 3
        light = bpy.data.objects.new("Preview light", data)
        scene.collection.objects.link(light)
        light.location = target + Vector(offset)
        light.rotation_euler = (target - light.location).to_track_quat("-Z", "Y").to_euler()
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "TEXTURE"
    scene.display.shading.show_shadows = True
    scene.render.resolution_x = 960
    scene.render.resolution_y = 720
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(output)
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                area.spaces.active.region_3d.view_distance = (camera.location - target).length
                area.spaces.active.region_3d.view_location = target
                area.spaces.active.region_3d.view_rotation = camera.rotation_euler.to_quaternion()
                area.spaces.active.region_3d.view_perspective = "CAMERA"
                area.spaces.active.clip_start = 0.025
                area.spaces.active.overlay.show_overlays = False
                area.spaces.active.shading.color_type = "TEXTURE"


def main(config):
    versions = bootstrap(config["settings"])
    check_cancel(config)
    if config["action"] == "preflight":
        return {"ok": True, "versions": versions}
    clear_scene()
    check_cancel(config)
    if config["action"] == "anchors":
        anchors = vehicle_scene(config["vehicle"])
        check_cancel(config)
        return {"ok": True, "versions": versions,
                "anchors": {key: [list(row) for row in anchors[key]]
                            for key in ("interior", "exterior")}}
    project = config["project"]
    arm, objects = imported_model(project["model"], project.get("vpd", ""))
    check_cancel(config)
    mapping = bone_mapping(arm, project.get("bone_map", {}))
    report = inspect_character(arm, objects, mapping)
    check_cancel(config)
    if config["action"] == "inspect":
        return {"ok": True, "versions": versions, **report}
    target_mode = normalized_arm_control(
        project.get("arm_control"), legacy="arm_control" not in project)["mode"] == ARM_CONTROL_TARGETS
    arm_keys = {side + key for side in ("left", "right")
                for key in ("UpperArm", "LowerArm", "Hand")}
    blocking_missing = [key for key in report["missing_bones"] if not target_mode or key not in arm_keys]
    if blocking_missing:
        raise RuntimeError("骨対応を設定してください: " + ", ".join(BONES[k] for k in blocking_missing))
    if report["missing_images"]:
        raise RuntimeError("テクスチャが不足しています:\n" + "\n".join(report["missing_images"]))
    normalize_character(arm, objects, mapping)
    source_pose = pose_snapshot(arm)
    source_world = arm.matrix_world.copy()
    adjustment_mode = project.get("bone_adjustment_mode", BONE_ADJUSTMENT_LEGACY)
    check_cancel(config)
    report["pose_fit"] = sit(arm, mapping, project["pose"], preserve_pose=bool(project.get("vpd")),
                             pose_mode=project.get("pose_mode", "legacy_angles"),
                             wrist_offsets=project.get("wrist_offsets", {}),
                             arm_control=project.get("arm_control"))
    check_cancel(config)
    missing_adjustments = (apply_bone_adjustments(arm, project.get("bone_adjustments", []))
                           if adjustment_mode == BONE_ADJUSTMENT_LEGACY else [])
    for name in missing_adjustments:
        log("補助ボーンが見つからないためスキップ: " + name)
    hidden_report = hide_accessory_bone_groups(
        arm, objects, project.get("hidden_bone_groups", []),
        check_cancelled=lambda: check_cancel(config))
    for name in hidden_report["missing"]:
        log("非表示対象のボーンが見つからないためスキップ: " + name)
    if hidden_report["requested"]:
        log(f"非表示アクセサリ: {hidden_report['faces']}面を除外")
    report["hidden_accessories"] = hidden_report
    check_cancel(config)
    chains = finger_chains(arm)
    finger_baseline = {
        name: matrix_values(arm.pose.bones[name].matrix_basis)
        for side in chains.values() for chain in side.values() for name in chain.values()
    }
    control = normalized_arm_control(
        project.get("arm_control"), legacy="arm_control" not in project,
        legacy_hand_shape=project.get("hand_shape", "open"))
    finger_report = apply_finger_pose(arm, mapping, control["fingers"])
    displayed_pose = pose_snapshot(arm)
    if adjustment_mode == BONE_ADJUSTMENT_LEGACY:
        # Compute metadata independently; keep every old visible channel intact.
        procedural_pose(arm, mapping, project, source_pose)
        neutral_pose = pose_snapshot(arm)
        restore_pose(arm, displayed_pose)
    else:
        neutral_pose = displayed_pose
        missing_adjustments = apply_bone_adjustments(
            arm, project.get("bone_adjustments", []), adjustment_mode)
    bpy.context.view_layer.update()
    check_cancel(config)
    finger_report.pop("control_frames", None)
    report["finger_pose"] = finger_report
    prepare_character_materials(objects, project.get("appearance", {}))
    anchors = vehicle_scene(config["vehicle"], require_exterior=config["action"] != "preview")
    check_cancel(config)
    placement_root = place_character(objects, anchors["interior"], config["transform"])
    if config["action"] == "preview" and config.get("preview_id"):
        bpy.context.scene["passenger_arm_context"] = json.dumps({
            "preview_id": config["preview_id"],
            "review_signature": config.get("review_signature", ""),
            "vehicle_key": config.get("vehicle_key", ""),
            "model": project["model"],
            "result_path": config.get("arm_result", ""),
            "ack_path": config.get("ack_path", ""),
            "dirty_path": config.get("dirty_path", ""),
            "armature": arm.name,
            "mapping": mapping,
            "arm_control": control,
            "bone_adjustments": project.get("bone_adjustments", []),
            "bone_adjustment_mode": adjustment_mode,
            "source_pose": {name: matrix_values(value) for name, value in source_pose.items()},
            "neutral_pose": {name: matrix_values(value) for name, value in neutral_pose.items()},
            "source_world": matrix_values(source_world),
            "pose_project": {key: project.get(key) for key in
                             ("pose", "pose_mode", "vpd", "wrist_offsets", "arm_control")},
            "finger_baseline": finger_baseline,
            "placement_root": placement_root.name,
            "placement_anchor": matrix_values(anchors["interior"]),
            "transform": config["transform"],
        }, ensure_ascii=False)
    folder = Path(config["result"]).parent
    camera_for(anchors["interior"], folder / "preview.png", placement_root)
    check_cancel(config)
    # Packed images make the editable character recoverable without touching source files.
    for image in bpy.data.images:
        check_cancel(config)
        if image.has_data and not image.packed_file and image.source == "FILE":
            try:
                image.pack()
            except RuntimeError:
                pass
    blend = folder / "editable.blend"
    check_cancel(config)
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    check_cancel(config)
    if config["action"] == "preview":
        bpy.ops.render.render(write_still=True)
        return {"ok": True, "versions": versions, "blend": str(blend), "image": str(folder / "preview.png"),
                "preview_id": config.get("preview_id", ""),
                "seat_visible": bool(anchors.get("seat_visible")),
                "anchors": {k: [list(row) for row in anchors[k]] if row is not None else None
                            for k, row in anchors.items() if k in ("interior", "exterior")},
                "missing_adjustments": missing_adjustments, **report}
    from blender_export import export_character
    models = export_character(config, objects, anchors)
    return {"ok": True, "versions": versions, "blend": str(blend), "models": models,
            "missing_adjustments": missing_adjustments, **report}


if __name__ == "__main__":
    configuration = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
    try:
        result = main(configuration)
        atomic_json(Path(configuration["result"]), result)
        log("完了: " + configuration["action"])
    except Exception as exc:
        atomic_json(Path(configuration["result"]), {"ok": False, "error": str(exc)})
        traceback.print_exc()
        raise
