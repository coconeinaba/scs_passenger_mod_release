"""Issue #23追加：Tk予約の所有権と保存確認（TkなしでもTcl/模擬で検証）。"""
from __future__ import annotations

import copy
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import app as gui
from passenger import state
from passenger.catalog import Vehicle
from passenger.ui_timers import OwnedAfter


class TclOwner(tk.Misc):
    """実Tclのafterとコマンド削除を使う所有者。Destroyイベントだけ模擬。"""
    def __init__(self, interpreter):
        self.tk = interpreter.tk
        self._tclCommands = []
        self._w = "."
        self.binding = None

    def bind(self, sequence, callback, add=None):
        assert sequence == "<Destroy>" and add == "+"
        self.binding = callback

    def destroy(self):
        if self.binding:
            self.binding(SimpleNamespace(widget=self))
        tk.Misc.destroy(self)


class TimerTests(unittest.TestCase):
    def test_real_tcl_old_destroy_leaves_after_then_fix_cancels_only_own(self):
        tcl = tk.Tcl()
        errors = []
        tcl.createcommand("bgerror", lambda text: errors.append(text))
        old = TclOwner(tcl)
        old.after_idle(lambda: None)
        old.destroy()
        tcl.eval("update")
        self.assertEqual(len(errors), 1)
        self.assertIn("invalid command name", errors[0])
        errors.clear()
        root, detail, unrelated = (TclOwner(tcl) for _ in range(3))
        root_timers, detail_timers = OwnedAfter(root), OwnedAfter(detail)
        called = []
        unrelated_id = unrelated.after_idle(lambda: called.append("unrelated"))
        root_timers.schedule("poll", lambda: called.append("poll"), 100000)
        for _ in range(10):
            detail_timers.schedule("scroll", lambda: called.append("scroll"))
        self.assertEqual(len(detail_timers.pending), 1)
        # 子ウィジェットの破棄ではroot所有予約も詳細所有予約も残る。
        root.binding(SimpleNamespace(widget=detail))
        self.assertEqual(len(root_timers.pending), 1)
        detail.destroy()
        ids = set(tcl.tk.call("after", "info"))
        self.assertIn(unrelated_id, ids)
        self.assertTrue(set(root_timers.pending.values()) <= ids)
        self.assertFalse(detail_timers.pending)
        root.destroy()
        self.assertFalse(root_timers.pending)
        self.assertEqual(set(tcl.tk.call("after", "info")), {unrelated_id})
        tcl.eval("update")
        self.assertEqual(called, ["unrelated"])
        self.assertEqual(errors, [])
        unrelated.destroy()

    def test_executed_callback_unregistered_and_can_reschedule(self):
        tcl = tk.Tcl()
        owner = TclOwner(tcl)
        timers = OwnedAfter(owner)
        called = []
        def first():
            called.append("first")
            self.assertEqual(timers.pending, {})
            timers.schedule("work", lambda: called.append("next"))
        timers.schedule("work", first)
        tcl.eval("update")
        self.assertEqual(called, ["first", "next"])
        self.assertEqual(timers.pending, {})
        timers.close()
        timers.schedule("late", lambda: self.fail("closed owner scheduled"))
        owner.destroy()
        self.assertEqual(tcl.tk.call("after", "info"), "")


class ProjectLifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.tcl = tk.Tcl()
        self.application = a = gui.App.__new__(gui.App)
        a.root = Mock()
        a.root_timers = Mock()
        a.adjustment_timers = Mock()
        a.project = state.new_project()
        a.project_path = None
        a.saved_snapshot = None
        a.loading = False
        a.current = None
        a.runner = None
        a.pending_arm_result = None
        a.pending_arm_refresh = False
        a.pending_apply_request = None
        a.closing = False
        a.viewer = a.viewer_stream = None
        a.settings = {}
        a.records = {}
        a.previews = {}
        a.preview_images = {}
        a.preview_labels = {}
        a.scan_folder = None
        a.startup_check_pending = False
        a.session_dir = self.folder / "session"
        a.session_dir.mkdir()
        a.preview_dirty = a.session_dir / "preview_dirty.json"
        a.active_preview_id = "preview"
        a.read_arm_result = Mock()
        def var(value=""):
            return tk.StringVar(master=self.tcl, value=value)
        a.name, a.model, a.vpd = (var() for _ in range(3))
        a.status, a.vehicle_title, a.review_text = (var() for _ in range(3))
        a.game_filter, a.vehicle_value = var("ETS2"), var()
        a.confirmed = tk.BooleanVar(master=self.tcl)
        a.transform = {k: var(v) for k,v in state.TRANSFORM_DEFAULTS.items()}
        a.pose = {k: var(v) for k,v in state.POSE_DEFAULTS.items()}
        a.wrist_offsets = {k: var(v) for k,v in state.WRIST_OFFSET_DEFAULTS.items()}
        a.appearance = {k: var(v) for k,v in state.APPEARANCE_DEFAULTS.items()}
        a.bones = {k: var() for k in state.BONES}
        a.bone_boxes = {k: Mock() for k in state.BONES}
        a.adjustment_rows = []
        a.hidden_bone_rows = []
        a.load_adjustments = Mock()
        a.load_hidden_bones = Mock()
        a.update_arm_controls_ui = Mock()
        a.refresh_vehicle_choices = Mock()
        a.selected_vehicle_records = Mock(return_value=[])
        a.choose_side = Mock()
        a.update_workflow = Mock()
        a.log = Mock()
        a.analysis_label = Mock()
        a.model_issues = Mock(return_value=[])
        a.apply_project(clean=True)

    def finish_close(self, *, answer=None, discard=True, settings_error=None):
        a = self.application
        with patch("app.messagebox.askyesnocancel", return_value=answer) as ask, \
             patch("app.messagebox.askokcancel", return_value=discard) as confirm, \
             patch("app.messagebox.showerror"), \
             patch("app.save_settings", side_effect=settings_error), \
             patch("app.owned_path", return_value=self.folder / "absent"):
            a.close()
        return ask, confirm

    def test_new_and_initial_blank_close_without_prompt(self):
        a = self.application
        self.assertFalse(a.project_has_changes())
        self.assertIsNotNone(a.saved_snapshot)
        a.name.set("edited")
        self.assertTrue(a.project_has_changes())
        a.new()
        ask, confirm = self.finish_close()
        ask.assert_not_called()
        confirm.assert_not_called()
        a.root.destroy.assert_called_once()
        a.root_timers.close.assert_called_once()
        a.adjustment_timers.close.assert_called_once()

    def test_open_legacy_normalization_then_async_inspect_clean(self):
        a = self.application
        model = self.folder / "model.pmx"
        model.write_bytes(b"fixture")
        saved = state.new_project()
        saved.update(model=str(model), name="  Saved  ", bone_map={"hips": "old", "head": ""})
        path = self.folder / "saved.json"
        state.atomic_json(path, saved)
        with patch("app.filedialog.askopenfilename", return_value=str(path)):
            a.open_project()
        self.assertEqual(a.project["name"], "Saved")
        self.assertNotIn("head", a.project["bone_map"])
        self.assertFalse(a.project_has_changes())
        result = {"bones": ["new"], "mapping": {"hips": "new"}, "height_m": 1.5,
                  "missing_bones": [], "missing_images": []}
        with patch.object(a, "start", side_effect=lambda _label, _run, done: done(result)):
            a.inspect()
        self.assertEqual(a.project["bone_map"]["hips"], "new")
        self.assertFalse(a.project_has_changes())
        ask, _ = self.finish_close()
        ask.assert_not_called()
        a.root.destroy.assert_called_once()

    def test_async_inspect_does_not_clear_edit_while_job_running(self):
        a = self.application
        model = self.folder / "model.pmx"
        model.write_bytes(b"fixture")
        a.model.set(str(model))
        a.mark_project_clean()
        callbacks = []
        a.start = lambda _label, _run, done: callbacks.append(done)
        a.inspect()
        a.name.set("edited during inspection")
        callbacks[0]({"bones": ["new"], "mapping": {"hips": "new"}, "height_m": 1.5,
                      "missing_bones": [], "missing_images": []})
        self.assertTrue(a.project_has_changes())
        ask, _ = self.finish_close(answer=None)
        ask.assert_called_once()
        a.root.destroy.assert_not_called()

    def test_scan_reconciles_saved_selection_but_not_user_edit(self):
        a = self.application
        rec = Vehicle("new", "ETS2", "test.truck", "base", "Test", False,
                      "/vehicle/test.pmd", "default", "default", "", "default", "default", [], [], "")
        a.project["selected_vehicles"] = [{"game": "ETS2", "truck": "test.truck"}]
        a.project["selected"] = ["old"]
        a.mark_project_clean()
        callbacks = []
        a.start = lambda _label, _run, done: callbacks.append(done)
        a.scan()
        callbacks.pop()(([rec], [], self.folder))
        self.assertEqual(a.project["selected"], ["new"])
        self.assertFalse(a.project_has_changes())
        a.scan()
        a.name.set("actual edit")
        callbacks.pop()(([rec], [], self.folder))
        self.assertTrue(a.project_has_changes())
        ask, _ = self.finish_close(answer=None)
        ask.assert_called_once()

    def test_invalid_fields_save_failure_and_cancel_preserve_project(self):
        a = self.application
        a.pose["back"].set("invalid")
        self.assertTrue(a.project_has_changes())
        ask, _ = self.finish_close(answer=None)
        ask.assert_called_once()
        a.root.destroy.assert_not_called()
        a.pose["back"].set("12")
        a.save_project = Mock(return_value=False)
        ask, _ = self.finish_close(answer=True)
        ask.assert_called_once()
        a.save_project.assert_called_once()
        a.root.destroy.assert_not_called()
        self.assertTrue(a.project_has_changes())

    def test_blender_discard_then_save_cancel_or_failure_keeps_dirty_marker(self):
        a = self.application
        a.previews = {"vehicle": {"preview_id": "preview"}}
        state.atomic_json(a.preview_dirty, {"preview_id": "preview", "dirty": True})
        a.name.set("edited")
        ask, confirm = self.finish_close(discard=False)
        confirm.assert_called_once()
        ask.assert_not_called()
        self.assertTrue(a.viewer_has_unapplied_changes())
        ask, confirm = self.finish_close(answer=None)
        ask.assert_called_once()
        confirm.assert_called_once()
        self.assertTrue(a.viewer_has_unapplied_changes())
        a.save_project = Mock(return_value=False)
        ask, confirm = self.finish_close(answer=True)
        a.save_project.assert_called_once_with(discard_unapplied=True)
        self.assertTrue(a.viewer_has_unapplied_changes())
        a.root.destroy.assert_not_called()

    def test_save_success_and_reopen_then_actual_edit(self):
        a = self.application
        model = self.folder / "model.pmx"
        model.write_bytes(b"fixture")
        a.model.set(str(model))
        a.name.set("saved")
        path = self.folder / "saved.json"
        def save(project):
            state.atomic_json(path, project)
            return path
        with patch("app.save_local_project", side_effect=save):
            self.assertTrue(a.save_project())
        self.assertFalse(a.project_has_changes())
        a.name.set("another")
        self.assertTrue(a.project_has_changes())
        with patch("app.filedialog.askopenfilename", return_value=str(path)):
            a.open_project()
        self.assertEqual(a.name.get(), "saved")
        self.assertFalse(a.project_has_changes())

    def test_pending_worker_retries_close_and_cancels_only_when_running(self):
        a = self.application
        a.runner = Mock()
        ask, confirm = self.finish_close()
        ask.assert_not_called()
        confirm.assert_not_called()
        a.runner.cancel.set.assert_called_once()
        a.root_timers.schedule.assert_called_with("close", a.close, 300)
        a.root.destroy.assert_not_called()
        a.runner = None
        a.pending_arm_result = {"revision": 1}
        self.finish_close()
        a.root_timers.schedule.assert_called_with("close", a.close, 300)
        a.root.destroy.assert_not_called()
        a.pending_arm_result = None
        ask, _ = self.finish_close()
        ask.assert_not_called()
        a.root.destroy.assert_called_once()

    def test_real_save_failure_during_close_does_not_discard_blender_marker(self):
        a = self.application
        a.previews = {"vehicle": {"preview_id": "preview"}}
        state.atomic_json(a.preview_dirty, {"preview_id": "preview", "dirty": True})
        model = self.folder / "model.pmx"
        model.write_bytes(b"fixture")
        a.model.set(str(model))
        with patch("app.save_local_project", side_effect=OSError("disk full")) as save:
            ask, confirm = self.finish_close(answer=True)
        save.assert_called_once()
        ask.assert_called_once()
        confirm.assert_called_once()
        self.assertTrue(a.viewer_has_unapplied_changes())
        self.assertTrue(a.project_has_changes())
        a.root.destroy.assert_not_called()

    def test_actual_edit_discard_and_settings_failure(self):
        a = self.application
        a.name.set("edited")
        ask, _ = self.finish_close(answer=False, settings_error=OSError("full"))
        ask.assert_called_once()
        a.root.destroy.assert_not_called()
        self.assertFalse(a.closing)
        self.assertTrue(a.project_has_changes())
        ask, _ = self.finish_close(answer=False)
        ask.assert_called_once()
        a.root.destroy.assert_called_once()


