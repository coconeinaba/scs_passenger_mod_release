"""Preserve old ordering, then convert visible old poses to channel deltas."""
import copy
import json
from pathlib import Path
import runpy
import sys

import bpy
from mathutils import Matrix

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_pipeline as pipeline
from passenger.bone_pose import snapshot, restore
from passenger.state import new_project, atomic_json, load_project, TRANSFORM_DEFAULTS

folder = root / 'work/direct_bones/legacy'
folder.mkdir(parents=True, exist_ok=True)
settings = json.loads((root/'settings.json').read_text())
pipeline.bootstrap(settings)
project = new_project()
project.update(schema_version=12, model=str(root/'examples/simple_passenger.pmx'))
project.pop('bone_adjustment_mode')
project['bone_adjustments'] = [
    {'bone': 'hips', 'x': 3, 'y': -2, 'z': 1, 'translation': {'x': .004, 'y': -.002}},
    {'bone': 'leftLowerArm', 'x': -7, 'y': 5, 'z': 2, 'translation': {'z': .003}},
    {'bone': 'sample_hair', 'x': 10, 'y': 0, 'z': -5}]
atomic_json(folder/'original.json', project)
original = (folder/'original.json').read_bytes()
project = load_project(folder/'original.json')
pipeline.clear_scene()
arm, objects = pipeline.imported_model(project['model'])
mapping = pipeline.bone_mapping(arm, {})
pipeline.normalize_character(arm, objects, mapping)
pipeline.sit(arm, mapping, project['pose'], pose_mode=project['pose_mode'],
             wrist_offsets=project['wrist_offsets'], arm_control=project['arm_control'])
pipeline.apply_bone_adjustments(arm, project['bone_adjustments'])
pipeline.apply_finger_pose(arm, mapping, project['arm_control']['fingers'])
expected_basis = snapshot(arm)
pipeline.vehicle_scene = lambda *_a, **_k: {'interior': Matrix.Translation((0,0,.48)),
    'exterior': Matrix.Translation((0,0,.48)), 'seat_visible': False}
camera = pipeline.camera_for
def quick_camera(*a):
    camera(*a)
    bpy.context.scene.render.resolution_percentage = 2
    bpy.context.scene.cycles.samples = 1
pipeline.camera_for = quick_camera
config = {'action': 'preview', 'settings': settings, 'project': project,
    'vehicle': {'record': {'key': 'legacy_fixture'}}, 'transform': dict(TRANSFORM_DEFAULTS),
    'preview_id': 'legacy-test', 'result': str(folder/'result.json')}
result = pipeline.main(config)
arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
legacy_error = max(abs(b.matrix_basis[r][c]-expected_basis[b.name][r][c])
                   for b in arm.pose.bones for r in range(4) for c in range(4))
assert legacy_error < 1e-6, legacy_error
command = folder/'command.json'
atomic_json(command, {'settings': settings, 'blend': result['blend']})
sys.argv = ['preview_viewer.py', '--', str(command)]
viewer = runpy.run_path(str(root/'preview_viewer.py'))['refresh'].__globals__
viewer['signal_viewer'] = lambda *_a, **_k: None
viewer['refresh']()
state = viewer['state']
arm = state['arm']
assert arm, state['message']
expected = {}
graph = bpy.context.evaluated_depsgraph_get()
for obj in bpy.data.objects:
    if obj.type == 'MESH':
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        expected[obj.name] = [obj.matrix_world @ v.co for v in mesh.vertices]
        evaluated.to_mesh_clear()
payload = viewer['result_payload']()
project.update({k: payload[k] for k in ('arm_control','bone_adjustments','bone_adjustment_mode')})
project['pose']['arm'] = project['pose']['elbow'] = 0
project['wrist_offsets'] = {}
config.update(project=project, transform=payload['transform'])
pipeline.main(config)
graph = bpy.context.evaluated_depsgraph_get()
conversion_error = 0
for name, points in expected.items():
    obj = bpy.data.objects[name]
    evaluated = obj.evaluated_get(graph)
    mesh = evaluated.to_mesh()
    conversion_error = max(conversion_error, max((p-obj.matrix_world @ v.co).length
                                              for p,v in zip(points, mesh.vertices)))
    evaluated.to_mesh_clear()
assert conversion_error <= 1e-5, conversion_error
assert (folder/'original.json').read_bytes() == original
report = {'legacy_basis_error': legacy_error, 'conversion_vertex_error_m': conversion_error,
          'old_json_unchanged': True, 'old_order_preserved': True}
atomic_json(folder/'validation.json', report)
print('LEGACY_BONES_PASS ' + json.dumps(report))
