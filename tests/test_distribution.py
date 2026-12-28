from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from passenger import external, game_data, paths, state, toolchain


class Response(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


class DistributionTests(unittest.TestCase):
    def test_preview_review_and_next_action_share_display_apply_confirm_stages(self):
        import copy
        import tkinter as tk
        from unittest.mock import Mock
        import app as gui
        from passenger.catalog import Vehicle

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            window = tk.Tk()
            window.withdraw()
            try:
                with patch.object(gui, "APP_DIR", Path(tmp)), \
                     patch.object(gui, "load_last_project", return_value=None), \
                     patch.object(gui, "load_model_presets", return_value=({}, "")), \
                     patch.object(gui, "discover_steam_games", return_value={}):
                    application = gui.App(window, auto_scan=False)
                right = Vehicle("right", "ETS2", "test.truck", "base", "Test", False,
                                "/vehicle/test.pmd", "default", "default", "", "default", "default", [], [], "")
                left = copy.deepcopy(right)
                left.key, left.rhd = "left", True
                application.records = {right.key: right, left.key: left}
                application.model_report = {}
                application.model_issues = lambda: []
                application.environment_issues = lambda **_kwargs: []
                model = Path(tmp) / "sample.pmx"
                model.write_bytes(b"test fixture")
                application.model.set(str(model))
                application.project["selected_vehicles"] = [{"game": right.game, "truck": right.truck}]
                application.project["selected"] = [right.key, left.key]
                application.select_vehicle_side(right.game, right.truck, "right")
                application.gather()
                application.viewer = Mock()
                application.viewer.poll.return_value = None
                application.open_preview = Mock()
                callbacks = []
                application.start = lambda _label, _run, done: callbacks.append(done)
                serial = 0

                def show(record, confirm=False):
                    nonlocal serial
                    side = "left" if record.rhd else "right"
                    application.select_vehicle_side(record.game, record.truck, side)
                    serial += 1
                    image = tk.PhotoImage(width=6, height=6)
                    image.put("blue" if side == "left" else "red", to=(0, 0, 6, 6))
                    path = Path(tmp) / f"{side}-{serial}.png"
                    image.write(str(path), format="png")
                    blend = path.with_suffix(".blend")
                    blend.write_bytes(b"fixture")
                    application.preview(confirm=confirm)
                    callbacks.pop()({"image": str(path), "blend": str(blend)})
                    preview = application.previews[record.key]
                    state.atomic_json(application.preview_ack, {"preview_id": preview["preview_id"], "blend": str(blend)})
                    state.atomic_json(application.preview_dirty, {"preview_id": preview["preview_id"], "dirty": False})
                    application.read_preview_ack()
                    application.read_viewer_status()
                    return preview

                def reflect(record):
                    preview = application.previews[record.key]
                    application.run_next_action()
                    command = json.loads(application.preview_command.read_text(encoding="utf-8"))
                    self.assertEqual(command["action"], "apply")
                    self.assertEqual(command["preview_id"], preview["preview_id"])
                    self.assertEqual(len(callbacks), 0, "Apply must not reopen or regenerate the draft")
                    self.assertEqual(str(application.next_button.cget("state")), "disabled")
                    with patch.object(gui.messagebox, "showwarning") as warning:
                        self.assertFalse(application.save_project())
                        warning.assert_called_once()
                    state.atomic_json(application.preview_ack, {"preview_id": preview["preview_id"],
                        "blend": preview["blend"], "apply_request_id": command["request_id"], "apply_error": ""})
                    application.read_preview_ack()
                    self.assertIsNone(application.pending_apply_request)
                    state.atomic_json(application.preview_dirty, {"preview_id": preview["preview_id"], "dirty": False})
                    application.read_viewer_status()
                    application.apply_arm_result({"preview_id": preview["preview_id"],
                        "review_signature": preview["signature"], "vehicle_key": record.key, "model": str(model),
                        "arm_control": application.project["arm_control"], "bone_adjustments": [],
                        "bone_adjustment_mode": application.project["bone_adjustment_mode"]})
                    application.pending_arm_refresh = False
                    show(record, confirm=True)

                def assert_stage(side, expected):
                    records = application.selected_side_records()[side]
                    self.assertEqual(application.side_review_stage(side, records), expected)
                    text = application.side_review_label(expected)
                    variable = application.left_review_text if side == "left" else application.right_review_text
                    self.assertIn(text, variable.get())
                    column = 3 if side == "left" else 2
                    self.assertEqual(application.vehicle_review_tree.item("ETS2|test.truck", "values")[column], text)

                assert_stage("right", "pending")
                show(right)
                assert_stage("right", "waiting")
                self.assertFalse(application.side_is_confirmed("right"))
                self.assertTrue(application.preview_labels["right"].cget("image"))
                self.assertEqual(application.next_button.cget("text"), "test.truck / 右助手席の確認結果を反映")
                state.atomic_json(application.preview_dirty, {"preview_id": application.active_preview_id, "dirty": True})
                application.read_viewer_status()
                assert_stage("right", "edited")
                self.assertFalse(application.preview_labels["right"].cget("image"))
                # Switching a tab must not discard or misroute the active Blender edit.
                application.select_vehicle_side(left.game, left.truck, "left")
                self.assertEqual(application.next_button.cget("text"), "test.truck / 右助手席の確認結果を反映")
                reflect(right)
                assert_stage("right", "confirmed")
                assert_stage("left", "pending")
                self.assertEqual(application.current, right.key)
                self.assertEqual(application.vehicle_title.get(), "ETS2 / test.truck / 右助手席")
                self.assertEqual(application.next_button.cget("text"), "test.truck / 左助手席をBlenderで表示")
                show(left)
                assert_stage("left", "waiting")
                self.assertTrue(application.preview_labels["left"].cget("image"))
                self.assertEqual(application.next_button.cget("text"), "test.truck / 左助手席の確認結果を反映")
                # An unsupported edit reports failure, keeps the edit and allows retry.
                application.run_next_action()
                state.atomic_json(application.preview_dirty, {"preview_id": application.active_preview_id, "dirty": True})
                state.atomic_json(application.preview_ack, {"preview_id": application.active_preview_id,
                    "blend": application.previews[left.key]["blend"],
                    "apply_request_id": application.pending_apply_request["request_id"], "apply_error": "Scale is unsupported"})
                application.read_preview_ack()
                application.read_viewer_status()
                assert_stage("left", "edited")
                self.assertEqual(str(application.next_button.cget("state")), "normal")
                self.assertFalse(application.side_is_confirmed("left"))
                reflect(left)
                assert_stage("left", "confirmed")
                assert_stage("right", "confirmed")
                self.assertEqual(application.next_button.cget("text"), "MODを出力")
                state.atomic_json(application.preview_dirty, {"preview_id": application.active_preview_id, "dirty": True})
                application.read_viewer_status()
                assert_stage("left", "edited")
                self.assertFalse(application.side_is_confirmed("left"))
                self.assertIn("左助手席の確認結果を反映", application.next_button.cget("text"))
                application.viewer.poll.return_value = 0
                application.read_viewer_status()
                assert_stage("left", "pending")
                self.assertIn("左助手席をBlenderで表示", application.next_button.cget("text"))
                state.atomic_json(application.preview_dirty, {"preview_id": application.active_preview_id, "dirty": False})
                application.read_viewer_status()
                application.load_adjustments([{"bone": "skirt", "x": 2, "y": 0, "z": 0}])
                application.gather()
                application.invalidate(False)
                assert_stage("left", "stale")
                assert_stage("right", "stale")
                self.assertFalse(application.preview_labels["left"].cget("image"))
                self.assertFalse(application.preview_labels["right"].cget("image"))
                self.assertIn("右助手席をBlenderで表示", application.next_button.cget("text"))
                application.pose["back"].set("7.0")
                self.assertEqual(application.project["pose"]["back"], 7.0)
                assert_stage("left", "stale")
                assert_stage("right", "stale")
            finally:
                window.destroy()

    def test_review_workflow_advances_right_left_output_despite_blender_roundoff(self):
        import copy
        import tkinter as tk
        from unittest.mock import Mock
        import app as gui
        from passenger.catalog import Vehicle

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            window = tk.Tk()
            window.withdraw()
            try:
                with patch.object(gui, "APP_DIR", Path(tmp)), \
                     patch.object(gui, "load_last_project", return_value=None), \
                     patch.object(gui, "load_model_presets", return_value=({}, "")), \
                     patch.object(gui, "discover_steam_games", return_value={}):
                    application = gui.App(window, auto_scan=False)
                right = Vehicle("right", "ETS2", "test.truck", "base", "Test", False,
                                "/vehicle/test.pmd", "default", "default", "", "default", "default", [], [], "")
                left = copy.deepcopy(right)
                left.key, left.rhd = "left", True
                application.records = {right.key: right, left.key: left}
                application.model_report = {}
                application.model_issues = lambda: []
                application.environment_issues = lambda **_kwargs: []
                model = Path(tmp) / "sample.pmx"
                model.write_bytes(b"test fixture")
                application.model.set(str(model))
                application.project["selected_vehicles"] = [{"game": right.game, "truck": right.truck}]
                application.project["selected"] = [right.key, left.key]
                saved = [{"bone": "skirt", "x": 12.0, "y": 7.0, "z": -4.0,
                          "translation": {"x": 0.01, "y": 0.0, "z": 0.0}}]
                application.project["bone_adjustment_mode"] = "pose_channel_delta"
                application.load_adjustments(saved)
                application.select_vehicle_side(right.game, right.truck, "right")
                application.gather()
                callbacks = []
                application.start = lambda _label, _run, done: callbacks.append(done)
                application.open_preview = Mock()
                image = Mock()
                image.subsample.return_value = ""

                def confirm(record, jitter):
                    signature = state.review_signature(application.project, record)
                    preview_id = "visible-" + record.key
                    application.active_preview_id = preview_id
                    application.previews[record.key] = {"preview_id": preview_id, "signature": signature}
                    incoming = copy.deepcopy(saved)
                    incoming[0]["x"] += jitter
                    application.apply_arm_result({"preview_id": preview_id, "review_signature": signature,
                        "vehicle_key": record.key, "model": str(model),
                        "arm_control": application.project["arm_control"],
                        "bone_adjustments": incoming, "bone_adjustment_mode": "pose_channel_delta"})
                    application.pending_arm_refresh = False
                    with patch.object(gui.tk, "PhotoImage", return_value=image):
                        application.preview(confirm=True)
                        callbacks.pop()({"image": "preview.png", "blend": "editable.blend"})

                confirm(right, 0.000041)
                right_signature = state.placement(application.project, right)["review_signature"]
                self.assertTrue(application.side_is_confirmed("right"))
                self.assertEqual(application.current, right.key)
                self.assertEqual(application.next_button.cget("text"), "test.truck / 左助手席をBlenderで表示")
                action = Mock()
                application.preview_vehicle_side = action
                application.run_next_action()
                action.assert_called_once_with(right.game, right.truck, "left")
                confirm(left, -0.000041)
                self.assertTrue(application.side_is_confirmed("right"))
                self.assertTrue(application.side_is_confirmed("left"))
                self.assertEqual(state.placement(application.project, right)["review_signature"], right_signature)
                self.assertEqual(application.project["bone_adjustments"], saved)
                self.assertEqual(application.next_button.cget("text"), "MODを出力")

                # An actual shared edit must still require both sides again.
                edited = copy.deepcopy(saved)
                edited[0]["x"] += 1.0
                application.load_adjustments(edited)
                application.gather()
                application.invalidate(False)
                self.assertFalse(application.side_is_confirmed("right"))
                self.assertFalse(application.side_is_confirmed("left"))
                self.assertEqual(application.next_button.cget("text"), "test.truck / 右助手席をBlenderで表示")
            finally:
                window.destroy()

    def test_blender_adjustments_survive_without_numeric_fields(self):
        import tkinter as tk
        import app as gui

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            window = tk.Tk()
            window.withdraw()
            try:
                with patch.object(gui, "APP_DIR", Path(tmp)), \
                     patch.object(gui, "load_last_project", return_value=None), \
                     patch.object(gui, "load_model_presets", return_value=({}, "")), \
                     patch.object(gui, "discover_steam_games", return_value={}):
                    application = gui.App(window, auto_scan=False)
                application.detail_window.deiconify()
                application.tabs.select(application.detail_tabs["髪・しっぽ・耳・服"])
                saved = [{"bone": "hair.L", "x": 12.5, "y": -25.0, "z": 8.0,
                          "translation": {"x": 0.01, "y": -0.02, "z": 0.03}}]
                application.project["bone_adjustments"] = saved
                application.apply_project()
                window.update()
                application.gather()
                self.assertEqual(application.project["bone_adjustments"], saved)
                # The Blender result handler reloads these rows before gathering.
                edited = [{"bone": "hair.L", "x": -42.5, "y": 17.25, "z": 3.0,
                           "translation": {"x": -0.03, "y": 0.005, "z": 0.02}}]
                application.load_adjustments(edited)
                application.bone_names = ["hair.L", "hair.R"]
                application.duplicate_adjustment_pair()
                application.add_adjustment({"bone": "tail"})
                application.gather()
                expected = [edited[0], {**edited[0], "bone": "hair.R"},
                            {"bone": "tail", "x": 0.0, "y": 0.0, "z": 0.0}]
                self.assertEqual(application.project["bone_adjustments"], expected)
                target = Path(tmp) / "saved.json"
                state.atomic_json(target, application.project)
                application.project = state.load_project(target)
                application.apply_project()
                application.gather()
                self.assertEqual(application.project["bone_adjustments"], expected)
                # Numeric controls are absent; the bone choice and Delete remain.
                for row in application.adjustment_rows:
                    self.assertFalse(any(isinstance(w, gui.ttk.Spinbox)
                                         for w in row["frame"].winfo_children()))
                    self.assertTrue(any(isinstance(w, gui.ttk.Combobox)
                                        for w in row["frame"].winfo_children()))
                application.remove_adjustment(application.adjustment_rows[1])
                application.gather()
                self.assertEqual(application.project["bone_adjustments"], [expected[0], expected[2]])
            finally:
                own = set(application.root_timers.pending.values()) | set(application.adjustment_timers.pending.values())
                window.destroy()
                self.assertFalse(own & set(window.tk.call("after", "info")))

    def test_detail_scroll_stays_bounded_and_does_not_change_bone_choices(self):
        import tkinter as tk
        import app as gui

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            window = tk.Tk()
            window.withdraw()
            try:
                with patch.object(gui, "APP_DIR", Path(tmp)), \
                     patch.object(gui, "load_last_project", return_value=None), \
                     patch.object(gui, "load_model_presets", return_value=({}, "")), \
                     patch.object(gui, "discover_steam_games", return_value={}):
                    application = gui.App(window, auto_scan=False)
                application.detail_window.deiconify()
                application.tabs.select(application.detail_tabs["髪・しっぽ・耳・服"])
                window.update()
                canvas = application.adjustment_canvas
                body = application.adjustment_form.master
                pointer = (canvas.winfo_rootx() + 20, canvas.winfo_rooty() + 20)
                with patch.object(canvas, "winfo_pointerxy", return_value=pointer):
                    for delta in (120, -120, 120, 120, -120):
                        canvas.event_generate("<MouseWheel>", delta=delta)
                        window.update()
                        self.assertLessEqual(abs(body.winfo_rooty() - canvas.winfo_rooty()), 1)
                for _ in range(35):
                    application.add_adjustment()
                window.update()
                box = next(w for w in application.adjustment_rows[0]["frame"].winfo_children()
                           if isinstance(w, gui.ttk.Combobox))
                box.configure(values=("first", "second"))
                box.set("first")
                with patch.object(canvas, "winfo_pointerxy", return_value=pointer):
                    box.event_generate("<MouseWheel>", delta=-120)
                    window.update()
                self.assertEqual(box.get(), "first")
                self.assertGreater(canvas.canvasy(0), 0)
                canvas.yview_moveto(1)
                window.update()
                self.assertLessEqual(canvas.canvasy(canvas.winfo_height()), body.winfo_height() + 1)
                application.clear_adjustments()
                window.update()
                self.assertLessEqual(abs(body.winfo_rooty() - canvas.winfo_rooty()), 1,
                                     (body.winfo_reqheight(), body.winfo_height(),
                                      application.adjustment_form.winfo_reqheight(),
                                      application.adjustment_form.winfo_height(),
                                      canvas.cget("scrollregion"), canvas.yview()))
                for _ in range(35):
                    application.add_hidden_bone()
                window.update()
                canvas.yview_moveto(1)
                application.clear_hidden_bones()
                window.update()
                self.assertLessEqual(abs(body.winfo_rooty() - canvas.winfo_rooty()), 1)
                row = application.add_adjustment()
                application.remove_adjustment(row)
                hidden_row = application.add_hidden_bone()
                application.remove_hidden_bone(hidden_row)
                window.update()
                self.assertLessEqual(abs(body.winfo_rooty() - canvas.winfo_rooty()), 1)
                application.detail_window.geometry("900x220")
                window.update()
                canvas.yview_moveto(1)
                application.detail_window.geometry("900x900")
                window.update()
                self.assertLessEqual(abs(body.winfo_rooty() - canvas.winfo_rooty()), 1)
                application.tabs.select(application.detail_tabs["骨の対応"])
                window.update()
                outside_box = next(iter(application.bone_boxes.values()))
                outside_box.configure(values=("first", "second"))
                outside_box.set("first")
                outside_box.event_generate("<MouseWheel>", delta=-120)
                window.update()
                self.assertEqual(outside_box.get(), "second")
            finally:
                own = set(application.root_timers.pending.values()) | set(application.adjustment_timers.pending.values())
                window.destroy()
                self.assertFalse(own & set(window.tk.call("after", "info")))

    def test_startup_inspection_preserves_saved_manual_bones_and_review(self):
        import tkinter as tk
        import app as gui
        from passenger.catalog import Vehicle

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            window = tk.Tk()
            window.withdraw()
            try:
                with patch.object(gui, "APP_DIR", Path(tmp)), \
                     patch.object(gui, "load_last_project", return_value=None), \
                     patch.object(gui, "load_model_presets", return_value=({}, "")), \
                     patch.object(gui, "discover_steam_games", return_value={}):
                    application = gui.App(window, auto_scan=False)
                record = Vehicle("saved", "ATS", "test.truck", "test.interior", "Test", False,
                                 "/vehicle/test.pmd", "default", "default", "", "default", "default", [], [], "")
                application.records = {record.key: record}
                model = Path(tmp) / "sample.pmx"
                model.write_bytes(b"model")
                application.project["model"] = str(model)
                application.project["selected_vehicles"] = [{"game":"ATS", "truck":"test.truck"}]
                application.project["bone_map"] = {key: "manual" for key in state.BONES}
                config = state.placement(application.project, record)
                config["confirmed"] = True
                config["review_signature"] = state.review_signature(application.project, record)
                application.apply_project()
                result = {"bones": ["manual", "guessed"], "mapping": {key:"guessed" for key in state.BONES},
                          "height_m":1.7, "missing_bones":[], "missing_images":[]}
                with patch.object(application, "start", side_effect=lambda _n, _run, done: done(result)):
                    application.inspect()
                self.assertTrue(application.side_is_confirmed("right"))
                self.assertTrue(all(value == "manual" for value in application.project["bone_map"].values()))
                result["bones"] = ["guessed"]
                with patch.object(application, "start", side_effect=lambda _n, _run, done: done(result)):
                    application.inspect()
                self.assertFalse(application.side_is_confirmed("right"))
            finally:
                window.destroy()

    def test_first_vehicle_selection_maps_a_preview_page_after_both_tabs_disabled(self):
        import tkinter as tk
        import app as gui
        from passenger.catalog import Vehicle

        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            window = tk.Tk()
            window.withdraw()
            try:
                with patch.object(gui, "APP_DIR", Path(tmp)), \
                     patch.object(gui, "load_last_project", return_value=None), \
                     patch.object(gui, "load_model_presets", return_value=({}, "")), \
                     patch.object(gui, "discover_steam_games", return_value={}):
                    application = gui.App(window, auto_scan=False)
                self.assertFalse(application.side_tabs.select())
                record = Vehicle("test", "ETS2", "test.truck", "test.interior", "Test", False,
                                 "/vehicle/test.pmd", "default", "default", "", "default", "default", [], [], "")
                application.records = {record.key: record}
                application.project["selected_vehicles"] = [{"game":"ETS2", "truck":"test.truck"}]
                application.game_filter.set("ETS2")
                application.vehicle_value.set("test.truck")
                application.update_workflow()
                self.assertEqual(application.side_tabs.select(), str(application.side_tab_frames["right"]))
                record.rhd = True
                application.update_workflow()
                self.assertEqual(application.side_tabs.select(), str(application.side_tab_frames["left"]))
            finally:
                window.destroy()

    def test_frozen_write_root_is_exe_parent_and_not_meipass(self):
        with patch.object(paths.sys, "frozen", True, create=True), \
             patch.object(paths.sys, "executable", str(Path.cwd() / "日本語 配布/PassengerModBuilder.exe")), \
             patch.object(paths.sys, "_MEIPASS", str(Path.cwd() / "other/_internal"), create=True):
            self.assertEqual(paths.application_root(), Path.cwd() / "日本語 配布")

    def test_download_corruption_and_disconnect_leave_no_ready_or_partial_file(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            tool = {"id": "test", "filename": "x.zip", "url": "https://example.com/x",
                    "sha256": hashlib.sha256(b"correct").hexdigest()}
            with self.assertRaises(ValueError):
                toolchain.verified_download(tool, tmp, opener=lambda *a, **k: Response(b"wrong"))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            def disconnected(*args, **kwargs):
                raise OSError("disconnected")
            with self.assertRaises(OSError):
                toolchain.verified_download(tool, tmp, opener=disconnected)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            result = toolchain.verified_download(tool, tmp, opener=lambda *a, **k: Response(b"correct"))
            self.assertEqual(result.read_bytes(), b"correct")

    def test_cancel_during_download_can_be_retried(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            data = b"x" * (1024 * 1024 + 1)
            tool = {"id": "test", "filename": "x.zip", "url": "https://example.com/x",
                    "sha256": hashlib.sha256(data).hexdigest()}
            counter = [0]
            def check():
                counter[0] += 1
                return counter[0] > 2
            with self.assertRaises(InterruptedError):
                toolchain.verified_download(tool, tmp, check=check, opener=lambda *a, **k: Response(data))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            result = toolchain.verified_download(tool, tmp, opener=lambda *a, **k: Response(data))
            self.assertEqual(result.stat().st_size, len(data))

    def test_safe_zip_rejects_escape_and_missing_install_never_replaces_good_tool(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            root = Path(tmp)
            archive = root / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zip_:
                zip_.writestr("../escape.txt", b"bad")
            with self.assertRaises(ValueError):
                toolchain.extract_checked(archive, root / "extract")
            target = root / "runtime/tool"
            target.mkdir(parents=True)
            (target / "bin.exe").write_bytes(b"previous")
            tool = {"id": "fixture", "version": "1", "filename": "bad.zip", "target": "tool",
                    "archive_root": "", "required": ["bin.exe"], "sha256": toolchain.digest(archive)}
            with patch.object(toolchain, "verified_download", return_value=archive):
                with self.assertRaises(ValueError):
                    toolchain.install_tool(tool, root=root)
            self.assertEqual((target / "bin.exe").read_bytes(), b"previous")
            self.assertFalse((root / "runtime/fixture.installed.json").exists())
            self.assertEqual(list((root / "work").glob("install_*")), [])

    def test_game_update_replaces_current_only_and_failed_rebuild_preserves_previous(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            root = Path(tmp)
            game = root / "external game"
            game.mkdir()
            for name in ("base.scs", "def.scs", "dlc_example.scs"):
                (game / name).write_bytes(b"game")
            binary = root / "converter.exe"
            binary.write_bytes(b"fixture")
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                export = Path(args[args.index("-e") + 1])
                output = export / "def/vehicle/truck/test/interior/standard.sii"
                output.parent.mkdir(parents=True)
                output.write_text("fixture", encoding="utf-8")
            runner = SimpleNamespace(log=lambda _: None, run=run, check_cancel=lambda: None, folder=root)
            current = game_data.prepare_game("ETS2", game, binary, runner, root)
            fingerprint = (current / "cache.json").read_bytes()
            game_data.prepare_game("ETS2", game, binary, runner, root)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][-2:], ["--extract-directory", "/def"])
            (game / "def.scs").write_bytes(b"updated game")
            runner.run = lambda *a, **k: (_ for _ in ()).throw(InterruptedError("cancel"))
            with self.assertRaises(InterruptedError):
                game_data.prepare_game("ETS2", game, binary, runner, root)
            self.assertEqual((current / "cache.json").read_bytes(), fingerprint)
            runner.run = run
            game_data.prepare_game("ETS2", game, binary, runner, root)
            self.assertNotEqual((current / "cache.json").read_bytes(), fingerprint)
            self.assertEqual([p.name for p in current.parent.iterdir()], ["current"])
            self.assertEqual((game / "base.scs").read_bytes(), b"game")

    def test_full_disk_and_read_only_never_fall_back_outside(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            with patch.object(paths.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(OSError, "空き容量"):
                    paths.check_location(tmp, minimum_free=1)
            with patch.object(paths.tempfile, "TemporaryFile", side_effect=PermissionError()):
                with self.assertRaisesRegex(OSError, "書き込めません"):
                    paths.check_location(tmp)
            with self.assertRaises(ValueError):
                paths.owned_path(Path(tmp).parent, root=tmp)

    def test_moving_install_keeps_external_model_game_and_relocates_owned_settings(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as tmp:
            root = Path(tmp)
            old = root / "old"
            new = root / "new"
            new.mkdir()
            settings = new / "settings.json"
            settings.write_text(json.dumps({"install_root": str(old), "blender": str(old / "runtime/blender.exe"),
                                            "output": str(old / "outputs"), "ets2_game": str(root / "game"),
                                            "custom_unknown": 17}), encoding="utf-8")
            with patch.object(state, "APP_DIR", new):
                restored, _ = state.load_settings(settings)
                state.save_settings(restored, settings)
            self.assertEqual(restored["blender"], str(new / "runtime/blender.exe"))
            self.assertEqual(restored["ets2_game"], str(root / "game"))
            self.assertEqual(restored["custom_unknown"], 17)
            self.assertEqual(json.loads(settings.read_text())["install_root"], str(new))

    def test_external_path_removes_bundle_dll_and_python_paths_only(self):
        bundle = str(Path.cwd() / "_internal")
        outside = str(Path.cwd() / "runtime")
        with patch.object(external.sys, "_MEIPASS", bundle, create=True):
            env = external.clean_environment({"PATH": bundle + external.os.pathsep + outside,
                                              "PYTHONHOME": bundle, "PYTHONPATH": bundle})
        self.assertEqual(env["PATH"], outside)
        self.assertNotIn("PYTHONHOME", env)
        self.assertNotIn("PYTHONPATH", env)


if __name__ == "__main__":
    unittest.main()
