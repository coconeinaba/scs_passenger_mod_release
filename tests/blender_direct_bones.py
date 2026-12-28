"""Native edits, handle precedence, mirroring, validation and exact replay.

Run in an isolated Blender --background --python-exit-code 1 process.
Uses the same preview generator as the application and checks evaluated mesh.
"""
import copy
import json
from pathlib import Path
import runpy
import sys

import bpy
from mathutils import Matrix, Quaternion, Vector

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_pipeline as pipeline
from passenger.bone_pose import snapshot, restore, delta
from passenger.state import new_project, atomic_json, load_project, fingerprint, TRANSFORM_DEFAULTS

args = sys.argv[sys.argv.index("--") + 1:]
settings = json.loads((root / "settings.json").read_text(encoding="utf-8"))
folder = root / "work/direct_bones/fixture"
folder.mkdir(parents=True, exist_ok=True)
project = new_project()
project["model"] = str(root / "examples/simple_passenger.pmx")
project["arm_control"]["linked"] = False
source_hash = fingerprint(project["model"])
pipeline.vehicle_scene = lambda *_a, **_k: {"interior": Matrix.Translation((0, 0, .48)),
    "exterior": Matrix.Translation((0, 0, .48)), "seat_visible": False}
camera = pipeline.camera_for
def quick_camera(*a):
    camera(*a)
    bpy.context.scene.render.resolution_percentage = 2
    bpy.context.scene.cycles.samples = 1
pipeline.camera_for = quick_camera
config = {"action": "preview", "settings": settings, "project": project,
    "vehicle": {"record": {"key": "direct_fixture"}}, "transform": dict(TRANSFORM_DEFAULTS),
    "preview_id": "native-test", "vehicle_key": "fixture", "result": str(folder / "result.json"),
    "arm_result": str(folder / "ipc.json")}
result = pipeline.main(config)
command = folder / "command.json"
atomic_json(command, {"settings": settings, "blend": result["blend"]})
sys.argv = ["preview_viewer.py", "--", str(command)]
viewer = runpy.run_path(str(root / "preview_viewer.py"))["refresh"].__globals__
viewer["signal_viewer"] = lambda *_a, **_k: None
viewer["refresh"]()
state = viewer["state"]
arm = state["arm"]
assert arm, state["message"]
scene = bpy.context.scene
assert bpy.ops.passenger.select_edit_target(target="AUX") == {"FINISHED"}
assert bpy.context.mode == "POSE" and bpy.context.object == arm
assert not any(b.use_connect for b in arm.data.bones)
initial_rest = viewer["rest_snapshot"](arm)
initial_pose = snapshot(arm)
names = state["mapping"]
assert not state["aux"], state["aux"]

def edit(name, movement=(0, 0, 0), angle=0):
    bone = arm.pose.bones[name]
    location, rotation, scale = bone.matrix_basis.decompose()
    bone.matrix_basis = Matrix.LocRotScale(location + Vector(movement),
        rotation @ Quaternion((1, 0, 0), angle), scale)

def tick():
    bpy.context.view_layer.update()
    viewer["solve_controls"]()

def clean():
    restore(arm, initial_pose)
    tick()
    assert not state["aux"], state["aux"]

# Parent movement must not register descendants.  Returning to neutral removes
# a never-saved row, including a movement smaller than the documented tolerance.
hips = names["hips"]
edit(hips, (.012, -.004, .003), .08)
tick()
assert set(state["aux"]) == {hips}
assert state["dirty"]
clean()
edit(hips, (0.0000005, 0, 0), 0.000005)
tick()
assert not state["aux"]
clean()

# Multiple basic bones and auxiliary bones are collected without registration.
tested = [names[k] for k in ("hips", "spine", "leftUpperLeg", "leftLowerLeg",
                            "leftUpperArm", "leftLowerArm", "leftHand")]
chains = pipeline.finger_chains(arm)
tested += list(chains["left"]["index"].values()) + ["sample_hair", "sample_hat"]
for i, name in enumerate(tested):
    edit(name, (.002, -.001, .0005) if i % 2 else (0, 0, 0), .035 if i % 3 else 0)
