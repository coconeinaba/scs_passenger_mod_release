import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from passenger.build import build_project
from passenger.catalog import Vehicle, records_by_vehicle_side, records_for_selections
from passenger.jobs import Runner
from passenger.state import new_project, placement, review_signature


class MultiVehicleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.model = self.root / "person.pmx"
        self.model.write_text("fixture", encoding="utf-8")

    def record(self, key, truck):
        return Vehicle(key, "ETS2", truck, "basic." + truck, truck, False,
                       "/vehicle/interior.pmd", "default", "default", "/vehicle/exterior.pmd",
                       "default", "default", [], [], "")

    def test_selection_keeps_each_truck_side_separate(self):
        first, second, third = (self.record("first", "scania.r"), self.record("second", "scania.r_2016"),
                                self.record("third", "scania.streamline"))
        project = new_project()
        project["selected_vehicles"] = [{"game": "ETS2", "truck": "scania.r"},
                                        {"game": "ETS2", "truck": "scania.r_2016"},
                                        {"game": "ETS2", "truck": "scania.streamline"}]
        selected = records_for_selections([third, second, first], project)
        self.assertEqual([row.key for row in selected], [first.key, second.key, third.key])
        self.assertEqual(set(records_by_vehicle_side(selected)),
                         {("ETS2", "scania.r", "right"), ("ETS2", "scania.r_2016", "right"),
                          ("ETS2", "scania.streamline", "right")})

    def test_each_directly_confirmed_vehicle_exports_its_own_model(self):
        first, second, third = (self.record("first", "scania.r"), self.record("second", "scania.r_2016"),
                                self.record("third", "scania.streamline"))
        project = new_project()
        project["model"] = str(self.model)
        project["selected_vehicles"] = [{"game": "ETS2", "truck": "scania.r"},
                                        {"game": "ETS2", "truck": "scania.r_2016"},
                                        {"game": "ETS2", "truck": "scania.streamline"}]
        for record in (first, second, third):
            config = placement(project, record)
            config["confirmed"] = True
            config["review_signature"] = review_signature(project, record)

        def fake_workspace(_source, destination, _runner):
            destination = Path(destination)
            (destination / "rsrc/base/@cache").mkdir(parents=True)
            return destination / "tools.exe"

        def fake_export(_settings, _runner, config):
            base = Path(config["base"])
            (base / "vehicle").mkdir(parents=True, exist_ok=True)
            return {"models": {"interior": "/vehicle/person_i.pmd", "exterior": "/vehicle/person_e.pmd"},
                    "versions": {"blender": "fixture"}, "blend": str(base / "editable.blend")}

        def fake_pack(_base, archive, _expected, check_cancel):
            check_cancel()
            Path(archive).write_bytes(b"shared fixture zip")
            return {"missing": [], "files": 2}

        runner = Runner(self.root / "job")
        with patch("passenger.build.conversion_workspace", side_effect=fake_workspace), \
             patch("passenger.build.prepare_vehicle", return_value={"fixture": True}), \
             patch("passenger.build.blender_job", side_effect=fake_export) as exported, \
             patch.object(Runner, "run", return_value=""), \
             patch("passenger.build.pack_converted", side_effect=fake_pack):
            report = build_project(project, [first, second, third], {"conversion_tools": "unused"}, runner)

        self.assertEqual(exported.call_count, 3)
        results = report["games"]["ETS2"]["vehicles"]
        self.assertEqual(len(results), 3)
        self.assertTrue(all(item["shared_from"] is None for item in results))
        definitions = list((self.root / "job/ets2/conversion/base/def/vehicle/truck").rglob("*.sii"))
        self.assertEqual(len(definitions), 3)
        self.assertTrue(report["games"]["ETS2"]["zip_sha256"] == hashlib.sha256(
            b"shared fixture zip").hexdigest())


if __name__ == "__main__":
    unittest.main()
