"""Read-only Blender regression for returning from bones to pose handles.

Blender --background --python-exit-code 1 --python this_file -- preview_command.json --bone garment_bone
"""
import copy
import json
from pathlib import Path
import runpy
import sys

import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
args = sys.argv[sys.argv.index("--") + 1:]
command = args[0]
name = args[args.index("--bone") + 1]
sys.argv = ["preview_viewer.py", "--", command]
namespace = runpy.run_path(str(root / "preview_viewer.py"))
viewer = namespace["refresh"].__globals__
viewer["signal_viewer"] = lambda *_a, **_k: None
viewer["refresh"]()
state = viewer["state"]
arm = state["arm"]
assert arm and name in arm.pose.bones
scene = bpy.context.scene
before = {bone.name: bone.matrix_basis.copy() for bone in arm.pose.bones}


def selected(obj):
    assert bpy.context.mode == "OBJECT", ("mode", bpy.context.mode)
    assert bpy.context.view_layer.objects.active == obj, ("active", bpy.context.object, obj)
    assert obj.select_get() and not obj.hide_get() and not obj.hide_viewport
    assert [o for o in bpy.context.selected_objects] == [obj]


def pose_select():
    assert bpy.ops.passenger.select_auxiliary_bone() == {"FINISHED"}
    assert bpy.context.mode == "POSE" and bpy.context.object == arm


pose_select()
scene.passenger_edit_target = "PERSON"
selected(state["placement_root"])
pose_select()
scene.passenger_edit_target = "ARMS"
selected(state["controls"][(state["active_sides"][0], "hand")])
assert all(before[n] == arm.pose.bones[n].matrix_basis for n in before)

pose_select()
arm.data.bones.active = arm.data.bones[name]
for bone in arm.data.bones:
    bone.select = bone.name == name
assert bpy.ops.passenger.register_auxiliary() == {"FINISHED"}
scene.passenger_gizmo_mode = "MOVE"
arm.pose.bones[name].location.z += .004
bpy.context.view_layer.update()
viewer["solve_controls"]()
values = copy.deepcopy(state["aux"])
payload = copy.deepcopy(viewer["result_payload"]())
payload.pop("revision", None)
matrices = {bone.name: bone.matrix_basis.copy() for bone in arm.pose.bones}
root_matrix = state["placement_root"].matrix_world.copy()
switches = 0
for _cycle in range(10):
    for target in ("PERSON", "ARMS", "AUX"):
        pose_select()
        expected = (state["placement_root"] if target == "PERSON" else
                    arm if target == "AUX" else
                    state["controls"][(state["active_sides"][0], "hand")])
        expected.hide_select = True
        expected.hide_viewport = True
        assert bpy.ops.passenger.select_edit_target(target=target) == {"FINISHED"}
        if target == "AUX":
            assert bpy.context.mode == "POSE" and bpy.context.object == arm
        else:
            selected(expected)
        # Clicking the already selected target also restores the selection.
        pose_select()
        assert bpy.ops.passenger.select_edit_target(target=target) == {"FINISHED"}
        if target == "AUX":
            assert bpy.context.mode == "POSE" and bpy.context.object == arm
        else:
            selected(expected)
        assert state["aux"] == values
        changed_payload = viewer["result_payload"]()
        changed_payload.pop("revision", None)
        assert changed_payload == payload, (target, {key: (payload[key], value) for key, value in changed_payload.items() if payload[key] != value})
        assert state["placement_root"].matrix_world == root_matrix
        assert all(matrices[n] == arm.pose.bones[n].matrix_basis for n in matrices)
        switches += 2

pose_select()
scene.passenger_show_elbows = True
selected(state["controls"][(state["active_sides"][0], "elbow")])
scene.passenger_show_elbows = False
pose_select()
scene.passenger_show_fingers = True
selected(next(o for key, o in state["finger_controls"].items()
              if key[:2] == (scene.passenger_finger_side, scene.passenger_finger_name)))
scene.passenger_show_fingers = False
result = {"passed": True, "target_switches": switches, "pose_to_object": True,
          "repeat_same_target": True, "hidden_handles": True,
          "aux_values_preserved": True, "pose_delta": 0, "elbow_and_finger_selection": True}
out = root / "work/edit_target_test"
out.mkdir(exist_ok=True)
(out / "result.json").write_text(json.dumps(result), encoding="utf-8")
print("EDIT_TARGETS_PASS " + json.dumps(result), flush=True)