tick()
assert all(name in state["aux"] for i, name in enumerate(tested) if i % 2 or i % 3)
payload = viewer["result_payload"]()
assert payload["schema_version"] == 5 and payload["bone_adjustment_mode"] == "pose_channel_delta"
for name in tested:
    if name in state["aux"]:
        assert delta(name, state["neutral"][name], arm.pose.bones[name].matrix_basis)
clean()

# Bidirectional native linkage and simultaneous edits (no double mirroring).
scene.passenger_arm_linked = True
for suffix in ("UpperArm", "LowerArm", "Hand"):
    left, right = names["left" + suffix], names["right" + suffix]
    for source, target in ((left, right), (right, left)):
        prior = {n: (arm.matrix_world @ arm.pose.bones[n].matrix).copy() for n in (source,target)}
        normal = pipeline.character_frame(arm,names)[0].normalized()
        reflection = Matrix.Identity(3)
        for r in range(3):
            for c in range(3):
                reflection[r][c] -= 2*normal[r]*normal[c]
        edit(source, (.004, -.002, .001), .09)
        tick()
        assert source in state["aux"] and target in state["aux"]
        posed = {n: arm.matrix_world @ arm.pose.bones[n].matrix for n in (source,target)}
        position_error = ((posed[target].translation-prior[target].translation) -
                          reflection @ (posed[source].translation-prior[source].translation)).length
        rotations = {n: posed[n].to_quaternion().to_matrix() @ prior[n].to_quaternion().to_matrix().transposed()
                     for n in (source,target)}
        expected_rotation = reflection @ rotations[source] @ reflection
        rotation_error = max(abs(rotations[target][r][c]-expected_rotation[r][c]) for r in range(3) for c in range(3))
        assert position_error < 1e-5 and rotation_error < 1e-5, (suffix, source, 'visual mirror', position_error, rotation_error)
        mirror = arm.pose.bones[target].matrix_basis.copy()
        viewer["mirror_direct"](source, target)
        assert not viewer["matrix_changed"](arm.pose.bones[target].matrix_basis, mirror, 1e-6)
        clean()
left, right = names["leftHand"], names["rightHand"]
edit(left, (.003, 0, 0), .08)
edit(right, (-.006, .002, 0), -.12)
both = {n: arm.pose.bones[n].matrix_basis.copy() for n in (left, right)}
tick()
assert all(not viewer["matrix_changed"](arm.pose.bones[n].matrix_basis, both[n], 1e-7) for n in both)
clean()
for joint in ("base", "middle", "tip"):
    left, right = chains["left"]["index"][joint], chains["right"]["index"][joint]
    edit(left, (0, .003, 0), .1)
    tick()
    assert right in state["aux"]
    clean()
missing = names.pop("rightHand")
edit(names["leftHand"], (.003, 0, 0), .08)
tick()
assert missing not in state["aux"] and "反対側" in state["message"]
names["rightHand"] = missing
scene.passenger_arm_linked = False
clean()

# Dedicated arm controls replace three arm corrections, preserving fingers,
# torso, legs and clothes.  A subsequent direct edit overrides that baseline.
edit(hips, (.005, 0, 0), .03)
for name in viewer["arm_region"]("left"):
    edit(name, (0, .003, 0), .07)
index = chains["left"]["index"]
for name in index.values():
    edit(name, (0, .001, 0), .1)
edit("sample_hair", (.003, 0, 0), .05)
tick()
scene.passenger_show_elbows = True
scene.passenger_gizmo_mode = "MOVE"
state["controls"][("left", "elbow")].location.y += .02
tick()
assert not viewer["arm_region"]("left").intersection(state["aux"])
assert hips in state["aux"] and "sample_hair" in state["aux"]
assert set(index.values()).issubset(state["aux"])
edit(names["leftLowerArm"], (.002, 0, 0), .06)
tick()
assert names["leftLowerArm"] in state["aux"]
state["finger_controls"][("left", "index", "base")].matrix_world @= Matrix.Rotation(.04, 4, "X")
tick()
assert not set(index.values()).intersection(state["aux"])
assert names["leftLowerArm"] in state["aux"] and hips in state["aux"]

# Linked handle replacement clears both arms, leaving other regions untouched.
scene.passenger_arm_linked = True
for name in viewer["arm_region"]("right"):
    edit(name, (.002, 0, 0), .04)
