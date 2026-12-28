"""Read-only local VRM bone inventory, handle test, replay and images.

Inputs: path, sha256, garments, body, optional exclude_objects. The sample
adjustments demonstrate existing bones; they are not an automatic fitting.
"""
import argparse
import collections
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import sys

import bpy
from mathutils import Matrix, Vector, Quaternion

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_pipeline as pipeline
from passenger.state import new_project, fingerprint, atomic_json, load_project, TRANSFORM_DEFAULTS

parser = argparse.ArgumentParser()
parser.add_argument("--settings", required=True)
parser.add_argument("--inputs", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--render", action="store_true")
parser.add_argument("--confirm-license-warning", action="store_true")
args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
output = Path(args.output).resolve()
assert output.is_relative_to((root / "work").resolve())
output.mkdir(parents=True, exist_ok=True)
settings = json.loads(Path(args.settings).read_text(encoding="utf-8"))
inputs = json.loads(Path(args.inputs).read_text(encoding="utf-8"))
if args.confirm_license_warning:
    # Explicit confirmation is scoped to this local test process only.
    os.environ["BLENDER_VRM_AUTOMATIC_LICENSE_CONFIRMATION"] = "true"
pipeline.bootstrap(settings)
command = output / "command.json"
command.write_text(json.dumps({"settings": settings}), encoding="utf-8")
sys.argv = ["preview_viewer.py", "--", str(command)]
namespace = runpy.run_path(str(root / "preview_viewer.py"))
viewer = namespace["setup_controls"].__globals__
viewer["signal_viewer"] = lambda *_a, **_k: None

def geometry_stamp(objects):
    digest = hashlib.sha256()
    for obj in sorted((o for o in objects if o.type == "MESH"), key=lambda o: o.name):
        digest.update(obj.name.encode())
        mesh = obj.data
        digest.update(repr([tuple(v.co) for v in mesh.vertices]).encode())
        digest.update(repr([tuple(p.vertices) for p in mesh.polygons]).encode())
        digest.update(repr([[tuple(uv.uv) for uv in layer.data] for layer in mesh.uv_layers]).encode())
        digest.update(repr([[(g.group, g.weight) for g in v.groups] for v in mesh.vertices]).encode())
    return digest.hexdigest()

def evaluated_points(objects):
    result = {}
    graph = bpy.context.evaluated_depsgraph_get()
    for obj in objects:
        if obj.type != "MESH":
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        result[obj.name] = [obj.matrix_world @ v.co for v in mesh.vertices]
        evaluated.to_mesh_clear()
    return result

def check_native_mirror(arm, mapping):
    state = viewer['state']
    initial = viewer['pose_snapshot'](arm)
    bpy.context.scene.passenger_arm_linked = True
    position_error = rotation_error = 0
    for left, right in viewer['counterpart_pairs']():
        if not left or not right:
            continue
        for source, target in ((left, right), (right, left)):
            viewer['restore_pose'](arm, initial)
            bpy.context.view_layer.update()
            state['pose_last'] = viewer['pose_snapshot'](arm)
            prior = {n: (arm.matrix_world @ arm.pose.bones[n].matrix).copy() for n in (source, target)}
            normal = pipeline.character_frame(arm, mapping)[0].normalized()
            reflection = Matrix.Identity(3)
            for r in range(3):
                for c in range(3):
                    reflection[r][c] -= 2*normal[r]*normal[c]
            bone = arm.pose.bones[source]
            location, rotation, scale = bone.matrix_basis.decompose()
            bone.matrix_basis = Matrix.LocRotScale(location+Vector((.004,-.002,.001)),
                rotation @ Quaternion((1,0,0), .09), scale)
            bpy.context.view_layer.update()
            viewer['track_direct_edits']()
            posed = {n: arm.matrix_world @ arm.pose.bones[n].matrix for n in (source, target)}
            pe = ((posed[target].translation-prior[target].translation) -
                  reflection @ (posed[source].translation-prior[source].translation)).length
            rotations = {n: posed[n].to_quaternion().to_matrix() @ prior[n].to_quaternion().to_matrix().transposed() for n in (source, target)}
            expected = reflection @ rotations[source] @ reflection
            re = max(abs(rotations[target][r][c]-expected[r][c]) for r in range(3) for c in range(3))
            assert pe <= 1e-5 and re <= 1e-5, ('native mirror', source, target, pe, re)
            position_error, rotation_error = max(position_error, pe), max(rotation_error, re)
    viewer['restore_pose'](arm, initial)
    bpy.context.view_layer.update()
    state['pose_last'] = viewer['pose_snapshot'](arm)
    viewer['collect_adjustments']()
    bpy.context.scene.passenger_arm_linked = False
    return {'position_error_m': position_error, 'rotation_matrix_error': rotation_error}

def render(folder, label, arm, mapping):
    anchor = Matrix.Translation((0, 0, .48))
    pipeline.camera_for(anchor, folder / (label + "_front.png"), viewer["state"]["placement_root"])
    scene = bpy.context.scene
    scene.render.resolution_x, scene.render.resolution_y = 640, 640
    scene.render.resolution_percentage = 100
    scene.cycles.samples = 8
    target = (pipeline.pose_point(arm, mapping, "hips") + pipeline.pose_point(arm, mapping, "head")) / 2
    for view, delta in (("front", (0, 2.6, .5)), ("side", (2.6, 0, .5))):
        scene.camera.location = target + Vector(delta)
        scene.camera.rotation_euler = (target - scene.camera.location).to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = str(folder / (label + "_" + view + ".png"))
        bpy.ops.render.render(write_still=True)

original_camera = pipeline.camera_for
def quick_camera(*a):
    original_camera(*a)
    bpy.context.scene.render.resolution_percentage = 3
    bpy.context.scene.cycles.samples = 1

reports = []
for number, entry in enumerate(inputs, 1):
    path = Path(entry["path"])
    assert fingerprint(path) == entry["sha256"], path
    folder = output / str(number)
    folder.mkdir(exist_ok=True)
    project = new_project()
    project['model'] = str(path)
    project['arm_control']['linked'] = False
    pipeline.vehicle_scene = lambda *_a, **_k: {'interior': Matrix.Translation((0,0,.48)),
        'exterior': Matrix.Translation((0,0,.48)), 'seat_visible': False}
    pipeline.camera_for = quick_camera
    config = {'action': 'preview', 'settings': settings, 'project': project,
        'vehicle': {'record': {'key': 'bone_bench_' + str(number)}},
        'transform': dict(TRANSFORM_DEFAULTS), 'preview_id': 'model-'+str(number),
        'result': str(folder/'result.json')}
    pipeline.main(config)
    arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
    objects = list(bpy.data.objects)
    mapping = pipeline.bone_mapping(arm, {})
    stamp = geometry_stamp(objects)
    counts = {"garments": collections.Counter(), "body": collections.Counter()}
    selected = {}
    body_vertices = {}
    before_scale = {bone.name: bone.matrix_basis.to_scale().copy() for bone in arm.pose.bones}
    rest_bones = {bone.name: (bone.matrix_local.copy(), bone.parent.name if bone.parent else None)
                  for bone in arm.data.bones}
    for obj in objects:
        if obj.type != "MESH":
            continue
        material_names = [m.name if m else "" for m in obj.data.materials]
        for kind in counts:
            material_vertices = set()
            for face in obj.data.polygons:
                if material_names[face.material_index] in entry[kind] and (
                    kind != "garments" or obj.name not in entry.get("exclude_objects", [])):
                    material_vertices.update(face.vertices)
            if kind == "garments":
                selected[obj.name] = material_vertices
            else:
                body_vertices[obj.name] = material_vertices
            for index in material_vertices:
                for group in obj.data.vertices[index].groups:
                    if group.weight > .01:
                        name = obj.vertex_groups[group.group].name
                        if name in arm.pose.bones:
                            counts[kind][name] += 1
    humanoid = set(mapping.values())
    # Also exclude finger joints and their end bones from clothing candidates.
    for side in pipeline.finger_chains(arm).values():
        for chain in side.values():
            humanoid.update(chain.values())
    candidates = [{"bone": name, "garment_vertices": count,
                   "body_vertices": counts["body"][name]}
                  for name, count in counts["garments"].items()
                  if name not in humanoid and count >= 5]
    candidates.sort(key=lambda row: (row["body_vertices"] > 0, -row["garment_vertices"], row["bone"]))
    # Two modest examples only; parent/child and placement are covered by the
    # dedicated fixture integration test. No optimisation against collisions.
    requested = entry.get("test_bones")
    chosen = ([next(row for row in candidates if row["bone"] == name) for name in requested]
              if requested else candidates[:2])
    viewer["setup_controls"]()
    state = viewer["state"]
    mirror_errors = check_native_mirror(arm, mapping)
    before = evaluated_points(objects)
    if args.render:
        render(folder, "before", arm, mapping)
    assert bpy.ops.passenger.select_edit_target(target='AUX') == {'FINISHED'}
    basic = [mapping[k] for k in ('hips', 'spine', 'leftUpperLeg', 'leftLowerLeg',
             'leftUpperArm', 'leftLowerArm', 'leftHand') if k in mapping]
    basic += list(pipeline.finger_chains(arm)['left']['index'].values())
    for name in [row['bone'] for row in chosen] + basic:
        bone = arm.pose.bones[name]
        location, rotation, scale = bone.matrix_basis.decompose()
        bone.matrix_basis = Matrix.LocRotScale(location + Vector((0,-.003,.001)),
            rotation @ Quaternion((1,0,0), math.radians(3)), scale)
    bpy.context.view_layer.update()
    viewer['solve_controls']()
    assert all(name in state['aux'] for name in basic)
    after = evaluated_points(objects)
    if args.render:
        render(folder, "after", arm, mapping)
    payload = viewer["result_payload"]()
    project.update(bone_adjustments=payload["bone_adjustments"], arm_control=payload["arm_control"], bone_adjustment_mode=payload["bone_adjustment_mode"])
    project["pose"]["arm"] = project["pose"]["elbow"] = 0
    atomic_json(folder / "project.json", project)
    saved = load_project(folder / "project.json")
    saved_rows = saved["bone_adjustments"]
    # A fresh source import proves replay through the production pipeline.
    config.update(project=saved, transform=payload['transform'])
    pipeline.main(config)
    arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
    objects = list(bpy.data.objects)
    restored = evaluated_points(objects)
    error = max((a - b).length for name in after for a, b in zip(after[name], restored[name]))
    assert error < 1e-5, (path.name, error)
    assert geometry_stamp(objects) == stamp
    assert all((bone.matrix_basis.to_scale() - before_scale[bone.name]).length < 1e-5
               for bone in arm.pose.bones)
    assert all((bone.parent.name if bone.parent else None) == rest_bones[bone.name][1] and
               max(abs(bone.matrix_local[r][c] - rest_bones[bone.name][0][r][c])
                   for r in range(4) for c in range(4)) < 1e-6 for bone in arm.data.bones)
    assert fingerprint(path) == entry["sha256"]
    import blender_export
    original_export = blender_export.export_character
    export_errors = []
    def checked_export(cfg, export_objects, anchors):
        points = evaluated_points(export_objects)
        difference = max((a-b).length for name in after for a,b in zip(after[name], points[name]))
        assert difference <= 1e-5, ('SCS input mismatch', difference)
        export_errors.append(difference)
        return original_export(cfg, export_objects, anchors)
    blender_export.export_character = checked_export
    try:
        config.update(action='export', base=str(folder/'base'))
        exported = pipeline.main(config)
        assert exported['models'] and len(list((folder/'base').rglob('*.pim'))) >= 2
    finally:
        blender_export.export_character = original_export
    assert fingerprint(path) == entry['sha256']
    movement = max(((before[name][i] - after[name][i]).length
                    for name, indices in selected.items() for i in indices), default=0)
    body_movement = max(((before[name][i] - after[name][i]).length
                         for name, indices in body_vertices.items() for i in indices), default=0)
    report = {"model": path.name, "candidates": candidates, "tested": chosen,
              "native_mirror": mirror_errors,
              "adjustments": saved_rows, "garment_movement_m": movement,
              "body_movement_m": body_movement, "bone_scale_unchanged": True,
              "rest_bones_parent_unchanged": True,
              "replay_error_m": error, "SCS_input_error_m": max(export_errors), "SCS_interior_exterior": True, "geometry_UV_weights_unchanged": True,
              "original_sha256": entry["sha256"],
              "limitation": "Demonstration only; garment penetration is not automatically fitted or guaranteed absent."}
    atomic_json(folder / "report.json", report)
    reports.append(report)
    print("BONE_MODEL_PASS " + json.dumps({"model": path.name, "tested": chosen,
         "movement_m": movement, "replay_error_m": error, "SCS_input_error_m": max(export_errors)}, ensure_ascii=False), flush=True)
atomic_json(output / "summary.json", reports)
print("FIVE_BONE_MODELS_PASS", len(reports))
