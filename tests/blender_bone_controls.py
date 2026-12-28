"""Blender integration of native bone editing, replay and actual SCS export."""
import copy
import json
from pathlib import Path
import runpy
import sys

import bpy
from mathutils import Matrix, Vector

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_pipeline as pipeline
from passenger.state import new_project, TRANSFORM_DEFAULTS, atomic_json, load_project, fingerprint

args = sys.argv[sys.argv.index("--") + 1:]
settings = json.loads(Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8"))
real_mode = "--project" in args
folder = root / ("work/bone_integration_real" if real_mode else "work/bone_integration")
folder.mkdir(exist_ok=True)
project = load_project(args[args.index("--project") + 1]) if real_mode else new_project()
if real_mode:
    tested_bones = [row["bone"] for row in project["bone_adjustments"][:2]]
    assert len(tested_bones) == 2, "Provide two existing non-humanoid garment bones"
    project["bone_adjustments"] = []
else:
    project["model"] = str(root / "examples/simple_passenger.pmx")
    tested_bones = ["sample_hair", "sample_hat"]
source_hash = fingerprint(project["model"])
# Give the in-memory CC0 fixture a garment-like parent/child chain. This does
# not modify its PMX or any user model, and avoids using a humanoid reference
# bone as a clothing control in the replay test.
original_import = pipeline.imported_model
def fixture_import(*args):
    arm, objects = original_import(*args)
    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    arm.data.edit_bones["sample_hat"].parent = arm.data.edit_bones["sample_hair"]
    bpy.ops.object.mode_set(mode="OBJECT")
    return arm, objects
if not real_mode:
    pipeline.imported_model = fixture_import
pipeline.vehicle_scene = lambda *_a, **_k: {
    "interior": Matrix.Translation((0, 0, .48)),
    "exterior": Matrix.Translation((0, 0, .48)), "seat_visible": False}
original_camera = pipeline.camera_for
def quick_camera(*args):
    original_camera(*args)
    bpy.context.scene.render.resolution_percentage = 2
    bpy.context.scene.cycles.samples = 1
pipeline.camera_for = quick_camera
config = {"action": "preview", "settings": settings, "project": project,
          "vehicle": {"record": {"key": "bone_fixture"}}, "transform": dict(TRANSFORM_DEFAULTS),
          "preview_id": "bone-test", "vehicle_key": "fixture",
          "result": str(folder / "result.json")}
result = pipeline.main(config)
command = folder / "command.json"
command.write_text(json.dumps({"settings": settings, "blend": result["blend"]}), encoding="utf-8")
sys.argv = ["preview_viewer.py", "--", str(command)]
namespace = runpy.run_path(str(root / "preview_viewer.py"))
viewer = namespace["refresh"].__globals__
viewer["signal_viewer"] = lambda *_a, **_k: None
viewer["refresh"]()
state = viewer["state"]
arm = state["arm"]
assert arm and not state["aux"]
assert not hasattr(bpy.types, "PASSENGER_PT_clothing")
base_mesh = {o.name: [tuple(v.co) for v in o.data.vertices]
             for o in bpy.data.objects if o.type == "MESH"}
base_scale = {b.name: b.matrix_basis.to_scale() for b in arm.pose.bones}

def register(name):
    assert bpy.ops.passenger.select_auxiliary_bone() == {"FINISHED"}
    arm.data.bones.active = arm.data.bones[name]
    for bone in arm.data.bones:
        bone.select = bone.name == name
    assert bpy.ops.passenger.register_auxiliary() == {"FINISHED"}
    assert bpy.context.mode == "POSE"
    assert name in state["aux"]
    bpy.context.scene.passenger_aux_bone = name

register(tested_bones[0])
register(tested_bones[0])
assert len(state["aux"]) == 1

def move_control(delta, rotation=0):
    name = bpy.context.scene.passenger_aux_bone
    bone = arm.pose.bones[name]
    matrix = arm.matrix_world @ bone.matrix
    matrix.translation += Vector(delta)
    if rotation:
        matrix = Matrix.Translation(matrix.translation) @ Matrix.Rotation(rotation, 4, 'Z') @ matrix.to_3x3().to_4x4()
    parent = bone.parent
    kwargs = {'parent_matrix': parent.matrix, 'parent_matrix_local': parent.bone.matrix_local} if parent else {}
    bone.matrix_basis = bone.bone.convert_local_to_pose(arm.matrix_world.inverted() @ matrix,
                    bone.bone.matrix_local, invert=True, **kwargs)
    bpy.context.view_layer.update()
    viewer['solve_controls']()
    actual = arm.matrix_world @ bone.matrix
    error = max(abs(actual[r][c]-matrix[r][c]) for r in range(3) for c in range(4))
    assert error < 1e-5, ('native edit mismatch', error)


move_control((.02, -.01, .015))
assert state["aux"][tested_bones[0]].get("translation")
move_control((0, 0, 0), .15)
register(tested_bones[1])
move_control((0, .01, 0), -.05)
hair_values = copy.deepcopy(state["aux"][tested_bones[0]])
bpy.context.scene.passenger_aux_bone = tested_bones[0]
assert state["aux"][tested_bones[0]] == hair_values
move_control((-.005, .004, 0), .02)

# Placement rotates/scales the character and its controls without changing the
# saved local bone corrections. Subsequent edits must still replay exactly.
root_obj = state["placement_root"]
previous = root_obj.matrix_world.copy()
root_obj.matrix_world = Matrix.Translation((.05, -.03, .55)) @ Matrix.Rotation(.3, 4, "Z") @ Matrix.Scale(1.25, 4)
bpy.context.view_layer.update()
viewer["normalize_placement_root"]()
move_control((.004, 0, -.003), .03)
assert all((b.matrix_basis.to_scale() - base_scale[b.name]).length < 1e-5 for b in arm.pose.bones)
for name, vertices in base_mesh.items():
    assert vertices == [tuple(v.co) for v in bpy.data.objects[name].data.vertices]
payload = json.loads(json.dumps(viewer["result_payload"]()))
assert "clothing_correction" not in payload
assert payload["schema_version"] == 5
project.update(arm_control=payload["arm_control"], bone_adjustments=payload["bone_adjustments"], bone_adjustment_mode=payload["bone_adjustment_mode"])
project["pose"]["arm"] = project["pose"]["elbow"] = 0
saved = folder / "saved.json"
atomic_json(saved, project)
project = load_project(saved)
config.update(project=project, transform=payload["transform"])
expected_basis = {name: arm.pose.bones[name].matrix_basis.copy() for name in state["aux"]}
expected_bones = {bone.name: (arm.matrix_world @ bone.matrix).copy() for bone in arm.pose.bones}
expected_vertices = {}
depsgraph = bpy.context.evaluated_depsgraph_get()
for obj in bpy.data.objects:
    if obj.type == "MESH" and obj.name in base_mesh:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        expected_vertices[obj.name] = [obj.matrix_world @ v.co for v in mesh.vertices]
        evaluated.to_mesh_clear()
replayed = pipeline.main(config)
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
basis_error = max(abs(arm.pose.bones[name].matrix_basis[r][c] - basis[r][c])
                  for name, basis in expected_basis.items() for r in range(4) for c in range(4))
assert basis_error < 1e-5, ("basis replay", basis_error)
depsgraph = bpy.context.evaluated_depsgraph_get()
mesh_error = 0
for name, expected in expected_vertices.items():
    obj = bpy.data.objects[name]
    evaluated = obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    mesh_error = max(mesh_error, max((a - obj.matrix_world @ v.co).length for a, v in zip(expected, mesh.vertices)))
    evaluated.to_mesh_clear()
if mesh_error >= 1e-5:
    print("REPLAY_BONE_DIAG", sorted((max(abs((arm.matrix_world @ bone.matrix)[r][c] -
        expected_bones[bone.name][r][c]) for r in range(4) for c in range(4)), bone.name)
        for bone in arm.pose.bones)[-8:])
assert mesh_error < 1e-5, ("mesh replay", mesh_error)
command.write_text(json.dumps({"settings": settings, "blend": replayed["blend"]}), encoding="utf-8")
viewer["state"]["mtime"] = None
viewer["refresh"]()
state = viewer["state"]
assert state["aux"][tested_bones[0]].get("translation")
bpy.context.scene.passenger_aux_bone = tested_bones[0]
assert bpy.ops.passenger.reset_auxiliary() == {"FINISHED"}
assert state["aux"][tested_bones[0]] == {"x": 0.0, "y": 0.0, "z": 0.0}
assert all(abs(state["arm"].pose.bones[tested_bones[0]].matrix_basis[r][c] -
               state["aux_baseline"][tested_bones[0]][r][c]) < 1e-5 for r in range(4) for c in range(4))
config.update(action="export", base=str(folder / "base"))
import blender_export
original_export = blender_export.export_character
def checked_export(cfg, objects, anchors):
    graph = bpy.context.evaluated_depsgraph_get()
    for obj in objects:
        if obj.type == "MESH" and obj.name in expected_vertices:
            evaluated = obj.evaluated_get(graph)
            mesh = evaluated.to_mesh()
            error = max((a - obj.matrix_world @ v.co).length
                        for a, v in zip(expected_vertices[obj.name], mesh.vertices))
            evaluated.to_mesh_clear()
            assert error < 1e-5, ("export differs from edited preview", error)
    return original_export(cfg, objects, anchors)
blender_export.export_character = checked_export
exported = pipeline.main(config)
assert exported["models"] and len(list((folder / "base").rglob("*.pim"))) >= 2
assert fingerprint(project["model"]) == source_hash
print("BONE_CONTROLS_PASS " + json.dumps({"basis_replay_error": basis_error,
      "mesh_replay_error_m": mesh_error, "registration": True, "fixture_parent_child": not real_mode,
      "placement_scale": True, "mesh_unchanged": True, "SCS_export": True}))
