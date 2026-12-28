"""Blender authoring script: original sample and original demonstration seat only."""
import json
import sys
from pathlib import Path

import bpy
from mathutils import Matrix

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import blender_pipeline as pipeline
from passenger.state import new_project, TRANSFORM_DEFAULTS
from passenger.toolchain import tool_settings

folder = ROOT / "work/manual_scene"
folder.mkdir(parents=True, exist_ok=True)


def original_seat(_vehicle, **_kwargs):
    anchor = Matrix.Translation((0, 0, .48))
    for name, location, scale in (("Demo seat", (0,.07,.39), (.30,.30,.08)),
                                  ("Demo back", (0,-.25,.77), (.31,.07,.38)),
                                  ("Demo floor", (0,0,-.04), (.75,.75,.04))):
        bpy.ops.mesh.primitive_cube_add(size=2, location=location)
        obj = bpy.context.object
        obj.name = name
        obj.scale = scale
        obj["passenger_vehicle"] = True
        mat = bpy.data.materials.new(name)
        mat.diffuse_color = (.16,.21,.27,1) if name != "Demo floor" else (.8,.85,.88,1)
        obj.data.materials.append(mat)
    return {"interior": anchor, "exterior": anchor, "seat_visible": True}


pipeline.vehicle_scene = original_seat
original_camera = pipeline.camera_for
def demonstration_camera(anchor, output, root):
    original_camera(anchor, output, root)
    camera = bpy.context.scene.camera
    target = pipeline.Vector((0, 0, 1.0))
    camera.location = (2.1, 3.1, 2.3)
    camera.rotation_euler = (target - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.lens = 52
pipeline.camera_for = demonstration_camera
project = new_project()
project["model"] = str(ROOT / "examples/simple_passenger.pmx")
project["bone_adjustments"] = [{"bone":"sample_hair","x":0,"y":0,"z":0}]
result = pipeline.main({"action":"preview", "settings":tool_settings(), "project":project,
                        "vehicle":{}, "transform":dict(TRANSFORM_DEFAULTS),
                        "preview_id":"manual-original", "vehicle_key":"demo",
                        "result":str(folder / "result.json")})
(folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