tick()
scene.passenger_gizmo_mode = "MOVE"
state["controls"][("left", "hand")].location.y += .015
tick()
assert not set.union(viewer["arm_region"]("left"), viewer["arm_region"]("right")).intersection(state["aux"])
assert hips in state["aux"] and "sample_hair" in state["aux"]

# Prohibited changes reject IPC and retain the current copy for Undo.
assert bpy.ops.passenger.apply_arm_targets() == {"FINISHED"}
ipc = Path(config["arm_result"]).read_bytes()
before = snapshot(arm)
arm.pose.bones[hips].scale.x *= 1.2
bpy.context.view_layer.update()
try:
    bpy.ops.passenger.apply_arm_targets()
except RuntimeError:
    pass
assert Path(config["arm_result"]).read_bytes() == ipc and state["dirty"]
assert arm.pose.bones[hips].scale.x > 1.1
restore(arm, before)
tick()
arm.pose.bones[hips].scale.x *= -1
arm.pose.bones[hips].scale.y *= -1
bpy.context.view_layer.update()
try:
    bpy.ops.passenger.apply_arm_targets()
except RuntimeError:
    pass
assert Path(config['arm_result']).read_bytes() == ipc
restore(arm, before)
tick()
bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.object.select_all(action="DESELECT")
arm.select_set(True)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
arm.data.edit_bones[hips].head.x += .01
bpy.ops.object.mode_set(mode="POSE")
try:
    bpy.ops.passenger.apply_arm_targets()
except RuntimeError:
    pass
assert Path(config["arm_result"]).read_bytes() == ipc
bpy.ops.object.mode_set(mode="EDIT")
arm.data.edit_bones[hips].head.x -= .01
bpy.ops.object.mode_set(mode="POSE")
tick()
assert all(not viewer['matrix_changed'](Matrix(row['matrix']), Matrix(initial_rest[name]['matrix']), 1e-6)
           for name, row in viewer['rest_snapshot'](arm).items())

# Adding and deleting a bone must also reject IPC without discarding edits.
bpy.ops.object.mode_set(mode='EDIT')
extra = arm.data.edit_bones.new('unsupported_test_bone')
extra.head, extra.tail = (0,0,0), (0,0,.1)
bpy.ops.object.mode_set(mode='POSE')
try:
    bpy.ops.passenger.apply_arm_targets()
except RuntimeError:
    pass
assert Path(config['arm_result']).read_bytes() == ipc
assert 'unsupported_test_bone' in arm.data.bones
bpy.ops.object.mode_set(mode='EDIT')
arm.data.edit_bones.remove(arm.data.edit_bones['unsupported_test_bone'])
leaf = arm.data.edit_bones['sample_hat']
leaf_data = (leaf.head.copy(), leaf.tail.copy(), leaf.roll, leaf.parent.name if leaf.parent else None)
arm.data.edit_bones.remove(leaf)
bpy.ops.object.mode_set(mode='POSE')
try:
    bpy.ops.passenger.apply_arm_targets()
except RuntimeError:
    pass
assert Path(config['arm_result']).read_bytes() == ipc
assert 'sample_hat' not in arm.data.bones
bpy.ops.object.mode_set(mode='EDIT')
leaf = arm.data.edit_bones.new('sample_hat')
leaf.head, leaf.tail, leaf.roll = leaf_data[:3]
leaf.parent = arm.data.edit_bones.get(leaf_data[3]) if leaf_data[3] else None
bpy.ops.object.mode_set(mode='POSE')
restore(arm, before)
tick()

# Persist deltas and compare the evaluated mesh, including parents and basic
# bones, after reload.  Applying twice must not accumulate corrections.
assert bpy.ops.passenger.apply_arm_targets() == {"FINISHED"}
first = json.loads(Path(config["arm_result"]).read_text())
assert bpy.ops.passenger.apply_arm_targets() == {"FINISHED"}
second = json.loads(Path(config["arm_result"]).read_text())
assert first["bone_adjustments"] == second["bone_adjustments"]
expected = {}
graph = bpy.context.evaluated_depsgraph_get()
for obj in bpy.data.objects:
    if obj.type == "MESH":
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        expected[obj.name] = [obj.matrix_world @ v.co for v in mesh.vertices]
        evaluated.to_mesh_clear()
