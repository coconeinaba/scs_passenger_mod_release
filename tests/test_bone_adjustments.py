"""Compatibility of bone-only projects and safe removal of mesh corrections."""
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from passenger import state, storage


class BoneAdjustmentTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=Path.cwd() / "work")
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def test_blender_roundoff_preserves_values_order_and_equivalent_rotation(self):
        saved = [{"bone": "skirt", "x": 12.0, "y": 30.0, "z": -7.0,
                  "translation": {"x": 0.02, "y": -0.03, "z": 0.01}},
                 {"bone": "hair", "x": 180.0, "y": 0.0, "z": 0.0}]
        incoming = copy.deepcopy(saved)
        incoming[0]["x"] += 0.000041
        incoming[0]["translation"]["y"] += 0.00000004
        incoming[1]["x"] = -180.0
        incoming.reverse()
        self.assertEqual(state.preserve_bone_roundoff(saved, incoming), saved)
        self.assertEqual(saved[0]["x"], 12.0)

    def test_real_bone_edits_and_registrations_are_not_roundoff(self):
        saved = [{"bone": "skirt", "x": 0.0, "y": 0.0, "z": 0.0}]
        for change in ("rotation", "combined-rotation", "translation", "registration", "deletion"):
            with self.subTest(change=change):
                incoming = copy.deepcopy(saved)
                if change == "rotation":
                    incoming[0]["y"] = math.degrees(state.BONE_ROTATION_EPSILON * 1.1)
                elif change == "combined-rotation":
                    incoming[0]["x"] = incoming[0]["z"] = math.degrees(state.BONE_ROTATION_EPSILON * 0.8)
                elif change == "translation":
                    incoming[0]["translation"] = {"x": state.BONE_TRANSLATION_EPSILON * 1.1, "y": 0.0, "z": 0.0}
                elif change == "registration":
                    incoming.append({"bone": "hair", "x": 0.0, "y": 0.0, "z": 0.0})
                else:
                    incoming.clear()
                self.assertEqual(state.preserve_bone_roundoff(saved, incoming), incoming)
                self.assertNotEqual(incoming, saved)

    def test_roundoff_does_not_hide_invalid_angles(self):
        saved = [{"bone": "skirt", "x": 0.0, "y": 0.0, "z": 0.0}]
        for angle in (360.0, float("inf"), float("nan")):
            project = state.new_project()
            incoming = [{**saved[0], "x": angle}]
            project["bone_adjustments"] = state.preserve_bone_roundoff(saved, incoming)
            with self.assertRaises(ValueError):
                state.validate_project(project, require_model=False)

    def test_legacy_clothing_removed_only_from_affected_side_and_source_preserved(self):
        project = state.new_project()
        project["schema_version"] = 11
        project["bone_adjustments"] = [{"bone": "skirt", "x": 12, "y": 0, "z": -4}]
        project["hidden_bone_groups"] = ["hat"]
        project["placements"] = {
            "affected": {"confirmed": True, "review_signature": "old", "up": 5,
                         "clothing_correction": {"old": "vertex deltas"}},
            "other": {"confirmed": True, "review_signature": "keep", "up": 3}}
        path = self.root / "old.json"
        path.write_text(json.dumps(project), encoding="utf-8")
        original = path.read_bytes()
        loaded = state.load_project(path)
        self.assertEqual(loaded["schema_version"], 13)
        self.assertEqual(loaded["bone_adjustments"], project["bone_adjustments"])
        self.assertEqual(loaded["hidden_bone_groups"], ["hat"])
        self.assertFalse(loaded["placements"]["affected"]["confirmed"])
        self.assertNotIn("review_signature", loaded["placements"]["affected"])
        self.assertNotIn("clothing_correction", loaded["placements"]["affected"])
        self.assertEqual(loaded["placements"]["affected"]["up"], 5)
        self.assertEqual(loaded["placements"]["other"], project["placements"]["other"])
        self.assertEqual(loaded["_migration_warning"], state.LEGACY_CLOTHING_WARNING)
        self.assertEqual(path.read_bytes(), original)

    def test_all_old_formats_and_zero_translation_preserve_angles(self):
        path = self.root / "legacy.json"
        angles = {"bone": "hair", "x": 15.0, "y": -10.0, "z": 2.0}
        for version in range(1, 13):
            project = state.new_project()
            project.update(schema_version=version, bone_adjustments=[copy.deepcopy(angles)])
            path.write_text(json.dumps(project), encoding="utf-8")
            loaded = state.load_project(path)
            self.assertEqual(loaded["bone_adjustments"], [angles])
            self.assertEqual(loaded["bone_adjustment_mode"], state.BONE_ADJUSTMENT_LEGACY)
        self.assertEqual(state.normalized_bone_adjustment({**angles, "translation": {"x": 0}}), angles)
        project["clothing_correction"] = {"old": True}
        project["placements"] = {"side": {"confirmed": True, "review_signature": "old"}}
        path.write_text(json.dumps(project), encoding="utf-8")
        loaded = state.load_project(path)
        self.assertNotIn("clothing_correction", loaded)
        self.assertFalse(loaded["placements"]["side"]["confirmed"])

    def test_translation_validated_and_changes_review(self):
        project = state.new_project()
        model = self.root / "fixture.vrm"
        model.write_bytes(b"fixture")
        project["model"] = str(model)
        project["bone_adjustments"] = [{"bone": "skirt", "x": 0, "y": 0, "z": 0}]
        before = state.review_signature(project, "side")
        project["bone_adjustments"][0]["translation"] = {"x": .01, "y": 0, "z": 0}
        state.validate_project(project)
        self.assertNotEqual(before, state.review_signature(project, "side"))
        for translation in ({"x": float("nan")}, {"y": float("inf")}, [1, 2, 3]):
            project["bone_adjustments"][0]["translation"] = translation
            with self.assertRaises(ValueError):
                state.validate_project(project)

    def test_previous_generation_keeps_raw_old_correction(self):
        with patch.object(storage, "PROJECTS", self.root / "projects"), \
             patch.object(storage, "BACKUPS", self.root / "backups"):
            old = state.new_project()
            old["schema_version"] = 11
            old["placements"] = {"side": {"clothing_correction": {"preserve": True}}}
            path = storage.save_project(old)
            loaded = state.load_project(path)
            loaded.pop("_migration_warning", None)
            storage.save_project(loaded)
            backup = json.loads((self.root / "backups/previous_project.json").read_text())
            self.assertEqual(backup, old)
            self.assertEqual(len(list((self.root / "backups").iterdir())), 1)

    def test_schema13_preserves_explicit_mode_and_invalid_mode_is_rejected(self):
        project = state.new_project()
        self.assertEqual(project['bone_adjustment_mode'], state.BONE_ADJUSTMENT_DELTA)
        for mode in (state.BONE_ADJUSTMENT_DELTA, state.BONE_ADJUSTMENT_LEGACY):
            project['bone_adjustment_mode'] = mode
            path = self.root/'new.json'
            state.atomic_json(path, project)
            self.assertEqual(state.load_project(path)['bone_adjustment_mode'], mode)
        project['bone_adjustment_mode'] = 'unknown'
        with self.assertRaisesRegex(ValueError, 'ボーン調整方式'):
            state.validate_project(project, require_model=False)

    def test_legacy_signature_is_stable_and_explicit_conversion_invalidates_it(self):
        project = state.new_project()
        project.pop('bone_adjustment_mode')
        old = state.review_signature(project, 'side')
        project['bone_adjustment_mode'] = state.BONE_ADJUSTMENT_LEGACY
        self.assertEqual(old, state.review_signature(project, 'side'))
        project['bone_adjustment_mode'] = state.BONE_ADJUSTMENT_DELTA
        self.assertNotEqual(old, state.review_signature(project, 'side'))
