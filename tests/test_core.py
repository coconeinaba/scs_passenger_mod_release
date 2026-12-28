import copy
import hashlib
import inspect
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

from app import App, output_requirement_text, vehicle_sort_key
from passenger.assets import repair_preview_tobjs, validate_references
from passenger.build import build_project, pack_converted, write_definition
from passenger.catalog import (Vehicle, VirtualFiles, codriver_seat_model,
                               legacy_vehicle_selection, records_by_passenger_side, records_by_vehicle_side,
                               records_for_selections, records_for_vehicle, representative_record, scan_game,
                               selected_vehicle_entries, toyseat_locator_names)
from passenger.jobs import JobError, Runner
from passenger import storage
from passenger.state import (ARM_CONTROL_LEGACY, ARM_CONTROL_TARGETS,
                             FINGER_JOINTS, FINGER_NAMES, POSE_DEFAULTS,
                             POSE_MODE_DEFAULT, POSE_MODE_LEGACY,
                             WRIST_OFFSET_DEFAULTS, atomic_json, normalized_arm_control,
                             load_model_presets, load_project, load_settings, new_project,
                             placement, placement_key, review_signature, save_settings)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, path, text):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_preview_refuses_full_work_disk_before_starting_spinner(self):
        app = App.__new__(App)
        app.runner = None
        app.work_dir = self.root
        app.progress = Mock()
        with patch("app.shutil.disk_usage", return_value=Mock(free=0)):
            with self.assertRaisesRegex(OSError, "空き容量"):
                app.start("着座プレビュー", Mock(), Mock())
        self.assertIsNone(app.runner)
        app.progress.start.assert_not_called()

    def test_failed_error_log_still_reports_job_failure(self):
        app = App.__new__(App)
        app.runner = None
        app.work_dir = self.root
        app.events = queue.Queue()
        app.status = Mock()
        app.progress = Mock()
        app.cancel_button = Mock()
        app.set_buttons_state = Mock()

        def fail(_runner):
            raise OSError(28, "No space left on device")

        with patch.object(Path, "write_text", side_effect=OSError(28, "No space left on device")):
            app.start("環境確認", fail, Mock())
            events = [app.events.get(timeout=3), app.events.get(timeout=3)]
        self.assertEqual([kind for kind, _ in events], ["log", "failed"])
        self.assertIn("No space left", events[-1][1][1])

    def test_full_process_log_does_not_launch_child_process(self):
        runner = Runner(self.root)
        with patch.object(Path, "open", side_effect=OSError(28, "No space left on device")), \
                patch("passenger.jobs.subprocess.Popen") as process:
            with self.assertRaises(OSError):
                runner.run(["blender"])
        process.assert_not_called()

    def test_dead_worker_is_reported_instead_of_leaving_spinner(self):
        app = App.__new__(App)
        app.events = queue.Queue()
        app.runner = Mock()
        app.worker = Mock()
        app.worker.is_alive.return_value = False
        app.job_label = "着座プレビュー"
        app.last_folder = self.root
        app.pending_arm_result = None
        app.pending_arm_refresh = False
        app.read_arm_result = Mock()
        app._poll()
        kind, value = app.events.get_nowait()
        self.assertEqual(kind, "failed")
        self.assertEqual(value[0], "着座プレビュー")

    def test_poll_is_rescheduled_even_if_ui_callback_fails(self):
        app = App.__new__(App)
        app.root = Mock()
        app.root_timers = Mock()
        app._poll = Mock(side_effect=RuntimeError("UI callback failed"))
        with self.assertRaises(RuntimeError):
            app.poll()
        app.root_timers.schedule.assert_called_once_with("poll", app.poll, 100)

    def test_catalog_mixed_extract_layout_and_real_hand_flag(self):
        # Filename alone must not decide RHD. Include resolution carries the flag.
        self.write("game/def/def/vehicle/truck/test.truck/interior/standard.sii",
                   'SiiNunit { accessory_interior_data : basic.test.truck.interior {\n'
                   'name: "Interior # one"\n@include "details.sui"\n'
                   'suitable_for: 2\nsuitable_for[0]: "high.test.truck.cabin"\n'
                   'suitable_for[1]: "low.test.truck.cabin"\n} }')
        self.write("game/def/def/vehicle/truck/test.truck/interior/details.sui",
                   'model: "/vehicle/model.pmd"\nleft_hand_traffic: true // actual flag\n')
        self.write("game/dlc_official/def/vehicle/truck/new.truck/interior/name_uk.sii",
                   'SiiNunit { accessory_interior_data : new.new.truck.interior {\n'
                   'model: "/vehicle/new.pmd"\nleft_hand_traffic: false\n} }')
        rows, errors = scan_game("ETS2", self.root / "game")
        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 2)
        truck = next(r for r in rows if r.truck == "test.truck")
        self.assertTrue(truck.rhd)
        self.assertEqual(truck.label, "Interior # one")
        self.assertEqual(len(truck.cabins), 2)
        self.assertFalse(next(r for r in rows if r.truck == "new.truck").rhd)

    def test_toyseat_locator_prefers_the_side_specific_name(self):
        self.assertEqual(toyseat_locator_names(False), ("toyseat", "toyseat_uk"))
        self.assertEqual(toyseat_locator_names(True), ("toyseat_uk", "toyseat"))

    def test_external_folder_and_scs_vehicle_sources_are_scanned_read_only(self):
        # An official mount is still needed for shared defs; the MOD itself is
        # never written to and may be a parent folder such as Example.
        self.write("game/def/vehicle/truck/official/interior/base.sii",
                   'SiiNunit { accessory_interior_data : official.base { model: "/vehicle/official.pmd" } }')
        for index in range(4):
            self.write(f"Example/Ategomp4truck/def/vehicle/truck/atego/interior/{index}.sii",
                       'SiiNunit { accessory_interior_data : atego.%d { model: "/vehicle/atego.pmd" } }' % index)
        source = {"id": "atego", "game": "ETS2", "path": str(self.root / "Example"),
                  "label": "Atego", "enabled": True}
        rows, errors = scan_game("ETS2", self.root / "game", extra_sources=[source],
                                 source_cache=self.root / "cache")
        atego = [row for row in rows if row.truck == "atego"]
        self.assertEqual(errors, [])
        self.assertEqual(len(atego), 4)
        self.assertTrue(all(row.source_id == "atego" and row.source_label == "Atego" for row in atego))
        self.assertTrue(all(not row.hand_known and not row.rhd for row in atego))

        archive = self.root / "atego.scs"
        with zipfile.ZipFile(archive, "w") as output:
            for path in (self.root / "Example/Ategomp4truck").rglob("*"):
                if path.is_file():
                    output.write(path, path.relative_to(self.root / "Example/Ategomp4truck").as_posix())
        rows, errors = scan_game("ETS2", self.root / "game", extra_sources=[
            {"id": "atego_scs", "game": "ETS2", "path": str(archive), "label": "Atego SCS", "enabled": True}],
            source_cache=self.root / "cache")
        self.assertEqual(errors, [])
        self.assertEqual(len([row for row in rows if row.truck == "atego"]), 4)
        self.assertTrue((self.root / "cache/atego_scs/.source.json").is_file())
        self.assertEqual(Path(next(row for row in rows if row.truck == "atego").converter_mounts[0]), archive)

    def test_multi_vehicle_selection_and_single_vehicle_migration(self):
        _, first = self.project_and_vehicle()
        second = Vehicle("other", first.game, "other.truck", "basic.other", "Other", True,
                         first.model, first.variant, first.look, first.exterior, first.ext_variant,
                         first.ext_look, [], [], "")
        project = new_project()
        project["selected_vehicles"] = [{"game": first.game, "truck": first.truck},
                                        {"game": second.game, "truck": second.truck}]
        self.assertEqual(selected_vehicle_entries(project), project["selected_vehicles"])
        self.assertEqual({record.key for record in records_for_selections([second, first], project)},
                         {first.key, second.key})
        self.assertEqual(set(records_by_vehicle_side([first, second])),
                         {(first.game, first.truck, "right"), (second.game, second.truck, "left")})

        legacy = new_project()
        legacy["schema_version"] = 7
        legacy.pop("selected_vehicles")
        legacy["vehicle_selection"] = {"game": first.game, "truck": first.truck}
        migrated = load_project(self.write("single-vehicle.json", json.dumps(legacy)))
        self.assertEqual(migrated["selected_vehicles"], [legacy["vehicle_selection"]])

    def test_adaptive_lap_pose_is_the_new_project_default(self):
        self.assertEqual(POSE_DEFAULTS,
                         {"back": 0.0, "hip": 0.0, "knee": 0.0, "arm": 0.0, "elbow": 0.0})
        self.assertEqual(new_project()["pose"], POSE_DEFAULTS)
        self.assertEqual(new_project()["pose_mode"], POSE_MODE_DEFAULT)
        self.assertEqual(new_project()["wrist_offsets"], WRIST_OFFSET_DEFAULTS)
        self.assertNotIn("hand_shape", new_project())
        self.assertEqual(new_project()["arm_control"]["mode"], ARM_CONTROL_TARGETS)
        self.assertTrue(new_project()["arm_control"]["linked"])
        self.assertEqual(set(new_project()["arm_control"]["fingers"]["left"]), set(FINGER_NAMES))
        self.assertEqual(new_project()["hidden_bone_groups"], [])

    def test_old_project_keeps_legacy_pose_mode(self):
        path = self.write("old.json", json.dumps({**new_project(), "schema_version": 2}))
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved.pop("pose_mode")
        saved.pop("arm_control")
        path.write_text(json.dumps(saved), encoding="utf-8")
        loaded = load_project(path)
        self.assertEqual(loaded["pose_mode"], POSE_MODE_LEGACY)
        self.assertEqual(loaded["arm_control"]["mode"], ARM_CONTROL_LEGACY)

    def test_arm_target_state_round_trip_and_normalization(self):
        project = new_project()
        project["arm_control"] = normalized_arm_control({
            "mode": ARM_CONTROL_TARGETS, "linked": False,
            "hands": {"left": {"along_ratio": 0.7, "outward_cm": 2, "height_cm": 3,
                                "rotation": {"bend_deg": 10, "side_deg": -4, "twist_deg": 8}}},
            "elbows": {"left": {"auto": False, "outward_cm": 4, "forward_cm": -1, "up_cm": 2}},
            "fingers": {"left": {"index": {"base": {
                "bend_deg": 35, "spread_deg": 8, "twist_deg": -3}}}},
        })
        path = self.write("arm-project.json", json.dumps(project))
        loaded = load_project(path)
        self.assertFalse(loaded["arm_control"]["linked"])
        self.assertEqual(loaded["arm_control"]["hands"]["left"]["along_ratio"], 0.7)
        self.assertEqual(loaded["arm_control"]["hands"]["left"]["rotation"]["twist_deg"], 8.0)
        self.assertFalse(loaded["arm_control"]["elbows"]["left"]["auto"])
        self.assertEqual(loaded["arm_control"]["fingers"]["left"]["index"]["base"]["bend_deg"], 35.0)

    def test_vehicle_sort_keys_cover_each_visible_heading(self):
        first = Vehicle("b", "ETS2", "z.truck", "z.interior", "Premium", False,
                        "/z.pmd", "default", "default", "/z_ext.pmd", "default", "default", [], [], "")
        second = Vehicle("a", "ATS", "a.truck", "a.interior", "Basic", True,
                         "/a.pmd", "default", "default", "/a_ext.pmd", "default", "default", [], [], "")
        items = [(first.key, first), (second.key, second)]
        selected = {first.key}
        for column in ("game", "truck", "interior"):
            order = [key for key, _ in sorted(items, key=lambda item: vehicle_sort_key(item, column, selected))]
            self.assertEqual(order, [second.key, first.key])
        hand_order = [key for key, _ in sorted(items, key=lambda item: vehicle_sort_key(item, "hand", selected))]
        self.assertEqual(hand_order, [first.key, second.key])
        output_order = [key for key, _ in sorted(
            items, key=lambda item: vehicle_sort_key(item, "output", selected), reverse=True)]
        self.assertEqual(output_order[0], first.key)

    def test_guided_screen_has_one_dynamic_output_action_and_consistent_labels(self):
        widgets = inspect.getsource(App.widgets)
        self.assertIn("Passenger MOD Builder", widgets)
        self.assertIn("3  Blenderで確認・調整", widgets)
        self.assertIn('"Blenderで確認"', widgets)
        self.assertIn('"モデルの詳細設定"', widgets)
        self.assertIn("output.grid_propagate(False)", widgets)
        self.assertIn('uniform="blender-review"', widgets)
        self.assertIn("self.side_status = side_status", widgets)
        self.assertIn("非表示アクセサリ", inspect.getsource(App.build_details))
        self.assertIn("非表示に追加", inspect.getsource(App.build_details))
        self.assertIn("すべて表示", inspect.getsource(App.build_details))
        self.assertIn('"次に実行する内容: 人物モデルを選択"', inspect.getsource(App.__init__))
        self.assertIn("self.next_button", widgets)
        self.assertNotIn("self.build_button", widgets)
        self.assertNotIn('text="MODを出力"', widgets)
        self.assertNotIn("車種差異を確認", inspect.getsource(App.update_workflow))

    def test_output_area_shows_only_the_first_required_action(self):
        issues = ["freightliner.cascadia2019 / 右助手席をBlenderで確認する必要があります",
                  "freightliner.cascadia2024 / 右助手席をBlenderで確認する必要があります"]
        self.assertEqual(output_requirement_text(issues), "出力前に必要: " + issues[0])
        self.assertEqual(output_requirement_text([]), "出力準備完了")
        dialog = inspect.getsource(App.choose_vehicles_dialog)
        self.assertIn("チェック: MOD出力に含める車種", dialog)
        self.assertIn("選択行の助手席側を右に指定", dialog)
        self.assertIn("選択を確定", dialog)
        self.assertIn('tree.identify_column(event.x) != "#1"', dialog)
        self.assertIn("selection_controls.grid(row=0", dialog)
        self.assertIn("side_controls.grid(row=1", dialog)
        self.assertIn("ttk.Button(side_controls, text=\"選択を確定\"", dialog)
        self.assertIn("os.startfile(folder)", inspect.getsource(App.build))

    def test_next_vehicle_confirmation_is_sorted_and_never_uses_difference_check(self):
        app = App.__new__(App)
        app.side_is_confirmed = Mock(return_value=False)
        groups = {
            ("ETS2", "daf.2021", "left"): ["daf-left"],
            ("ATS", "freightliner.cascadia2019", "left"): ["cas-left"],
            ("ATS", "freightliner.cascadia2019", "right"): ["cas-right"],
        }

        next_item = app.next_pending_vehicle_side(groups)

        self.assertEqual(next_item[:3], ("ATS", "freightliner.cascadia2019", "right"))
        self.assertNotIn("difference_check_target", inspect.getsource(App))

    def test_only_blender_reflection_confirms_and_preserves_displayed_vehicle(self):
        project, record = self.project_and_vehicle()
        config = placement(project, record)
        config["confirmed"] = False
        config.pop("review_signature", None)
        app = App.__new__(App)
        app.project = project
        app.records = {record.key: record}
        app.current = record.key
        app.model_issues = Mock(return_value=[])
        app.environment_issues = Mock(return_value=[])
        app.gather = Mock()
        app.settings = {}
        app.previews = {}
        app.confirmed = Mock()
        app.review_text = Mock()
        app.preview_images = {}
        app.preview_labels = {"right": Mock()}
        app.open_preview = Mock()
        app.log = Mock()
        app.status = Mock()
        app.update_workflow = Mock()
        app.select_vehicle_side = Mock()
        app.next_pending_vehicle_side = Mock(return_value=("ETS2", "next.truck", "left", []))
        callbacks = []
        app.start = lambda _label, _operation, done: callbacks.append(done)
        result = {"image": "preview.png", "blend": "editable.blend", "missing_adjustments": []}

        with patch("app.tk.PhotoImage", return_value=Mock(), create=True):
            app.preview(confirm=False)
            callbacks.pop()(result)
        self.assertFalse(placement(project, record)["confirmed"])
        app.select_vehicle_side.assert_not_called()

        with patch("app.tk.PhotoImage", return_value=Mock(), create=True):
            app.preview(confirm=True)
            callbacks.pop()(result)
        self.assertTrue(placement(project, record)["confirmed"])
        app.select_vehicle_side.assert_not_called()
        self.assertEqual(app.current, record.key)
        self.assertIn("next.truck / 左助手席", app.status.set.call_args.args[0])

    def test_review_status_list_switches_the_preview_vehicle(self):
        first = Vehicle("first", "ATS", "freightliner.cascadia2019", "basic.first", "First", False,
                        "/vehicle/interior.pmd", "default", "default", "/vehicle/exterior.pmd",
                        "default", "default", [], [], "")
        second = Vehicle("second", "ETS2", "daf.2021", "basic.second", "Second", False,
                         "/vehicle/interior.pmd", "default", "default", "/vehicle/exterior.pmd",
                         "default", "default", [], [], "")

        class ReviewTree:
            def selection(self):
                return ("ETS2|daf.2021",)

            def item(self, _item, _option):
                return ("ETS2", "daf.2021", "要確認", "対象なし")

        changes = []

        class Variable:
            def __init__(self, name, value):
                self.name = name
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                changes.append((self.name, value))
                self.value = value

        app = App.__new__(App)
        app.loading = False
        app.vehicle_review_tree = ReviewTree()
        app.game_filter = Variable("game", "ATS")
        app.vehicle_value = Variable("vehicle", "freightliner.cascadia2019")
        app.side_choice = Mock()
        app.side_choice.get.return_value = "right"
        app.current = None
        app.records = {first.key: first, second.key: second}
        app.selected_vehicle_records = Mock(return_value=[first, second])
        app.side_tabs = Mock()
        app.side_tab_frames = {"right": "right-tab", "left": "left-tab"}
        app.preview_labels = {"right": Mock(), "left": Mock()}
        app.choose_side = Mock()
        app.status = Mock()

        app.choose_review_vehicle()

        self.assertEqual(changes[:2], [("vehicle", "daf.2021"), ("game", "ETS2")])
        app.side_tabs.select.assert_called_once_with("right-tab")
        app.choose_side.assert_called_once()
        self.assertIn("daf.2021", app.status.set.call_args.args[0])

    def test_missing_include_and_cycles_are_not_guessed(self):
        self.write("game/def/vehicle/truck/test/interior/a.sii",
                   'SiiNunit { accessory_interior_data : a.test.interior { @include "missing.sui" } }')
        rows, errors = scan_game("ATS", self.root / "game")
        self.assertEqual(rows, [])
        self.assertEqual(len(errors), 1)
        self.write("game/def/a.sui", '@include "/def/b.sui"')
        self.write("game/def/b.sui", '@include "/def/a.sui"')
        with self.assertRaises(ValueError):
            VirtualFiles([self.root / "game"]).expand("/def/a.sui")

    def test_settings_preserve_unknown_and_broken_backup(self):
        path = self.write("settings.json", '{"future_option": {"keep": true}, "blender": "old"}')
        settings, warning = load_settings(path)
        self.assertFalse(warning)
        settings["blender"] = "new"
        save_settings(settings, path)
        self.assertTrue(json.loads(path.read_text())["future_option"]["keep"])
        path.write_text("{broken", encoding="utf-8")
        settings, warning = load_settings(path)
        self.assertTrue(warning)
        save_settings(settings, path)
        backups = list(self.root.glob("settings.invalid.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "{broken")

    def test_saved_external_work_location_is_ignored(self):
        path = self.root / "settings.json"
        atomic_json(path, {"work": r"C:\Users\Example\Documents\Passenger MOD Builder\work"})
        settings, warning = load_settings(path)
        self.assertFalse(warning)
        self.assertEqual(Path(settings["work"]), storage.WORK)
        save_settings(settings, path)
        self.assertEqual(Path(json.loads(path.read_text())["work"]), storage.WORK)

    def test_old_project_and_named_presets_are_persisted_safely(self):
        old = new_project()
        old["schema_version"] = 1
        old.pop("appearance")
        old.pop("bone_adjustments")
        old.pop("pose_mode")
        old.pop("arm_control")
        old.pop("wrist_offsets")
        path = self.root / "project.json"
        atomic_json(path, old)
        migrated = load_project(path)
        self.assertEqual(migrated["schema_version"], 13)
        self.assertEqual(migrated["pose_mode"], POSE_MODE_LEGACY)
        self.assertEqual(migrated["arm_control"]["mode"], ARM_CONTROL_LEGACY)
        self.assertEqual(migrated["wrist_offsets"], WRIST_OFFSET_DEFAULTS)
        self.assertNotIn("hand_shape", migrated)
        self.assertEqual(migrated["arm_control"]["fingers"]["left"]["index"]["base"]["bend_deg"], 0.0)
        self.assertEqual(migrated["appearance"]["brightness"], 100.0)
        presets = self.root / "model_presets.json"
        atomic_json(presets, {"schema_version": 1, "presets": {"first": {"model_sha256": "abc"}, "second": {}}})
        loaded, warning = load_model_presets(presets)
        self.assertFalse(warning)
        self.assertEqual(set(loaded), {"first", "second"})

    def test_local_project_has_one_previous_version_and_external_copy_is_new_only(self):
        project = new_project()
        project["model"] = "model.pmx"
        project["selected_vehicles"] = [{"game": "ETS2", "truck": "test"}]
        project["bone_adjustments"] = [{"bone": "CoatRoot", "x": 10.0, "y": 0.0, "z": 0.0}]
        project["hidden_bone_groups"] = ["Witch_Hat.001"]
        project["placements"]["vehicle:ETS2:test:right"] = {
            "confirmed": True, "review_signature": "reviewed", "up": 8.0}
        with patch.object(storage, "PROJECTS", self.root / "projects"), \
                patch.object(storage, "BACKUPS", self.root / "backups"):
            target = storage.save_project(project)
            project["name"] = "second"
            storage.save_project(project)
            self.assertEqual(storage.load_last_project()["name"], "second")
            self.assertTrue(storage.load_last_project()["placements"]["vehicle:ETS2:test:right"]["confirmed"])
            self.assertEqual(load_project(self.root / "backups" / "previous_project.json")["name"], "Passenger")
            self.assertEqual(len(list((self.root / "backups").iterdir())), 1)
            external = self.root / "external" / "project.json"
            storage.copy_new(target, external)
            with self.assertRaises(FileExistsError):
                storage.copy_new(target, external)
            self.assertEqual(load_project(external)["name"], "second")

    def test_preview_cleanup_waits_for_matching_viewer_ack(self):
        app = App.__new__(App)
        app.session_dir = self.root / "session"
        app.session_dir.mkdir()
        old = app.session_dir / "old_preview"
        old.mkdir()
        (old / "editable.blend").write_bytes(b"scene")
        current = app.session_dir / "new_preview"
        current.mkdir()
        app.pending_preview_cleanup = [old]
        app.active_preview_id = "new"
        app.preview_ack = app.session_dir / "preview_ack.json"
        app.log = Mock()
        atomic_json(app.preview_ack, {"preview_id": "old", "blend": str(current / "editable.blend")})
        app.read_preview_ack()
        self.assertTrue(old.exists())
        atomic_json(app.preview_ack, {"preview_id": "new", "blend": str(current / "editable.blend")})
        app.read_preview_ack()
        self.assertFalse(old.exists())
        self.assertTrue(current.exists())

    def test_conversion_workspace_is_removed_before_completion_dialog(self):
        app = App.__new__(App)
        app.session_dir = self.root / "session"
        folder = app.session_dir / "build"
        app.runner = Runner(folder)
        app.last_folder = folder
        app.job_label = "MOD出力"
        app.worker = None
        app.events = queue.Queue()
        app.status = Mock()
        app.progress = Mock()
        app.cancel_button = Mock()
        app.set_buttons_state = Mock()
        app.update_workflow = Mock()
        app.read_arm_result = Mock()
        app.pending_arm_result = None
        app.pending_arm_refresh = False
        app.log = Mock()
        checked = []
        app.events.put(("done", (lambda _result: checked.append(folder.exists()), None)))
        app._poll()
        self.assertEqual(checked, [False])
        self.assertFalse(folder.exists())

    def test_finished_build_publishes_only_three_artifact_types(self):
        stage = self.root / "work" / "build_one"
        stage.mkdir(parents=True)
        (stage / "person_ats.zip").write_bytes(b"zip")
        (stage / "project.json").write_text("{}", encoding="utf-8")
        (stage / "conversion.tmp").write_bytes(b"intermediate")
        report = {"games": {"ATS": {"zip": str(stage / "person_ats.zip")}}}
        destination = storage.publish_build(stage, self.root / "external", report)
        self.assertEqual({item.name for item in destination.iterdir()},
                         {"person_ats.zip", "project.json", "build_report.json"})
        self.assertFalse((destination / "conversion.tmp").exists())

    def project_and_vehicle(self):
        model = self.write("sample.pmx", "test fixture - never a buildable model")
        project = new_project()
        project["model"] = str(model)
        record = Vehicle("v0123456789", "ETS2", "test.truck", "basic.test.truck.interior", "Basic", False,
                         "/vehicle/interior.pmd", "default", "default", "/vehicle/exterior.pmd", "default", "default",
                         [], [], "")
        project["selected"] = [record.key]
        config = placement(project, record)
        config["confirmed"] = True
        config["review_signature"] = review_signature(project, record)
        return project, record

    def test_default_codriver_seat_model_is_resolved_for_preview(self):
        mount = self.root / "mount"
        source = self.write(
            "mount/def/vehicle/truck/test.truck/interior/basic.sii",
            'SiiNunit { accessory_interior_data : basic.test.truck.interior {\n'
            ' model: "/vehicle/interior.pmd"\n'
            ' defaults[]: "/def/vehicle/truck/test.truck/accessory/codrv_seat/standard.sii"\n} }')
        self.write(
            "mount/def/vehicle/truck/test.truck/accessory/codrv_seat/standard.sii",
            'SiiNunit { accessory_addon_data : standard.test.truck.codrv_seat {\n'
            ' interior_model: "/vehicle/truck/test/seat.pmd"\n'
            ' interior_model_uk: "/vehicle/truck/test/seat_uk.pmd"\n'
            ' variant: fabric\n look: default\n} }')
        record = Vehicle("seat", "ETS2", "test.truck", "basic.test.truck.interior", "Basic", False,
                         "/vehicle/interior.pmd", "default", "default", "", "default", "default",
                         [], [str(mount)], str(source))

        seat = codriver_seat_model(record)

        self.assertEqual(seat["model"], "/vehicle/truck/test/seat.pmd")
        self.assertEqual(seat["variant"], "fabric")
        record.rhd = True
        self.assertEqual(codriver_seat_model(record)["model"], "/vehicle/truck/test/seat_uk.pmd")

    def test_review_invalidates_on_pose_or_source_change(self):
        project, record = self.project_and_vehicle()
        signature = review_signature(project, record)
        project["pose_mode"] = POSE_MODE_LEGACY
        self.assertNotEqual(signature, review_signature(project, record))
        project["pose_mode"] = POSE_MODE_DEFAULT
        project["pose"]["back"] += 2
        self.assertNotEqual(signature, review_signature(project, record))
        project["pose"]["back"] -= 2
        project["wrist_offsets"]["right_z"] = 1
        self.assertEqual(signature, review_signature(project, record))
        project["wrist_offsets"]["right_z"] = 0
        project["arm_control"]["linked"] = False
        self.assertNotEqual(signature, review_signature(project, record))
        project["arm_control"]["linked"] = True
        project["arm_control"]["fingers"]["left"]["index"]["base"]["bend_deg"] = 10.0
        self.assertNotEqual(signature, review_signature(project, record))
        with self.assertRaisesRegex(JobError, "プレビュー"):
            build_project(project, [record], {}, Runner(self.root / "job"))

    def test_matching_arm_result_switches_mode_and_invalidates_review(self):
        project, record = self.project_and_vehicle()
        signature = review_signature(project, record)
        app = App.__new__(App)
        app.current = record.key
        other = Vehicle("other", "ETS2", "other.truck", "basic.other.interior", "Other", False,
                        "/vehicle/interior.pmd", "default", "default", "/vehicle/exterior.pmd",
                        "default", "default", [], [], "")
        other_config = placement(project, other)
        other_config["confirmed"] = True
        other_config["review_signature"] = review_signature(project, other)
        other_signature = other_config["review_signature"]
        app.records = {record.key: record, other.key: other}
        app.project = project
        app.previews = {record.key: {"preview_id": "preview-1", "signature": signature}}
        app.model = Mock()
        app.model.get.return_value = project["model"]
        app.gather = Mock()
        app.log = Mock()
        app.status = Mock()
        app.pose = {key: Mock() for key in POSE_DEFAULTS}
        app.wrist_offsets = {key: Mock() for key in WRIST_OFFSET_DEFAULTS}
        app.transform = {key: Mock() for key in ("scale", "right", "forward", "up",
                                                  "yaw", "pitch", "roll")}
        app.update_arm_controls_ui = Mock()
        app.invalidate = Mock()
        app.pending_arm_refresh = False
        payload = {
            "preview_id": "preview-1", "review_signature": signature,
            "vehicle_key": record.key, "model": project["model"],
            "arm_control": {"mode": ARM_CONTROL_TARGETS, "linked": False,
                            "hands": {"left": {"along_ratio": 0.5, "outward_cm": 3,
                                               "height_cm": 2,
                                               "rotation": {"bend_deg": 5, "side_deg": 0,
                                                            "twist_deg": 10}}},
                            "elbows": {"left": {"auto": True}, "right": {"auto": True}}},
            "transform": {"scale": 92.0, "right": 2.0, "forward": -3.0, "up": 7.0,
                          "yaw": 4.0, "pitch": -2.0, "roll": 1.0},
            "clothing_correction": {"version": 1, "model_sha256": "a" * 64, "strength": 1,
                "pose": {"hips": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]},
                "meshes": [{"object": "dress", "topology": "b" * 64, "count": 3,
                            "selected": [0], "deltas": [[0, 0.01, 0, 0]]}]},
        }

        app.apply_arm_result(payload)

        self.assertEqual(app.project["arm_control"]["mode"], ARM_CONTROL_TARGETS)
        self.assertFalse(app.project["arm_control"]["linked"])
        self.assertEqual(app.project["arm_control"]["hands"]["left"]["rotation"]["bend_deg"], 5.0)
        self.assertEqual(app.project["pose"]["arm"], 0.0)
        self.assertEqual(app.project["wrist_offsets"], WRIST_OFFSET_DEFAULTS)
        self.assertEqual(placement(app.project, record)["scale"], 92.0)
        self.assertEqual(placement(app.project, record)["forward"], -3.0)
        self.assertFalse(placement(app.project, record)["confirmed"])
        self.assertNotIn("clothing_correction", placement(app.project, record))
        self.assertNotIn("clothing_correction", placement(app.project, other))
        self.assertTrue(placement(app.project, other)["confirmed"])
        self.assertIn("arm_control", placement(app.project, other))
        self.assertEqual(other_signature, review_signature(app.project, other))
        self.assertTrue(app.pending_arm_refresh)
        app.invalidate.assert_called_once_with(True)

    def test_blender_auxiliary_result_updates_xyz_and_invalidates_all_reviews(self):
        project, record = self.project_and_vehicle()
        signature = review_signature(project, record)
        app = App.__new__(App)
        app.current = record.key
        app.records = {record.key: record}
        app.project = project
        app.previews = {record.key: {"preview_id": "preview-aux", "signature": signature}}
        app.model = Mock()
        app.model.get.return_value = project["model"]
        app.gather = Mock()
        app.log = Mock()
        app.status = Mock()
        app.pose = {key: Mock() for key in POSE_DEFAULTS}
        app.wrist_offsets = {key: Mock() for key in WRIST_OFFSET_DEFAULTS}
        app.transform = {key: Mock() for key in ("scale", "right", "forward", "up",
                                                  "yaw", "pitch", "roll")}
        app.load_adjustments = Mock()
        app.update_arm_controls_ui = Mock()
        app.invalidate = Mock()
        app.pending_arm_refresh = False
        angles = [{"bone": "hair.root", "x": 12.0, "y": 0.0, "z": 0.0,
                   "translation": {"x": 0.02, "y": -0.01, "z": 0.0}}]
        app.apply_arm_result({"preview_id": "preview-aux", "review_signature": signature,
                              "vehicle_key": record.key, "model": project["model"],
                              "schema_version": 5, "bone_adjustment_mode": "pose_channel_delta",
                              "arm_control": project["arm_control"], "bone_adjustments": angles})
        self.assertEqual(app.project["bone_adjustments"], angles)
        self.assertEqual(app.project['bone_adjustment_mode'], 'pose_channel_delta')
        app.load_adjustments.assert_called_once_with(angles)
        app.invalidate.assert_called_once_with(False)
        self.assertTrue(app.pending_arm_refresh)

    def reflection_after_side_advance(self):
        project, right = self.project_and_vehicle()
        left = copy.deepcopy(right)
        left.key, left.rhd = "left-side", True
        project["selected"].append(left.key)
        placement(project, left).update(forward=37.0, confirmed=False)
        app = App.__new__(App)
        app.project, app.records, app.current = project, {right.key: right, left.key: left}, left.key
        app.active_preview_id = "visible-right"
        signature = review_signature(project, right)
        app.previews = {right.key: {"preview_id": app.active_preview_id, "signature": signature}}
        app.preview_dirty = self.root / "dirty.json"
        atomic_json(app.preview_dirty, {"preview_id": app.active_preview_id, "dirty": False})
        app.model = Mock()
        app.model.get.return_value = project["model"]
        app.gather, app.log, app.status = Mock(), Mock(), Mock()
        app.pose = {key: Mock() for key in POSE_DEFAULTS}
        app.wrist_offsets = {key: Mock() for key in WRIST_OFFSET_DEFAULTS}
        app.transform = {key: Mock() for key in ("scale", "right", "forward", "up", "yaw", "pitch", "roll")}
        app.load_adjustments, app.update_arm_controls_ui, app.invalidate = Mock(), Mock(), Mock()
        app.select_vehicle_side = Mock(side_effect=lambda _game, _truck, side:
                                      setattr(app, "current", left.key if side == "left" else right.key))
        app.pending_arm_result, app.pending_arm_refresh, app.runner = None, False, None
        payload = {"schema_version": 5, "preview_id": app.active_preview_id,
                   "review_signature": signature, "vehicle_key": right.key, "model": project["model"],
                   "arm_control": project["arm_control"], "bone_adjustment_mode": "pose_channel_delta",
                   "bone_adjustments": [{"bone": "skirt", "x": 12.0, "y": 0.0, "z": 0.0,
                                         "translation": {"x": 0.01, "y": 0.0, "z": 0.0}}],
                   "transform": {"forward": -3.0}}
        return app, right, left, payload

    def test_reflection_routes_to_visible_preview_after_side_advance_and_saves(self):
        app, right, left, payload = self.reflection_after_side_advance()
        left_before = copy.deepcopy(placement(app.project, left))
        app.apply_arm_result(payload)
        self.assertEqual(app.current, right.key)
        self.assertEqual(placement(app.project, left), left_before)
        self.assertEqual(placement(app.project, right)["forward"], -3.0)
        self.assertTrue(app.pending_arm_refresh)
        self.assertFalse(app.viewer_has_unapplied_changes())

        # Complete the real preview callback without switching away from Blender.
        app.model_issues, app.environment_issues = Mock(return_value=[]), Mock(return_value=[])
        app.settings, app.preview_images = {}, {}
        app.confirmed, app.review_text, app.update_workflow, app.open_preview = Mock(), Mock(), Mock(), Mock()
        app.preview_labels = {"right": Mock(), "left": Mock()}
        app.next_pending_vehicle_side = Mock(return_value=(left.game, left.truck, "left", [left]))
        callbacks = []
        app.start = lambda _label, _operation, done: callbacks.append(done)
        app.pending_arm_refresh = False
        with patch("app.tk.PhotoImage", return_value=Mock()):
            app.preview(confirm=True)
            callbacks.pop()({"image": "preview.png", "blend": "editable.blend", "missing_adjustments": []})
        self.assertEqual(app.current, right.key)
        self.assertTrue(placement(app.project, right)["confirmed"])
        app.read_arm_result, app.root = Mock(), Mock()
        saved = self.root / "saved.json"
        def save(project):
            atomic_json(saved, project)
            return saved
        with patch("app.save_local_project", side_effect=save), patch("app.messagebox.showwarning") as warning:
            self.assertTrue(app.save_project())
            warning.assert_not_called()
        restored = load_project(saved)
        self.assertEqual(restored["bone_adjustments"], payload["bone_adjustments"])
        self.assertEqual(placement(restored, right)["forward"], -3.0)
        self.assertEqual(placement(restored, left)["forward"], 37.0)

    def test_other_tab_does_not_allow_obsolete_or_changed_preview_results(self):
        for failure in ("active-preview", "model", "signature", "selection", "vehicle-key"):
            with self.subTest(failure=failure):
                app, right, _left, payload = self.reflection_after_side_advance()
                if failure == "active-preview":
                    app.active_preview_id = "newer-preview"
                elif failure == "model":
                    payload["model"] = str(self.root / "other.pmx")
                elif failure == "signature":
                    app.project["pose"]["back"] += 1
                elif failure == "selection":
                    app.project["selected"].remove(right.key)
                else:
                    payload["vehicle_key"] = "unknown"
                before = copy.deepcopy(app.project)
                app.apply_arm_result(payload)
                self.assertEqual(app.project, before)
                app.select_vehicle_side.assert_not_called()
                self.assertFalse(app.pending_arm_refresh)
                self.assertTrue(app.viewer_has_unapplied_changes())

    def test_save_still_requires_reflection_for_actual_unapplied_edits(self):
        app, _right, _left, _payload = self.reflection_after_side_advance()
        atomic_json(app.preview_dirty, {"preview_id": app.active_preview_id, "dirty": True})
        app.read_arm_result, app.root = Mock(), Mock()
        with patch("app.save_local_project") as save, patch("app.messagebox.showwarning") as warning:
            self.assertFalse(app.save_project())
            save.assert_not_called()
            warning.assert_called_once()

    def test_legacy_fist_migrates_to_individual_joint_angles(self):
        legacy = new_project()
        legacy["schema_version"] = 5
        legacy["hand_shape"] = "fist"
        legacy["arm_control"].pop("fingers")
        legacy["arm_control"]["hands"] = {
            "left": {"along_ratio": 0.6, "outward_cm": 0, "height_cm": 1,
                     "twist_deg": 17}}
        path = self.write("legacy-fist.json", json.dumps(legacy))

        migrated = load_project(path)

        self.assertNotIn("hand_shape", migrated)
        self.assertEqual(migrated["schema_version"], 13)
        self.assertEqual(migrated["arm_control"]["hands"]["left"]["rotation"]["twist_deg"], 17.0)
        for side in ("left", "right"):
            for finger in FINGER_NAMES:
                self.assertGreater(migrated["arm_control"]["fingers"][side][finger]["base"]["bend_deg"], 0)

    def test_hidden_accessory_changes_review_and_migrates_as_empty(self):
        project, record = self.project_and_vehicle()
        signature = review_signature(project, record)
        project["hidden_bone_groups"] = ["Witch_Hat.001", "Witch_Hat.001"]
        self.assertNotEqual(signature, review_signature(project, record))
        project["schema_version"] = 9
        migrated = load_project(self.write("hidden-groups.json", json.dumps(project)))
        self.assertEqual(migrated["hidden_bone_groups"], ["Witch_Hat.001"])
        old = new_project()
        old["schema_version"] = 9
        old.pop("hidden_bone_groups")
        self.assertEqual(load_project(self.write("no-hidden-groups.json", json.dumps(old)))["hidden_bone_groups"], [])

    def test_common_review_migration_requires_direct_review_for_matched_trucks(self):
        project, base = self.project_and_vehicle()
        matched = Vehicle("matched", base.game, "other.truck", "basic.other.interior", "Other", False,
                          base.model, base.variant, base.look, base.exterior, base.ext_variant,
                          base.ext_look, [], [], "")
        matched_config = placement(project, matched)
        matched_config["confirmed"] = True
        matched_config["review_signature"] = review_signature(project, matched)
        project["schema_version"] = 9
        project["common_reviews"] = {"ETS2:right": {"base": base.truck,
                                                     "matched": [matched.truck], "different": []}}

        migrated = load_project(self.write("common-review.json", json.dumps(project)))

        self.assertTrue(placement(migrated, base)["confirmed"])
        self.assertTrue(placement(migrated, base)["legacy_direct_review"])
        self.assertFalse(placement(migrated, matched)["confirmed"])
        self.assertNotIn("review_signature", placement(migrated, matched))
        self.assertNotIn("legacy_direct_review", placement(migrated, matched))
        self.assertEqual(migrated["common_reviews"], {})
        app = App.__new__(App)
        app.project = migrated
        self.assertTrue(app.side_is_confirmed("right", [base]))

    def test_finger_pose_has_three_joints_and_rejects_out_of_range(self):
        project = new_project()
        for side in ("left", "right"):
            for finger in FINGER_NAMES:
                self.assertEqual(tuple(project["arm_control"]["fingers"][side][finger]), FINGER_JOINTS)
        project["arm_control"]["fingers"]["left"]["index"]["middle"]["spread_deg"] = 1.0
        with self.assertRaisesRegex(ValueError, "指関節"):
            from passenger.state import validate_project
            validate_project(project, require_model=False)

    def test_stale_arm_result_is_ignored(self):
        project, record = self.project_and_vehicle()
        original = copy.deepcopy(project["arm_control"])
        signature = review_signature(project, record)
        app = App.__new__(App)
        app.current = record.key
        app.records = {record.key: record}
        app.project = project
        app.previews = {record.key: {"preview_id": "current", "signature": signature}}
        app.model = Mock()
        app.model.get.return_value = project["model"]
        app.gather = Mock()
        app.log = Mock()
        app.apply_arm_result({"preview_id": "old", "review_signature": signature,
                              "vehicle_key": record.key, "model": project["model"]})
        self.assertEqual(app.project["arm_control"], original)
        app.log.assert_called_once()

    def test_placement_is_shared_by_truck_and_passenger_side(self):
        project, first = self.project_and_vehicle()
        second = Vehicle("v9876543210", first.game, first.truck, "premium.test.truck.interior", "Premium",
                         first.rhd, first.model, first.variant, first.look, first.exterior, first.ext_variant,
                         first.ext_look, [], [], "")
        placement(project, first)["up"] = 17
        self.assertEqual(placement_key(first), placement_key(second))
        self.assertEqual(placement(project, second)["up"], 17)
        project["appearance"]["brightness"] = 115
        self.assertNotEqual(placement(project, first)["review_signature"], review_signature(project, second))

    def test_vehicle_choice_collects_all_interiors_and_both_sides(self):
        _, first = self.project_and_vehicle()
        right_second = Vehicle("right2", first.game, first.truck, "premium.test.truck.interior", "Premium",
                               False, first.model, "premium", first.look, first.exterior,
                               first.ext_variant, first.ext_look, [], [], "")
        left = Vehicle("left1", first.game, first.truck, "basic_uk.test.truck.interior", "Basic UK",
                       True, "/vehicle/interior_uk.pmd", first.variant, first.look, first.exterior,
                       first.ext_variant, first.ext_look, [], [], "")
        other = Vehicle("other", first.game, "other.truck", "basic.other.interior", "Other",
                        False, first.model, first.variant, first.look, first.exterior,
                        first.ext_variant, first.ext_look, [], [], "")

        chosen = records_for_vehicle([other, right_second, left, first],
                                     {"game": first.game, "truck": first.truck})
        sides = records_by_passenger_side(chosen)

        self.assertEqual({record.key for record in chosen}, {first.key, "right2", "left1"})
        self.assertEqual([record.interior for record in sides["right"]],
                         ["basic.test.truck.interior", "premium.test.truck.interior"])
        self.assertEqual(representative_record(sides["left"]).key, "left1")

        one_sided = records_by_passenger_side(records_for_vehicle(
            [other, right_second, first], {"game": first.game, "truck": first.truck}))
        self.assertEqual(len(one_sided["right"]), 2)
        self.assertEqual(one_sided["left"], [])

    def test_legacy_vehicle_selection_migrates_one_truck_and_preserves_conflict(self):
        _, first = self.project_and_vehicle()
        same = Vehicle("same", first.game, first.truck, "other.test.truck.interior", "Other",
                       True, first.model, first.variant, first.look, first.exterior,
                       first.ext_variant, first.ext_look, [], [], "")
        other = Vehicle("other", first.game, "different.truck", "basic.different.interior", "Different",
                        False, first.model, first.variant, first.look, first.exterior,
                        first.ext_variant, first.ext_look, [], [], "")

        selection, conflict = legacy_vehicle_selection([first, same, other], [first.key, same.key])
        self.assertEqual(selection, {"game": first.game, "truck": first.truck})
        self.assertFalse(conflict)
        selection, conflict = legacy_vehicle_selection([first, same, other], [first.key, other.key])
        self.assertEqual(selection, {})
        self.assertTrue(conflict)

        project = new_project()
        project["model"] = str(self.write("legacy-model.pmx", "fixture"))
        project["selected"] = [first.key, other.key]
        project["vehicle_selection"] = {}
        with self.assertRaisesRegex(JobError, "複数車種"):
            build_project(project, [first, same, other], {}, Runner(self.root / "legacy-conflict"))
        self.assertEqual(project["selected"], [first.key, other.key])

    def test_unified_definition_contains_every_interior_for_one_side(self):
        project, first = self.project_and_vehicle()
        second = Vehicle("right2", first.game, first.truck, "premium.test.truck.interior", "Premium",
                         False, first.model, "premium", first.look, first.exterior,
                         first.ext_variant, first.ext_look, [], [], "")
        models = {"interior": "/vehicle/person_i.pmd", "exterior": "/vehicle/person_e.pmd"}

        relative = write_definition(self.root, project, first, models, [first, second])
        text = (self.root / relative).read_text(encoding="utf-8")

        self.assertTrue(relative.endswith("_right.sii"))
        self.assertIn('suitable_for[]: "basic.test.truck.interior"', text)
        self.assertIn('suitable_for[]: "premium.test.truck.interior"', text)

    def test_workflow_lists_both_side_reviews_and_external_tool_issue(self):
        project, right = self.project_and_vehicle()
        left = Vehicle("left", right.game, right.truck, "basic_uk.test.truck.interior", "Basic UK",
                       True, right.model, right.variant, right.look, right.exterior,
                       right.ext_variant, right.ext_look, [], [], "")
        project["vehicle_selection"] = {"game": right.game, "truck": right.truck}
        project["selected"] = [right.key, left.key]
        for record in (right, left):
            config = placement(project, record)
            config["confirmed"] = False
            config.pop("review_signature", None)
        app = App.__new__(App)
        app.project = project
        app.records = {right.key: right, left.key: left}
        app.model = Mock()
        app.model.get.return_value = project["model"]
        app.model_report = {"missing_bones": [], "missing_images": []}
        app.bones = {}
        app.bone_names = []
        app.environment_issues = Mock(return_value=["Conversion Toolsの場所が未設定です"])

        issues = app.workflow_issues(for_build=True)

        self.assertIn("test.truck / 右助手席をBlenderで確認する必要があります", issues)
        self.assertIn("test.truck / 左助手席をBlenderで確認する必要があります", issues)
        self.assertIn("Conversion Toolsの場所が未設定です", issues)

    def test_startup_vehicle_scan_waits_for_restored_model_inspection(self):
        app = App.__new__(App)
        app.root = Mock()
        app.root_timers = Mock()
        app.runner = Mock()
        app.scan = Mock()
        app.startup_scan()
        app.scan.assert_not_called()
        app.root_timers.schedule.assert_called_once_with("startup_scan", app.startup_scan, 300)
        retry = app.root_timers.schedule.call_args.args[1]
        app.runner = None
        retry()
        app.scan.assert_called_once_with()

    def test_next_action_loads_catalog_before_opening_vehicle_selection(self):
        app = App.__new__(App)
        app.records = {}
        app.model = Mock()
        app.model.get.return_value = "checked-model.vrm"
        app.model_report = {}
        app.model_issues = Mock(side_effect=lambda: [])
        app.environment_issues = Mock(return_value=[])
        app.selected_side_records = Mock(return_value={"right": [], "left": []})
        app.selected_vehicle_sides = Mock(return_value={})
        app.selected_vehicle_records = Mock(return_value=[])
        for name in ("requirements_text", "side_summary", "side_tabs", "right_review_text",
                     "left_review_text", "model_check_text", "next_step_text", "next_button",
                     "scan", "choose_vehicles_dialog"):
            setattr(app, name, Mock())
        app.side_tab_frames = {"right": "right", "left": "left"}
        app.update_workflow()
        self.assertEqual(app.workflow_issues(), ["車種一覧を読み込む必要があります"])
        app.next_step_text.set.assert_called_with("次に実行する内容: 車種を読み込む")
        app.run_next_action()
        app.scan.assert_called_once_with()
        app.choose_vehicles_dialog.assert_not_called()
        app.records = {"available": Mock()}
        app.update_workflow()
        self.assertEqual(app.workflow_issues(), ["車種が未選択です"])
        app.next_button.configure.assert_called_with(text="車種を選択")
        app.run_next_action()
        app.choose_vehicles_dialog.assert_called_once_with()

    def test_compact_cube_tobj_is_repaired_for_blender_preview(self):
        path = self.write("vehicle/material/environment/cube.tobj",
                          "map cube\n /material/environment/cube.dds\naddr\n clamp_to_edge\n")
        self.assertEqual(repair_preview_tobjs(self.root), 1)
        lines = path.read_text(encoding="ascii").splitlines()
        self.assertEqual(lines[1:7], [" /material/environment/cube.dds"] * 6)
        self.assertEqual(repair_preview_tobjs(self.root), 0)

    def test_virtual_files_checks_cancellation_while_resolving_mounts(self):
        first = self.root / "mount-one"
        second = self.root / "mount-two"
        first.mkdir()
        second.mkdir()
        checks = []

        def cancel_on_second_mount():
            checks.append(None)
            if len(checks) == 3:
                raise InterruptedError("synthetic cancel")

        with self.assertRaisesRegex(InterruptedError, "synthetic cancel"):
            VirtualFiles([first, second], cancel_on_second_mount)
        self.assertEqual(len(checks), 3)

    def test_runner_cancel_signals_cooperative_child_and_reports_cancelled(self):
        runner = Runner(self.root / "cancel-cooperative")
        ready = self.root / "cooperative.ready"
        script = "\n".join((
            "from pathlib import Path",
            "import sys, time",
            "ready, marker = map(Path, sys.argv[1:3])",
            "ready.write_text('ready')",
            "deadline = time.time() + 10",
            "while not marker.exists() and time.time() < deadline:",
            "    time.sleep(.02)",
            "print('cancel acknowledged', flush=True)",
        ))

        def cancel_after_child_starts():
            deadline = time.monotonic() + 10
            while not ready.is_file() and time.monotonic() < deadline:
                time.sleep(0.01)
            runner.cancel.set()

        canceller = threading.Thread(target=cancel_after_child_starts, daemon=True)
        canceller.start()
        try:
            with self.assertRaisesRegex(InterruptedError, "処理を中止"):
                runner.run([sys.executable, "-c", script, str(ready), str(runner.cancel_file)], timeout=10)
        finally:
            canceller.join(timeout=1)
        self.assertTrue(ready.is_file())
        self.assertTrue(runner.cancel_file.is_file())

    def test_runner_force_terminates_unresponsive_child_with_bounded_wait(self):
        runner = Runner(self.root / "cancel-unresponsive")
        runner.CANCEL_GRACE_SECONDS = 0.2
        ready = self.root / "child.pid"
        script = (
            "from pathlib import Path; import os, sys, time; "
            "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
        )
        def cancel_after_child_starts():
            deadline = time.monotonic() + 10
            while not ready.is_file() and time.monotonic() < deadline:
                time.sleep(0.01)
            runner.cancel.set()

        canceller = threading.Thread(target=cancel_after_child_starts, daemon=True)
        canceller.start()
        try:
            with self.assertRaisesRegex(InterruptedError, "処理を中止"):
                runner.run([sys.executable, "-c", script, str(ready)], timeout=10)
        finally:
            canceller.join(timeout=1)
        self.assertTrue(ready.is_file())
        child_pid = int(ready.read_text(encoding="utf-8"))
        with self.assertRaises(OSError):
            os.kill(child_pid, 0)

    def test_conversion_failure_never_publishes_zip(self):
        project, record = self.project_and_vehicle()
        with patch("passenger.build.conversion_workspace", side_effect=JobError("converter failed")):
            with self.assertRaisesRegex(JobError, "converter failed"):
                build_project(project, [record], {"conversion_tools": "unused"}, Runner(self.root / "job"))
        self.assertEqual(list(self.root.rglob("*.zip")), [])
        report = json.loads((self.root / "job/build_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["state"], "failed")

    def test_archive_dependency_closure_and_interior_restriction(self):
        project, record = self.project_and_vehicle()
        base = self.root / "base"
        self.write("base/vehicle/person.pmd", "\0/automat/person.mat\0")
        self.write("base/vehicle/person.pmg", "fixture geometry")
        self.write("base/automat/person.mat", 'material : "eut2.dif" { texture[0]: "/texture/person.tobj" }')
        self.write("base/texture/person.tobj", "\0/texture/person.dds\0")
        models = {"interior": "/vehicle/person.pmd", "exterior": "/vehicle/person.pmd"}
        definition = write_definition(base, project, record, models)
        self.assertIn('suitable_for[]: "basic.test.truck.interior"', (base / definition).read_text(encoding="utf-8"))
        output = self.root / "final.zip"
        with self.assertRaises(JobError):
            pack_converted(base, output, list(models.values()))
        self.assertFalse(output.exists())
        self.write("base/texture/person.dds", "fixture texture")
        report = pack_converted(base, output, list(models.values()))
        self.assertEqual(report["missing"], [])
        with zipfile.ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn(definition, archive.namelist())
        with self.assertRaises(JobError):
            pack_converted(base, output, list(models.values()))


if __name__ == "__main__":
    unittest.main()