project.update({k: first[k] for k in ("arm_control", "bone_adjustments", "bone_adjustment_mode")})
project["pose"]["arm"] = project["pose"]["elbow"] = 0
project["wrist_offsets"] = {}
atomic_json(folder / "saved.json", project)
project = load_project(folder / "saved.json")
config.update(project=project, transform=first["transform"])
pipeline.main(config)
graph = bpy.context.evaluated_depsgraph_get()
maximum = 0
for name, points in expected.items():
    obj = bpy.data.objects[name]
    evaluated = obj.evaluated_get(graph)
    mesh = evaluated.to_mesh()
    maximum = max(maximum, max((p - obj.matrix_world @ v.co).length for p, v in zip(points, mesh.vertices)))
    evaluated.to_mesh_clear()
assert maximum <= 1e-5, ("replay", maximum)
assert fingerprint(project["model"]) == source_hash
parent_only = new_project()
parent_only['model'] = project['model']
parent_only['bone_adjustments'] = [{'bone': hips, 'x': 2, 'y': 0, 'z': 0,
                                  'translation': {'x': .005, 'y': 0, 'z': 0}}]
config.update(project=parent_only, preview_id='parent-follow-only')
result = pipeline.main(config)
atomic_json(command, {'settings':settings, 'blend':result['blend'], 'parent_follow':True})
viewer['refresh']()
assert set(viewer['state']['aux']) == {hips}, viewer['state']['aux']

# The application's next-action Apply must use the existing operator once,
# preserve the loaded pose, and reject stale/unsupported requests without reload.
signals = []
viewer['signal_viewer'] = lambda name, data: signals.append((name, data))
current_arm = viewer['state']['arm']
before_apply = snapshot(current_arm)
loaded_stamp = viewer['state']['loaded_stamp']
request = {'action': 'apply', 'settings': settings, 'blend': result['blend'],
           'preview_id': viewer['state']['context']['preview_id'], 'request_id': 'apply-current'}
atomic_json(command, request)
viewer['refresh']()
assert signals[-1][1]['apply_request_id'] == 'apply-current'
assert not signals[-1][1]['apply_error'], signals[-1]
assert viewer['state']['arm'] == current_arm and viewer['state']['loaded_stamp'] == loaded_stamp
assert all(not viewer['matrix_changed'](current_arm.pose.bones[name].matrix_basis,
           matrix, 1e-6) for name, matrix in before_apply.items())
reflected = Path(config['arm_result']).read_bytes()
viewer['refresh']()
assert Path(config['arm_result']).read_bytes() == reflected, 'Apply request replayed'
atomic_json(command, {**request, 'preview_id': 'stale', 'request_id': 'apply-stale'})
viewer['refresh']()
assert signals[-1][1]['apply_error'] and Path(config['arm_result']).read_bytes() == reflected
assert viewer['state']['arm'] == current_arm and viewer['state']['loaded_stamp'] == loaded_stamp
current_arm.pose.bones[hips].scale.z *= 1.01
bpy.context.view_layer.update()
atomic_json(command, {**request, 'request_id': 'apply-unsupported'})
viewer['refresh']()
assert signals[-1][1]['apply_error'] and Path(config['arm_result']).read_bytes() == reflected
assert viewer['state']['dirty'] and current_arm.pose.bones[hips].scale.z > 1
assert viewer['state']['arm'] == current_arm and viewer['state']['loaded_stamp'] == loaded_stamp
restore(current_arm, before_apply)

report = {"all_basic_bones": True, "unregistered_return": True, "parents": True,
    "app_apply_no_reload": True, "app_apply_stale_and_unsupported_rejected": True,
    "saved_parent_follow_not_registered": True,
    "linked_both_directions": True, "simultaneous": True, "missing_counterpart": True,
    "arm_finger_handle_precedence": True, "scale_and_rest_rejected": True, "add_delete_rejected": True,
    "reapply_no_accumulation": True, "saved_reload_vertex_error_m": maximum}
atomic_json(folder / "validation.json", report)
print("DIRECT_BONES_PASS " + json.dumps(report))
