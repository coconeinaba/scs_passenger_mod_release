from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from passenger.archives import ZipLimits, extract_checked
from passenger.catalog import source_roots


class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.cwd() / "work")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def archive(self, entries):
        path = self.root / "source.scs"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in entries:
                z.writestr(name, data)
        return path

    def source(self, id="fixture"):
        return [{"game": "ETS2", "path": str(self.root / "source.scs"), "id": id}]

    def test_settings_identifier_cannot_delete_outside_cache(self):
        self.archive([("def/vehicle/truck/a/test.txt", "new")])
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("preserve")
        for id in ("../outside", str(outside), "CON", "a/b", "a\\b", "..", "x " , "a"*65):
            with self.subTest(id=id), self.assertRaises(ValueError):
                source_roots(self.source(id), "ETS2", self.root / "cache")
            self.assertEqual((outside / "keep.txt").read_text(), "preserve")
            with self.subTest(folder_id=id), self.assertRaises(ValueError):
                source_roots([{"game": "ETS2", "path": str(outside), "id": id}], "ETS2", self.root / "cache")
        self.assertFalse((self.root / "cache").exists())

    def test_all_names_checked_before_writing_including_windows_names(self):
        for name in ("../bad", "/bad", "C:/bad", "a/../../bad", "a\\..\\bad", "NUL.txt", "a./bad", "a:b", "a//b"):
            with self.subTest(name=name):
                archive = self.archive([("good.txt", "good"), (name, "bad")])
                with self.assertRaises(ValueError):
                    extract_checked(archive, self.root / "out")
                self.assertFalse((self.root / "out").exists())

    def test_case_duplicate_and_links_rejected(self):
        archive = self.archive([("A.txt", "a"), ("a.txt", "b")])
        with self.assertRaises(ValueError):
            extract_checked(archive, self.root / "out")
        with zipfile.ZipFile(archive, "w") as z:
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "../outside")
        with self.assertRaises(ValueError):
            extract_checked(archive, self.root / "out")
        self.assertFalse((self.root / "out").exists())

    def test_count_single_total_ratio_and_disk_limits(self):
        archive = self.archive([("one", "x"*60), ("two", "y"*60)])
        for limits in (ZipLimits(files=1), ZipLimits(member_bytes=59),
                       ZipLimits(total_bytes=119), ZipLimits(ratio=1)):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                extract_checked(archive, self.root / "out", limits=limits)
            self.assertFalse((self.root / "out").exists())
        with patch("passenger.archives.shutil.disk_usage", return_value=type("Disk", (), {"free":120})()):
            with self.assertRaises(ValueError):
                extract_checked(archive, self.root / "out", limits=ZipLimits(reserve_bytes=1))
        self.assertFalse((self.root / "out").exists())

    def test_success_and_failed_update_keep_previous_cache_and_source(self):
        archive = self.archive([("def/vehicle/truck/a/test.txt", "old")])
        cache = self.root / "cache"
        rows = source_roots(self.source(), "ETS2", cache)
        self.assertEqual(len(rows), 1)
        before = (cache / "fixture/.source.json").read_bytes()
        self.archive([("../escape", "bad")])
        original = archive.read_bytes()
        with self.assertRaises(ValueError):
            source_roots(self.source(), "ETS2", cache)
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual((cache / "fixture/def/vehicle/truck/a/test.txt").read_text(), "old")
        self.assertEqual((cache / "fixture/.source.json").read_bytes(), before)
        self.assertEqual([p.name for p in cache.iterdir()], ["fixture"])
        self.archive([("def/vehicle/truck/a/test.txt", "new version")])
        source_roots(self.source(), "ETS2", cache)
        self.assertEqual((cache / "fixture/def/vehicle/truck/a/test.txt").read_text(), "new version")

    def test_cancel_during_stream_preserves_previous_and_cleans_stage(self):
        cache = self.root / "cache"
        self.archive([("def/vehicle/truck/a/test.txt", "old")])
        source_roots(self.source(), "ETS2", cache)
        self.archive([("large.bin", "hello"), ("def/vehicle/truck/a/test.txt", "new")])
        check = lambda: bool(list(cache.glob(".extract_*/incoming/large.bin")))
        with self.assertRaises(InterruptedError):
            source_roots(self.source(), "ETS2", cache, cancelled=check)
        self.assertEqual((cache / "fixture/def/vehicle/truck/a/test.txt").read_text(), "old")
        self.assertEqual([p.name for p in cache.iterdir()], ["fixture"])

    def test_replace_failure_restores_previous(self):
        cache = self.root / "cache"
        self.archive([("def/vehicle/truck/a/test.txt", "old")])
        source_roots(self.source(), "ETS2", cache)
        self.archive([("def/vehicle/truck/a/test.txt", "new version")])
        rename = Path.rename
        def fail(path, target):
            if path.name == "incoming":
                raise OSError("simulated replacement failure")
            return rename(path, target)
        with patch.object(Path, "rename", fail), self.assertRaises(ValueError):
            source_roots(self.source(), "ETS2", cache)
        self.assertEqual((cache / "fixture/def/vehicle/truck/a/test.txt").read_text(), "old")

    def test_corrupted_crc_preserves_cache(self):
        cache = self.root / "cache"
        archive = self.archive([("def/vehicle/truck/a/test.txt", "old")])
        source_roots(self.source(), "ETS2", cache)
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as z:
            z.writestr("def/vehicle/truck/a/test.txt", "changed payload")
        data = archive.read_bytes().replace(b"changed payload", b"Changed payload", 1)
        archive.write_bytes(data)
        with self.assertRaises(ValueError):
            source_roots(self.source(), "ETS2", cache)
        self.assertEqual(archive.read_bytes(), data)
        self.assertEqual((cache / "fixture/def/vehicle/truck/a/test.txt").read_text(), "old")
        self.assertEqual([p.name for p in cache.iterdir()], ["fixture"])

    def test_existing_link_cannot_redirect_cache(self):
        self.archive([("def/vehicle/truck/a/test.txt", "new")])
        cache = self.root / "cache"
        cache.mkdir()
        target = cache / "fixture"
        target.mkdir()
        with patch("passenger.catalog.is_link", return_value=True), self.assertRaises(ValueError):
            source_roots(self.source(), "ETS2", cache)
        self.assertEqual(list(target.iterdir()), [])
