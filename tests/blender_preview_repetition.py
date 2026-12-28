"""Toggle a generated accessory through twenty production preview reloads."""
import json
from pathlib import Path
import runpy
import sys

import bpy
from mathutils import Matrix

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_pipeline as pipeline
from passenger.state import new_project, atomic_json, fingerprint, TRANSFORM_DEFAULTS

folder = root/'work/direct_bones/repetition'
folder.mkdir(parents=True, exist_ok=True)
settings = json.loads((root/'settings.json').read_text())
project = new_project()
project['model'] = str(root/'examples/simple_passenger.pmx')
project['bone_adjustments'] = [{'bone': 'sample_hair', 'x': 3, 'y': 2, 'z': 1,
                              'translation': {'z': .003}}]
original = fingerprint(project['model'])
pipeline.vehicle_scene = lambda *_a, **_k: {'interior': Matrix.Translation((0,0,.48)),
    'exterior': Matrix.Translation((0,0,.48)), 'seat_visible': False}
camera = pipeline.camera_for
def quick_camera(*a):
    camera(*a)
    bpy.context.scene.render.resolution_percentage = 1
    bpy.context.scene.cycles.samples = 1
pipeline.camera_for = quick_camera
command = folder/'command.json'
atomic_json(command, {'settings':settings})
sys.argv = ['preview_viewer.py', '--', str(command)]
viewer = runpy.run_path(str(root/'preview_viewer.py'))['refresh'].__globals__
viewer['signal_viewer'] = lambda *_a, **_k: None
counts=[]
for i in range(20):
    project['hidden_bone_groups'] = ['sample_hat'] if i % 2 else []
    result = pipeline.main({'action':'preview', 'project':project, 'settings':settings,
        'vehicle':{'record':{'key':'repeat'}}, 'transform':dict(TRANSFORM_DEFAULTS),
        'result':str(folder/'result.json'), 'preview_id':'repeat-'+str(i)})
    counts.append(result['hidden_accessories']['faces'])
    assert (counts[-1] > 0) == bool(i%2)
    atomic_json(command, {'settings':settings, 'blend':result['blend'], 'iteration':i})
    viewer['refresh']()
    assert viewer['state']['arm'] and not viewer['state']['dirty'], viewer['state']['message']
    assert 'sample_hair' in viewer['state']['aux']
    bpy.ops.passenger.select_edit_target(target='AUX')
    bpy.ops.passenger.select_edit_target(target='ARMS')
assert fingerprint(project['model']) == original
atomic_json(folder/'validation.json', {'cycles':20, 'hidden_faces':counts, 'source_unchanged':True})
print('PREVIEW_REPETITION_PASS', counts)
