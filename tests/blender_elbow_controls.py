"""Run with Blender --background --python this_file -- preview_command.json.

The real preview is read without saving it. Viewer IPC is disabled so the test
cannot acknowledge or overwrite edits in the running application.
"""
import copy
import json
from pathlib import Path
import runpy

import bpy
from mathutils import Vector

namespace = runpy.run_path(str(Path(__file__).resolve().parents[1] / "preview_viewer.py"))
viewer = namespace["refresh"].__globals__
viewer["signal_viewer"] = lambda *_args, **_kwargs: None
viewer["refresh"]()
state = viewer["state"]
assert state["arm"] and state["active_sides"], state["message"]
scene = bpy.context.scene
arm = state["arm"]
baseline = {bone.name: bone.matrix.copy() for bone in arm.pose.bones}
views = [area.spaces.active for screen in bpy.data.screens for area in screen.areas
         if area.type == "VIEW_3D"]
assert views

for _cycle in range(20):
    scene.passenger_show_elbows = False
    assert all(obj.hide_get() and obj.hide_viewport
               for (_side, role), obj in state["controls"].items() if role == "elbow")
    active = bpy.context.view_layer.objects.active
    assert active is None or active.get("passenger_arm_role") != "elbow"
    for space in views:
        space.overlay.show_overlays = False
        space.overlay.show_extras = False
        space.show_object_viewport_empty = False
    scene.passenger_gizmo_mode = "ROTATE"
    scene.passenger_show_elbows = True
    bpy.context.view_layer.update()
    active = bpy.context.view_layer.objects.active
    assert active.get("passenger_arm_role") == "elbow"
    assert scene.passenger_edit_target == "ARMS" and scene.passenger_gizmo_mode == "MOVE"
    assert all(obj.visible_get() and obj.show_name
               for (_side, role), obj in state["controls"].items() if role == "elbow")
    assert all(space.overlay.show_overlays and space.overlay.show_extras
               and space.show_object_viewport_empty and space.show_gizmo_object_translate
               for space in views)
    for side in state["active_sides"]:
        assert bpy.ops.passenger.select_elbow(side=side) == {"FINISHED"}
        assert bpy.context.view_layer.objects.active == state["controls"][(side, "elbow")]

pose_delta = max(abs(bone.matrix[row][col] - baseline[bone.name][row][col])
                 for bone in arm.pose.bones for row in range(4) for col in range(4))
assert pose_delta < 1e-6, ("visibility changed the pose", pose_delta)
side = state["active_sides"][0]
scene.passenger_arm_linked = False
elbow = state["controls"][(side, "elbow")]
before = elbow.location.copy()
hand = state["controls"][(side, "hand")].location.copy()
elbow.location += Vector((0.0, 0.03, 0.0))
bpy.context.view_layer.update()
viewer["solve_controls"]()
payload = viewer["result_payload"]()
assert payload["arm_control"]["elbows"][side]["auto"] is False
assert (elbow.location - before).length > 1e-5
assert (state["controls"][(side, "hand")].location - hand).length < 1e-5
print("ELBOW_CONTROLS_PASS " + json.dumps({
    "cycles": 20, "sides": state["active_sides"], "visibility_pose_delta": pose_delta,
    "elbow_movement_m": (elbow.location - before).length,
    "hand_drift_m": (state["controls"][(side, "hand")].location - hand).length,
    "manual_elbow_saved": True,
}))

assert state["active_sides"] == ["left", "right"], "Linked regression needs both arms"
linked_moves = 0
maximum_hand_drift = 0.0
for source in ("left", "right"):
    other = "right" if source == "left" else "left"
    elbow = state["controls"][(source, "elbow")]
    assert bpy.ops.passenger.select_elbow(side=source) == {"FINISHED"}
    scene.passenger_arm_linked = False
    other_values = copy.deepcopy(state["elbows"][other])
    other_position = state["controls"][(other, "elbow")].location.copy()
    elbow.location += Vector((0.01, -0.02, 0.015))
    bpy.context.view_layer.update()
    viewer["solve_controls"]()
    assert state["elbows"][other] == other_values
    assert (state["controls"][(other, "elbow")].location - other_position).length < 1e-5

    scene.passenger_arm_linked = True
    for delta in (Vector((0.015, 0.02, -0.01)), Vector((-0.01, -0.015, 0.02))):
        hands = {side: state["controls"][(side, "hand")].location.copy()
                 for side in state["active_sides"]}
        wrists = {side: copy.deepcopy(state["hands"][side]["rotation"])
                  for side in state["active_sides"]}
        other_position = state["controls"][(other, "elbow")].location.copy()
        elbow.location += delta
        bpy.context.view_layer.update()
        viewer["solve_controls"]()
        assert state["elbows"][source] == state["elbows"][other]
        assert state["elbows"][source] is not state["elbows"][other]
        assert state["elbows"][other]["auto"] is False
        assert (state["controls"][(other, "elbow")].location - other_position).length > 1e-5
        for side in state["active_sides"]:
            drift = (state["controls"][(side, "hand")].location - hands[side]).length
            maximum_hand_drift = max(maximum_hand_drift, drift)
            assert drift < 1e-5, ("elbow edit moved the hand", side, drift)
            assert state["hands"][side]["rotation"] == wrists[side]
        linked_moves += 1

payload = json.loads(json.dumps(viewer["result_payload"]()))
saved = payload["arm_control"]["elbows"]
assert saved["left"] == saved["right"] and saved["left"]["auto"] is False
positions = {side: state["controls"][(side, "elbow")].location.copy()
             for side in state["active_sides"]}
state["elbows"] = saved
viewer["solve_controls"](force=True)
roundtrip_drift = max((state["controls"][(side, "elbow")].location - positions[side]).length
                     for side in state["active_sides"])
assert roundtrip_drift < 1e-5

active_sides = state["active_sides"]
state["active_sides"] = ["left"]
other_values = copy.deepcopy(state["elbows"]["right"])
state["controls"][("left", "elbow")].location += Vector((0.0, 0.015, 0.0))
bpy.context.view_layer.update()
viewer["solve_controls"]()
assert state["elbows"]["right"] == other_values
state["active_sides"] = active_sides
print("LINKED_ELBOWS_PASS " + json.dumps({
    "linked_moves": linked_moves, "both_directions": True, "unlinked_independent": True,
    "hand_drift_m": maximum_hand_drift, "json_roundtrip_drift_m": roundtrip_drift,
    "missing_side_safe": True,
}))
