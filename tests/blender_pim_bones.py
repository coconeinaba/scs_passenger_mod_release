"""Verify written PIM position streams against the evaluated source preview.

Run after blender_bone_models.py with -- five-model output directory.
UV/material splits duplicate vertices; compare positions by nearest distance.
"""
import json
from pathlib import Path
import re
import sys

import bpy
from mathutils import Matrix, Vector
from mathutils.kdtree import KDTree

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_pipeline as pipeline
from passenger.state import atomic_json

folder = Path(sys.argv[sys.argv.index('--')+1]).resolve()
assert folder.is_relative_to(root/'work')
pipeline.bootstrap(json.loads((root/'settings.json').read_text()))
from io_scs_tools.utils.convert import convert_location_to_scs, string_to_number

reports = json.loads((folder/'summary.json').read_text(encoding='utf-8'))
for i, report in enumerate(reports, 1):
    model_folder = folder/str(i)
    bpy.ops.wm.open_mainfile(filepath=str(model_folder/'editable.blend'), use_scripts=False)
    graph = bpy.context.evaluated_depsgraph_get()
    points = []
    anchor = Matrix.Translation((0,0,.48))
    for obj in bpy.data.objects:
        if obj.type != 'MESH':
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        points.extend(convert_location_to_scs(anchor.inverted() @ obj.matrix_world @ v.co)
                      for v in mesh.vertices)
        evaluated.to_mesh_clear()
    tree = KDTree(len(points))
    for index, point in enumerate(points):
        tree.insert(point, index)
    tree.balance()
    differences = {}
    for path in model_folder.rglob('*.pim'):
        count, maximum, reading = 0, 0.0, False
        for line in path.read_text().splitlines():
            if 'Tag: "_POSITION"' in line:
                reading = True
                continue
            if reading and '}' in line:
                reading = False
            if reading:
                match = re.search(r'\(\s*(&[0-9a-fA-F]+)\s+(&[0-9a-fA-F]+)\s+(&[0-9a-fA-F]+)\s*\)', line)
                if match:
                    position = Vector(tuple(string_to_number(value) for value in match.groups()))
                    _co, _index, distance = tree.find(position)
                    maximum = max(maximum, distance)
                    count += 1
        assert count and maximum + report['SCS_input_error_m'] <= 1e-5, (path, count, maximum)
        differences[path.stem] = {'vertices': count, 'max_position_error_m': maximum}
    assert len(differences) == 2
    report['written_PIM'] = differences
    print('PIM_BONES_PASS', report['model'], differences, flush=True)
atomic_json(folder/'summary.json', reports)