class RealTkLifecycleTests(unittest.TestCase):
    """Windowsの本物のTkも通る回帰。ディスプレイなしのCloudでは未実施。"""
    def make_app(self, restored=None, auto_scan=False):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("Tk display unavailable: " + str(exc))
        root.withdraw()
        def clean():
            try:
                if root.winfo_exists():
                    root.destroy()
            except tk.TclError:
                pass
        self.addCleanup(clean)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        with patch.object(gui, "APP_DIR", folder), \
             patch.object(gui, "load_last_project", return_value=restored), \
             patch.object(gui, "load_model_presets", return_value=({}, "")), \
             patch.object(gui, "discover_steam_games", return_value={}), \
             patch.object(gui, "load_settings", return_value=(dict(state.DEFAULTS), "")):
            app = gui.App(root, auto_scan=auto_scan)
        return root, app, folder

    def test_direct_detail_root_and_setup_destroy_only_owned_timers(self):
        root, app, _ = self.make_app()
        app.add_adjustment({"bone": "hair"})
        app.add_hidden_bone("hat")
        app.setup()
        wizard = app.setup_window
        self.assertTrue(wizard.timers.pending)
        # rootの他者予約は詳細の破棄で取消されない。
        other = root.after(100000, lambda: None)
        root_ids = set(app.root_timers.pending.values())
        self.assertTrue(root_ids)
        detail_ids = set(app.adjustment_timers.pending.values())
        self.assertTrue(detail_ids)
        app.detail_window.destroy()
        after_ids = set(root.tk.call("after", "info"))
        self.assertFalse(detail_ids & after_ids)
        self.assertTrue(root_ids <= after_ids)
        self.assertIn(other, after_ids)
        self.assertFalse(app.adjustment_timers.pending)
        # 他者の予約はテスト自身が解除する。全体取消は行わない。
        root.after_cancel(other)
        wizard_ids = set(wizard.timers.pending.values())
        root.destroy()
        after_ids = set(root.tk.call("after", "info"))
        self.assertFalse((root_ids | wizard_ids) & after_ids)
        self.assertFalse(app.root_timers.pending)
        self.assertFalse(wizard.timers.pending)

    def test_initial_later_setup_close_and_saved_restart_reopen_without_prompt(self):
        root, app, folder = self.make_app(auto_scan=True)
        app.root_timers.cancel("setup")
        app.setup()
        wizard = app.setup_window
        tick_ids = set(wizard.timers.pending.values())
        wizard.close()
        self.assertFalse(tick_ids & set(root.tk.call("after", "info")))
        with patch.object(gui, "save_settings"), patch.object(gui, "owned_path", return_value=folder/"missing"), \
             patch.object(gui.messagebox, "askyesnocancel") as ask:
            app.close()
        ask.assert_not_called()
        self.assertFalse(app.root_timers.pending)
        self.assertFalse(app.adjustment_timers.pending)

        saved = state.new_project()
        saved["name"] = "  Saved  "
        saved["bone_map"] = {"hips": "saved_bone", "head": ""}
        root2, app2, folder2 = self.make_app(restored=saved)
        self.assertFalse(app2.project_has_changes())
        path = folder2 / "opened.json"
        state.atomic_json(path, saved)
        with patch.object(gui.filedialog, "askopenfilename", return_value=str(path)):
            app2.open_project()
        self.assertFalse(app2.project_has_changes())
        with patch.object(gui, "save_settings"), patch.object(gui, "owned_path", return_value=folder2/"missing"), \
             patch.object(gui.messagebox, "askyesnocancel") as ask:
            app2.close()
        ask.assert_not_called()
        self.assertFalse(app2.root_timers.pending)



if __name__ == "__main__":
    unittest.main()
