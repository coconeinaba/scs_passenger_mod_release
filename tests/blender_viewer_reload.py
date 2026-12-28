"""Exercise the foreground viewer's real timer and file-load context.

Run Blender --python this_file -- source_preview_command.json.
Source blend and application IPC are read-only; all test outputs stay in work.
After PASS/FAIL the timers stop; close only this owned test process. This test
does not exercise shutdown from inside a timer callback.
"""
import copy
import json
from pathlib import Path
import runpy
import sys
import time
import traceback

import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
source = Path(sys.argv[sys.argv.index("--") + 1])
viewer_path = Path(sys.argv[sys.argv.index("--viewer") + 1]) if "--viewer" in sys.argv else root / "preview_viewer.py"
folder = root / "work/viewer_reload_test"
folder.mkdir(exist_ok=True)
command = folder / "command.json"
request = json.loads(source.read_text(encoding="utf-8"))
command.write_text(json.dumps(request), encoding="utf-8")
sys.argv = ["preview_viewer.py", "--", str(command)]
namespace = runpy.run_path(str(viewer_path))
viewer = namespace["refresh"].__globals__
signals = []
viewer["signal_viewer"] = lambda name, data: signals.append((name, data))
started = time.monotonic()
cycle = 0
expected = None
loads = []
setup_attempts = 0
original_setup = viewer["setup_controls"]


@bpy.app.handlers.persistent
def loaded(_unused):
    loads.append(bpy.data.filepath)


def setup_with_retry():
    global setup_attempts
    setup_attempts += 1
    if setup_attempts == 1:
        raise RuntimeError("Test: UI context temporarily unavailable")
    return original_setup()


bpy.app.handlers.load_post.append(loaded)
if viewer_path == root / "preview_viewer.py":
    viewer["setup_controls"] = setup_with_retry


def check():
    global cycle, expected
    try:
        if time.monotonic() - started > 90:
            raise AssertionError("viewer initialization timed out")
        state = viewer["state"]
        if state["mtime"] != command.stat().st_mtime_ns or state["setting"]:
            return 0.15
        assert signals and signals[-1][0] == "dirty_path", state["message"]
        arm = state["arm"]
        assert arm and arm.name in bpy.data.objects, state["message"]
        assert state["aux"], "Use a preview containing a registered garment bone"
        window = bpy.context.window_manager.windows[0]
        area = next(a for a in window.screen.areas if a.type == "VIEW_3D")
        region = next(r for r in area.regions if r.type == "WINDOW")
        with bpy.context.temp_override(window=window, area=area, region=region):
            before = {b.name: b.matrix_basis.copy() for b in arm.pose.bones}
            assert bpy.ops.passenger.select_auxiliary_bone() == {"FINISHED"}
            assert bpy.context.object == arm and bpy.context.mode == "POSE"
            assert all(before[n] == arm.pose.bones[n].matrix_basis for n in before)
            name = next(iter(state["aux"]))
            arm.data.bones.active = arm.data.bones[name]
            for bone in arm.data.bones:
                bone.select = bone.name == name
            count = len(state["aux"])
            assert bpy.ops.passenger.register_auxiliary() == {"FINISHED"}
            assert len(state["aux"]) == count
            assert bpy.context.mode == "POSE"
            arm.pose.bones[name].location.z += .001
            bpy.context.view_layer.update()
            viewer["solve_controls"]()
            assert state["dirty"] and state["aux"][name].get("translation")
            bpy.context.scene.passenger_show_elbows = True
            assert all(not o.hide_get() for (side, role), o in state["controls"].items() if role == "elbow")
            bpy.context.scene.passenger_show_elbows = False
            state["context"]["result_path"] = str(folder / "reflected.json")
            assert bpy.ops.passenger.apply_arm_targets() == {"FINISHED"}
            payload = json.loads((folder / "reflected.json").read_text(encoding="utf-8"))
            assert any(row.get("translation") for row in payload["bone_adjustments"])
            if expected is None:
                expected = copy.deepcopy(payload["bone_adjustments"])
            assert payload["bone_adjustments"] == expected
            if cycle == 1:
                bpy.ops.ed.undo_push(message="Viewer test before undo")
                expected_pose = {b.name: b.matrix_basis.copy() for b in arm.pose.bones}
                arm.pose.bones[name].location.x += .002
                bpy.context.view_layer.update()
                viewer['solve_controls']()
                bpy.ops.ed.undo_push(message="Viewer test temporary change")
                assert bpy.ops.ed.undo() == {"FINISHED"}
                arm = viewer["current_arm"]()
                viewer['solve_controls']()
                assert state['dirty'] and all(not viewer['matrix_changed'](b.matrix_basis, expected_pose[b.name], 1e-6)
                                              for b in arm.pose.bones)
                assert arm and bpy.ops.passenger.select_auxiliary_bone() == {"FINISHED"}
                assert bpy.context.object == arm and bpy.context.mode == "POSE"
                # Undo of a dedicated handle must recover direct corrections
                # that the handle had replaced, rather than clearing them again.
                bpy.ops.ed.undo_push(message='Before dedicated handle')
                expected_pose = {b.name: b.matrix_basis.copy() for b in arm.pose.bones}
                state['controls'][('left', 'hand')].location.y += .01
                bpy.context.view_layer.update()
                viewer['solve_controls']()
                bpy.ops.ed.undo_push(message='After dedicated handle')
                assert bpy.ops.ed.undo() == {'FINISHED'}
                arm = viewer['current_arm']()
                viewer['solve_controls']()
                assert state['dirty'] and all(not viewer['matrix_changed'](b.matrix_basis, expected_pose[b.name], 1e-6)
                                              for b in arm.pose.bones)
        cycle += 1
        if cycle < 5:
            # Reload the same source: its registered values must be restored,
            # not accumulated from the preceding edited scene.
            command.write_text(json.dumps({**request, "test_cycle": cycle}), encoding="utf-8")
            return .2
        result = {"passed": True, "reload_cycles": cycle, "real_timer": True,
                  "registered_preview": True, "select_native_edit_reflect": True,
                  "undo_rebind": True, "native_and_handle_undo": True,
                  "setup_retry_without_reload": setup_attempts == 6 and len(loads) == 5}
        assert result["setup_retry_without_reload"], (setup_attempts, len(loads))
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        print("VIEWER_RELOAD_PASS " + json.dumps(result), flush=True)
        bpy.app.timers.unregister(viewer["refresh"])
        bpy.app.handlers.load_post.remove(loaded)
    except Exception:
        error = traceback.format_exc()
        (folder / "result.json").write_text(json.dumps({"passed": False, "cycle": cycle,
            "error": error, "viewer_message": viewer["state"]["message"]}), encoding="utf-8")
        print("VIEWER_RELOAD_FAIL " + error, flush=True)
        bpy.app.timers.unregister(viewer["refresh"])
        bpy.app.handlers.load_post.remove(loaded)
    return None


bpy.app.timers.register(check, first_interval=.4, persistent=True)
