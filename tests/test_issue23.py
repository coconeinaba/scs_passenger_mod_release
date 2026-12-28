"""Issue #23：タイミングと書込境界を固定した回帰試験。実ゲーム不要。"""
import hashlib
import errno
import copy
import os
import shutil
import importlib.util
from contextlib import contextmanager
import json
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from app import App
from passenger import build, storage
from passenger.jobs import Runner, JobError
from passenger.game_data import definitions_for
from passenger.setup_ui import SetupWizard


class Issue23(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def application(self):
        app = App.__new__(App)
        app.events = queue.Queue()
        app.runner = Mock(folder=self.root)
        app.worker = Mock()
        app.job_label = "環境確認"
        app.last_folder = self.root
        for attr in ("status", "progress", "cancel_button", "set_buttons_state", "update_workflow",
                     "read_arm_result", "log", "archive_failed_job", "show_failure", "remove_job_folder"):
            setattr(app, attr, Mock())
        app.pending_arm_result = None
        app.pending_arm_refresh = False
        return app

    def test_terminal_arrives_during_liveness_check(self):
        for kind in ("done", "failed", "cancelled"):
            with self.subTest(kind=kind):
                app = self.application()
                callback = Mock()
                next_runner = Mock()
                def start_next(_):
                    app.runner = next_runner
                    app.worker = Mock()
                    app.worker.is_alive.return_value = True
                    app.job_label = "次のジョブ"
                callback.side_effect = start_next
                value = (callback, 42) if kind == "done" else ("環境確認", "結果", self.root)
                def dies():
                    app.events.put((kind, value))
                    return False
                app.worker.is_alive.side_effect = dies
                app._poll()
                app._poll()
                self.assertTrue(app.events.empty())
                if kind == "done":
                    callback.assert_called_once_with(42)
                    self.assertIs(app.runner, next_runner)
                    app.show_failure.assert_not_called()
                else:
                    self.assertIsNone(app.runner)
                    app.archive_failed_job.assert_called_once_with(self.root)
                    self.assertEqual(app.show_failure.call_count, int(kind == "failed"))

    def wizard(self):
        wizard = SetupWizard.__new__(SetupWizard)
        wizard.app = Mock(runner=None)
        wizard.window = Mock()
        wizard.step = 2
        wizard.move = Mock()
        wizard.settings = {"ets2_game": "old1", "ats_game": "old2",
                           "ets2_defs": "defs1", "ats_defs": "defs2", "other": 42}
        wizard.games = {g: Mock() for g in ("ETS2", "ATS")}
        wizard.use = {g: Mock() for g in wizard.games}
        for g in wizard.games:
            wizard.use[g].get.return_value = True
            wizard.games[g].get.return_value = str(self.root / g)
        for g in wizard.games:
            folder = self.root / g
            folder.mkdir(exist_ok=True)
            (folder / "base.scs").touch()
            (folder / "def.scs").touch()
        return wizard

    def test_checked_blank_is_rejected_without_partial_update(self):
        for blank in ("", "  \t"):
            with self.subTest(blank=blank):
                wizard = self.wizard()
                original = dict(wizard.settings)
                wizard.games["ATS"].get.return_value = blank
                with patch("passenger.setup_ui.messagebox.showerror") as error:
                    wizard.advance()
                error.assert_called_once()
                wizard.move.assert_not_called()
                self.assertEqual(wizard.settings, original)

    def test_unchecked_game_clears_only_wizard_defs(self):
        wizard = self.wizard()
        manual = self.root / "manual"
        (manual / "def/vehicle/truck").mkdir(parents=True)
        wizard.settings["ats_defs"] = str(manual)
        wizard.use["ATS"].get.return_value = False
        wizard.advance()
        wizard.move.assert_called_once()
        self.assertEqual(wizard.settings["ats_game"], "")
        self.assertEqual(wizard.settings["ats_defs"], "")
        self.assertIsNone(definitions_for("ATS", wizard.settings, Mock()))
        self.assertEqual(definitions_for("ATS", {"ats_defs": str(manual)}, Mock()), manual)

    def test_selection_retry_back_and_completion_save(self):
        wizard = self.wizard()
        original = dict(wizard.settings)
        wizard.games["ATS"].get.return_value = str(self.root / "missing")
        with patch("passenger.setup_ui.messagebox.showerror") as error:
            wizard.advance()
        error.assert_called_once()
        self.assertEqual(wizard.settings, original)
        wizard.games["ATS"].get.return_value = str(self.root / "ATS")
        wizard.advance()
        self.assertEqual(wizard.settings["ats_game"], str(self.root / "ATS"))
        wizard.step = 3
        wizard.draw = Mock()
        wizard.go_back()
        self.assertEqual(wizard.step, 2)
        wizard.use["ATS"].get.return_value = False
        wizard.advance()
        self.assertEqual(wizard.settings["ats_defs"], "")
        wizard.step = 3
        wizard.settings["converter_pix"] = "fixture"
        wizard.advance()
        operation, done = wizard.app.start.call_args.args[1:]
        with patch("passenger.setup_ui.prepare_game", return_value=self.root / "new_def") as prepare:
            done(operation(Mock()))
        prepare.assert_called_once()
        self.assertEqual(prepare.call_args.args[0], "ETS2")
        self.assertEqual(wizard.settings["ets2_defs"], str(self.root / "new_def"))
        wizard.step = 4
        wizard.app.settings = {"keep": "value", "ats_defs": "old"}
        wizard.app.startup_check_pending = True
        wizard.close = Mock()
        wizard.advance()
        done = wizard.app.start.call_args.args[2]
        with patch("passenger.setup_ui.save_settings", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                done(None)
        self.assertEqual(wizard.app.settings, {"keep": "value", "ats_defs": "old"})
        wizard.close.assert_not_called()
        with patch("passenger.setup_ui.save_settings") as save:
            done(None)
        self.assertEqual(save.call_args.args[0], wizard.app.settings)
        self.assertEqual(wizard.app.settings["ats_defs"], "")
        self.assertTrue(wizard.app.settings["setup_complete"])
        self.assertEqual(wizard.app.settings["keep"], "value")

    def test_none_selected(self):
        wizard = self.wizard()
        for enabled in wizard.use.values():
            enabled.get.return_value = False
        original = dict(wizard.settings)
        with patch("passenger.setup_ui.messagebox.showerror") as error:
            wizard.advance()
        error.assert_called_once()
        self.assertEqual(wizard.settings, original)

    def fixture(self):
        stage = self.root / "job"
        stage.mkdir(exist_ok=True)
        source = stage / "test.zip"
        source.write_bytes(b"x" * (2 * 1024**2 + 17))
        (stage / "project.json").write_text("{}")
        report = {"state": "converted", "games": {"ETS2": {"zip": str(source),
                  "zip_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}}
        return stage, report

    def test_publish_checks_cancel_during_copy(self):
        stage, report = self.fixture()
        output = self.root / "output"
        count = 0
        def check():
            nonlocal count
            count += 1
            if count == 5:
                raise InterruptedError("cancel")
        with self.assertRaises(InterruptedError):
            storage.publish_build(stage, output, report, check_cancel=check)
        self.assertFalse((output / stage.name).exists())
        self.assertEqual(list(output.iterdir()), [])
        self.assertEqual(report["games"]["ETS2"]["zip"], str(stage / "test.zip"))

    def test_zip_checks_cancel_and_preserves_foreign_partial(self):
        base = self.root / "base"
        base.mkdir()
        (base / "file.dds").write_bytes(b"x" * (2 * 1024**2 + 17))
        archive = self.root / "test.zip"
        partial = archive.with_suffix(".zip.partial")
        partial.write_bytes(b"foreign")
        with self.assertRaises(FileExistsError):
            build.pack_converted(base, archive, [])
        self.assertEqual(partial.read_bytes(), b"foreign")
        self.assertFalse(archive.exists())

    def test_zip_cancel_in_compress_and_crc(self):
        base = self.root / "base"
        base.mkdir()
        (base / "large.dds").write_bytes(b"z" * (3 * 1024**2 + 17))
        original_open = zipfile.ZipFile.open
        for target_mode in ("w", "r"):
            with self.subTest(mode=target_mode):
                state = {"mode": "", "calls": 0}
                archive = self.root / (target_mode + ".zip")
                def observe(instance, name, mode="r", *args, **kwargs):
                    state["mode"] = mode
                    return original_open(instance, name, mode, *args, **kwargs)
                def check():
                    if state["mode"] == target_mode:
                        state["calls"] += 1
                        if state["calls"] == 3:
                            raise InterruptedError("cancel")
                with patch.object(zipfile.ZipFile, "open", observe):
                    with self.assertRaises(InterruptedError):
                        build.pack_converted(base, archive, [], check)
                self.assertEqual(state["calls"], 3)
                self.assertFalse(archive.exists())
                self.assertFalse(archive.with_suffix(".zip.partial").exists())
        archive = self.root / "normal.zip"
        self.assertEqual(build.pack_converted(base, archive, [])["files"], 1)
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.read("large.dds"), (base / "large.dds").read_bytes())

    def test_crc_failure_never_creates_final_zip(self):
        base = self.root / "base"
        base.mkdir()
        (base / "large.dds").write_bytes(b"z" * 100)
        archive = self.root / "test.zip"
        original_open = zipfile.ZipFile.open
        def corrupt(instance, name, mode="r", *args, **kwargs):
            if mode == "r":
                raise zipfile.BadZipFile("bad CRC")
            return original_open(instance, name, mode, *args, **kwargs)
        with patch.object(zipfile.ZipFile, "open", corrupt):
            with self.assertRaisesRegex(JobError, "整合性"):
                build.pack_converted(base, archive, [])
        self.assertFalse(archive.exists())
        self.assertFalse(archive.with_suffix(".zip.partial").exists())

    def test_copy_new_missing_source_and_write_failure_preserve_existing(self):
        stage, _ = self.fixture()
        dest = self.root / "dest"
        with self.assertRaises(FileNotFoundError):
            storage.copy_new(stage / "absent", dest)
        self.assertFalse(dest.exists())
        with patch("passenger.storage.os.fsync", side_effect=OSError(errno.ENOSPC, "disk full")):
            with self.assertRaises(OSError):
                storage.copy_new(stage / "test.zip", dest)
        self.assertFalse(dest.exists())
        dest.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            storage.copy_new(stage / "test.zip", dest)
        self.assertEqual(dest.read_bytes(), b"original")

    def test_publication_names_and_report_last(self):
        stage, report = self.fixture()
        output = self.root / "output"
        destination = output / stage.name
        second = stage / "ats.zip"
        second.write_bytes(b"ats" * 100)
        report["games"]["ATS"] = {"zip": str(second), "zip_sha256": hashlib.sha256(second.read_bytes()).hexdigest()}
        allowed = {destination, destination / "test.zip", destination / "ats.zip",
                   destination / "project.json", destination / "build_report.json"}
        created = []
        original_open, original_mkdir = Path.open, os.mkdir

        def observe_mkdir(path, *args, **kwargs):
            path = Path(path)
            if path.is_relative_to(output) and path != output:
                self.assertIn(path, allowed)
                created.append(path)
            return original_mkdir(path, *args, **kwargs)

        def observe_open(path, mode="r", *args, **kwargs):
            if path.is_relative_to(output) and any(c in mode for c in "wax+"):
                self.assertIn(path, allowed)
                self.assertEqual(mode, "xb")
                if path.name == "build_report.json":
                    # 結果レポートへの最初の書込み前に全成果物が揃い、照合済み。
                    for name in ("test.zip", "ats.zip", "project.json"):
                        self.assertEqual((destination / name).read_bytes(), (stage / name).read_bytes())
                    self.assertTrue((stage / "published_report.json").is_file())
                created.append(path)
            return original_open(path, mode, *args, **kwargs)
        with patch.object(os, "mkdir", observe_mkdir), patch.object(Path, "open", observe_open):
            final = storage.publish_build(stage, output, report)
        self.assertEqual(final, destination)
        self.assertEqual(created, [destination, destination / "test.zip", destination / "ats.zip",
                                   destination / "project.json", destination / "build_report.json"])
        self.assertEqual(set(destination.iterdir()), allowed - {destination})
        saved = json.loads((destination / "build_report.json").read_text())
        self.assertEqual(saved, report)

    def two_game_fixture(self):
        stage, report = self.fixture()
        source = stage / "ats.zip"
        source.write_bytes(b"ats" * 100)
        report["games"]["ATS"] = {"zip": str(source), "zip_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        return stage, report

    @contextmanager
    def no_external_temp(self, output, destination):
        allowed = {output, destination, *(destination / name for name in
                   ("test.zip", "ats.zip", "project.json", "build_report.json"))}
        original_open, original_mkdir = Path.open, os.mkdir

        def mkdir(path, *args, **kwargs):
            path = Path(path)
            if path.is_relative_to(output):
                self.assertIn(path, allowed)
            return original_mkdir(path, *args, **kwargs)

        def opened(path, mode="r", *args, **kwargs):
            if path.is_relative_to(output) and any(c in mode for c in "wax+"):
                self.assertIn(path, allowed)
                self.assertEqual(mode, "xb")
            return original_open(path, mode, *args, **kwargs)

        with patch.object(os, "mkdir", mkdir), patch.object(Path, "open", opened):
            yield

    def test_publish_all_checkpoints_cancel_without_final_folder(self):
        stage, report = self.two_game_fixture()
        output = self.root / "output"
        destination = output / stage.name
        output.mkdir()
        unrelated = output / "keep.txt"
        unrelated.write_bytes(b"existing")
        checks = []
        original = copy.deepcopy(report)
        with self.no_external_temp(output, destination):
            finished = storage.publish_build(stage, output, report, lambda: checks.append(1))
        self.assertEqual((finished / "test.zip").read_bytes(), (stage / "test.zip").read_bytes())
        published = json.loads((finished / "build_report.json").read_text())
        self.assertEqual(published["games"]["ETS2"]["zip"], str(finished / "test.zip"))
        shutil.rmtree(finished)
        self.assertGreater(len(checks), 15)
        print("publish checkpoints:", len(checks))
        for index in range(1, len(checks) + 1):
            with self.subTest(index=index):
                count = 0
                report = copy.deepcopy(original)
                def check():
                    nonlocal count
                    count += 1
                    if count == index:
                        raise InterruptedError("cancel")
                with self.no_external_temp(output, destination):
                    with self.assertRaises(InterruptedError):
                        storage.publish_build(stage, output, report, check)
                self.assertEqual(list(output.iterdir()), [unrelated])
                self.assertEqual(unrelated.read_bytes(), b"existing")
                self.assertEqual(report, original)

    def test_publish_collision_during_copy_and_sha_mismatch(self):
        stage, report = self.two_game_fixture()
        output = self.root / "output"
        output.mkdir()
        destination = output / stage.name
        destination.mkdir()
        (destination / "keep").write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            storage.publish_build(stage, output, report)
        self.assertEqual((destination / "keep").read_bytes(), b"original")
        (destination / "keep").unlink()
        destination.rmdir()

        # 全4種類の完成名に後発競合。他者の同名ファイルは一バイトも変更しない。
        original_copy = storage.copy_new
        for name in ("test.zip", "ats.zip", "project.json", "build_report.json"):
            with self.subTest(name=name):
                foreign = destination / name
                def copy_and_collide(source, target, *args, **kwargs):
                    if Path(target) == foreign:
                        with foreign.open("xb") as stream:
                            stream.write(b"late")
                    return original_copy(source, target, *args, **kwargs)
                with self.no_external_temp(output, destination):
                    with patch("passenger.storage.copy_new", side_effect=copy_and_collide):
                        with self.assertRaises(FileExistsError):
                            storage.publish_build(stage, output, report)
                self.assertEqual(list(output.iterdir()), [destination])
                self.assertEqual(list(destination.iterdir()), [foreign])
                self.assertEqual(foreign.read_bytes(), b"late")
                foreign.unlink()
                destination.rmdir()

        report["games"]["ETS2"]["zip_sha256"] = "incorrect"
        with self.no_external_temp(output, destination):
            with self.assertRaisesRegex(OSError, "照合"):
                storage.publish_build(stage, output, report)
        self.assertEqual(list(output.iterdir()), [])

    def test_publish_write_failure_and_late_cancel(self):
        stage, report = self.two_game_fixture()
        output = self.root / "output"
        destination = output / stage.name
        original_copy = storage.copy_new
        original = copy.deepcopy(report)
        # 全4成果物それぞれで実データ書込み後のfsyncにエラーを注入。
        for name in ("test.zip", "ats.zip", "project.json", "build_report.json"):
            with self.subTest(name=name):
                def copy_and_fail(source, target, *args, **kwargs):
                    if Path(target).name == name:
                        with patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "disk full")):
                            return original_copy(source, target, *args, **kwargs)
                    return original_copy(source, target, *args, **kwargs)
                with self.no_external_temp(output, destination):
                    with patch("passenger.storage.copy_new", side_effect=copy_and_fail):
                        with self.assertRaises(OSError):
                            storage.publish_build(stage, output, report)
                self.assertEqual(list(output.iterdir()), [])
                self.assertEqual(report, original)
        # 内部のレポート生成で書込失敗した場合も、外部にレポートを残さない。
        with self.no_external_temp(output, destination):
            with patch("passenger.storage.atomic_json", side_effect=OSError(errno.ENOSPC, "disk full")):
                with self.assertRaises(OSError):
                    storage.publish_build(stage, output, report)
        self.assertEqual(list(output.iterdir()), [])
        runner = Runner(self.root / "runner")
        class LateCancelReport(dict):
            def update(self, *args, **kwargs):
                super().update(*args, **kwargs)
                if self is final_report:
                    # 最終中止確認を抜け、正常完了確定後に来た中止。
                    runner.cancel.set()
        final_report = LateCancelReport(report)
        with self.no_external_temp(output, destination):
            final = storage.publish_build(stage, output, final_report, runner.check_cancel)
        self.assertTrue(runner.cancel.is_set())
        self.assertTrue((final / "build_report.json").is_file())
        self.assertEqual(json.loads((final / "build_report.json").read_text()), final_report)

    def test_publish_partial_write_and_json_integrity(self):
        stage, report = self.two_game_fixture()
        output = self.root / "output"
        destination = output / stage.name
        original_open = Path.open
        original_copy = storage.copy_new
        original = copy.deepcopy(report)
        class PartialWriter:
            def __init__(self, stream):
                self.stream = stream
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def fileno(self):
                return self.stream.fileno()
            def write(self, data):
                self.stream.write(data[:1])
                raise OSError(errno.ENOSPC, "partial write")
        for name in ("test.zip", "ats.zip", "project.json", "build_report.json"):
            with self.subTest(operation="write", name=name):
                def opened(path, mode="r", *args, **kwargs):
                    result = original_open(path, mode, *args, **kwargs)
                    if path == destination / name and mode == "xb":
                        return PartialWriter(result)
                    return result
                # 監査ラッパーの内側で実書込にエラーを注入。
                with patch.object(Path, "open", opened):
                    with self.no_external_temp(output, destination):
                        with self.assertRaises(OSError):
                            storage.publish_build(stage, output, report)
                self.assertEqual(list(output.iterdir()), [])
                self.assertEqual(report, original)
        for name in ("project.json", "build_report.json"):
            with self.subTest(operation="integrity", name=name):
                def tamper(source, target, *args, **kwargs):
                    result = original_copy(source, target, *args, **kwargs)
                    if result.name == name:
                        with original_open(result, "r+b") as stream:
                            stream.write(b"!")
                    return result
                with self.no_external_temp(output, destination):
                    with patch("passenger.storage.copy_new", side_effect=tamper):
                        with self.assertRaisesRegex(OSError, "照合"):
                            storage.publish_build(stage, output, report)
                self.assertEqual(list(output.iterdir()), [])
                self.assertEqual(report, original)

    def test_publish_preserves_unrelated_and_replaced_entry_on_rollback(self):
        stage, report = self.two_game_fixture()
        output = self.root / "output"
        destination = output / stage.name
        original_copy = storage.copy_new
        original = copy.deepcopy(report)
        # 他者が先のファイルを別inodeへ置換し、未知のファイルも追加。
        replacement = self.root / "replacement"
        replacement.write_bytes(b"replacement")
        def copy_and_replace(source, target, *args, **kwargs):
            if Path(target).name == "ats.zip":
                (destination / "test.zip").unlink()
                replacement.rename(destination / "test.zip")
                (destination / "unrelated").write_bytes(b"foreign")
                raise InterruptedError("cancel")
            return original_copy(source, target, *args, **kwargs)
        with patch("passenger.storage.copy_new", side_effect=copy_and_replace):
            with self.assertRaises(InterruptedError):
                storage.publish_build(stage, output, report)
        self.assertEqual({p.name for p in destination.iterdir()}, {"unrelated", "test.zip"})
        self.assertEqual((destination / "test.zip").read_bytes(), b"replacement")
        self.assertEqual((destination / "unrelated").read_bytes(), b"foreign")
        self.assertEqual(report, original)

    def test_app_build_passes_cancel_from_conversion_to_publish(self):
        app = self.application()
        app.gather = Mock()
        app.workflow_issues = Mock(return_value=[])
        app.project = {}
        app.records = {}
        app.settings = {"output": str(self.root / "output")}
        stage, report = self.fixture()
        runner = Runner(stage)
        def start(_label, operation, _callback):
            with self.assertRaises(InterruptedError):
                operation(runner)
        app.start = start
        def converted(*args):
            runner.cancel.set()
            return report
        with patch("app.snapshot", return_value={}), patch("app.build_project", side_effect=converted):
            app.build()
        self.assertFalse((self.root / "output" / stage.name).exists())
        self.assertEqual(json.loads((stage / "build_report.json").read_text())["state"], "cancelled")

    def test_pdf_pin_check(self):
        spec = importlib.util.spec_from_file_location("manual_issue23", Path(__file__).resolve().parents[1] / "packaging/build_manual.py")
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except ModuleNotFoundError as exc:
            self.skipTest("PDF開発用依存が未導入: " + str(exc))
        expected = {"reportlab": "4.4.9", "Pillow": "11.3.0"}
        with patch.object(module, "version", side_effect=lambda name: expected[name]):
            self.assertEqual(module.verify_pdf_dependencies(), expected)
        for name in expected:
            mismatch = {**expected, name: "999"}
            with patch.object(module, "version", side_effect=lambda key: mismatch[key]):
                with self.assertRaisesRegex(RuntimeError, name):
                    module.verify_pdf_dependencies()



if __name__ == "__main__":
    unittest.main()
