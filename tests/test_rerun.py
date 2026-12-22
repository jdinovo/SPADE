import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from process_spade import replace_scenario_outputs


ROOT = Path(__file__).resolve().parents[1]


class RerunTests(unittest.TestCase):
    def test_processing_replaces_owned_outputs_without_reusing_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_root = root / "input"
            csv_dir = input_root / "map" / "BENIGN" / "seed" / "condition" / "csv"
            csv_dir.mkdir(parents=True)
            (csv_dir / "attack_labels.csv").write_text("simTimeNs,activeAttacks\n0,BENIGN\n")
            source = csv_dir / "veh_0_veh_output.csv"
            with source.open("w", newline="") as stream:
                csv.writer(stream).writerow([
                    "VEHICLE_DATA", 100000000, "veh_0", "route", "lane", "false",
                    "1:2", 0, 0, 0, 0, 0, 0,
                ])
            stale_csv = input_root / "_stale" / "old" / "csv"
            stale_csv.mkdir(parents=True)
            shutil.copy(csv_dir / "attack_labels.csv", stale_csv)
            shutil.copy(source, stale_csv)

            output = root / "output"
            run = output / "map" / "BENIGN" / "seed" / "condition"
            run.mkdir(parents=True)
            stale_vehicle = run / ("vehicle_" + "0" * 32 + ".json")
            stale_vehicle.write_text("stale")
            (run / ".process_spade.json").write_text('{"counts":"stale"}')
            dictionary = json.dumps({"schema_version": 2, "vehicles": [], "signals": [],
                                     "lanes": [], "perception_fields": []})
            (run / "_shared_perception_dictionary.dict").write_text(dictionary)
            (run / "unrelated.txt").write_text("keep")
            orphan = output / "old-run"
            orphan.mkdir()
            orphan_vehicle = orphan / ("vehicle_" + "1" * 32 + ".json")
            orphan_vehicle.write_text("stale")
            (orphan / "_shared_perception_dictionary.dict").write_text(dictionary)
            (orphan / "notes.txt").write_text("keep")

            command = [sys.executable, str(ROOT / "process_spade.py"),
                       "--input", str(input_root), "--output", str(output)]
            subprocess.run(command, check=True, capture_output=True, text=True)
            vehicles = list(run.glob("vehicle_*.json"))
            self.assertEqual(len(vehicles), 1)
            self.assertFalse(stale_vehicle.exists())
            self.assertFalse(orphan_vehicle.exists())
            self.assertFalse((orphan / "_shared_perception_dictionary.dict").exists())
            self.assertEqual((orphan / "notes.txt").read_text(), "keep")
            self.assertEqual((run / "unrelated.txt").read_text(), "keep")
            self.assertFalse((run / ".process_spade.json").exists())
            self.assertFalse((output / "_stale").exists())
            self.assertEqual(json.loads(vehicles[0].read_text())[0]["record_schema_version"], 8)

            vehicles[0].write_text("stale cached content")
            (run / ".process_spade.json").write_text('{"counts":"stale"}')
            subprocess.run(command, check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(vehicles[0].read_text())[0]["record_schema_version"], 8)
            self.assertFalse((run / ".process_spade.json").exists())

            before = vehicles[0].read_text()
            source.write_text("VEHICLE_DATA,broken\n")
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(vehicles[0].read_text(), before)

    def test_ambiguous_orphan_filename_is_not_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            csv_dir = root / "input" / "map" / "BENIGN" / "seed" / "condition" / "csv"
            csv_dir.mkdir(parents=True)
            (csv_dir / "attack_labels.csv").write_text("simTimeNs,activeAttacks\n0,BENIGN\n")
            (csv_dir / "veh_0_veh_output.csv").write_text(
                "VEHICLE_DATA,0,veh_0,route,lane,false,1:2,0,0,0,0,0,0\n")
            orphan = root / "output" / "unrelated" / ("vehicle_" + "2" * 32 + ".json")
            orphan.parent.mkdir(parents=True)
            orphan.write_text("keep")
            result = subprocess.run(
                [sys.executable, str(ROOT / "process_spade.py"),
                 "--input", str(root / "input"), "--output", str(root / "output")],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ambiguous", result.stderr)
            self.assertEqual(orphan.read_text(), "keep")

    def test_ambiguous_current_run_output_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run, staged = root / "run", root / "staged"
            run.mkdir()
            staged.mkdir()
            name = "vehicle_" + "3" * 32 + ".json"
            (run / name).write_text("keep")
            (staged / name).write_text("new")
            (staged / "_shared_perception_dictionary.dict").write_text("{}")
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                replace_scenario_outputs(staged, run)
            self.assertEqual((run / name).read_text(), "keep")

    def test_output_symlink_is_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            csv_dir = root / "input" / "map" / "BENIGN" / "seed" / "condition" / "csv"
            csv_dir.mkdir(parents=True)
            (csv_dir / "attack_labels.csv").write_text("simTimeNs,activeAttacks\n0,BENIGN\n")
            (csv_dir / "veh_0_veh_output.csv").write_text(
                "VEHICLE_DATA,0,veh_0,route,lane,false,1:2,0,0,0,0,0,0\n")
            output, elsewhere = root / "output", root / "elsewhere"
            output.mkdir()
            elsewhere.mkdir()
            (elsewhere / "notes.txt").write_text("keep")
            (output / "map").symlink_to(elsewhere, target_is_directory=True)
            result = subprocess.run(
                [sys.executable, str(ROOT / "process_spade.py"),
                 "--input", str(root / "input"), "--output", str(output)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("output symlink", result.stderr)
            self.assertEqual((elsewhere / "notes.txt").read_text(), "keep")

    def test_runner_ignores_old_markers_and_preserves_old_runs(self):
        with tempfile.TemporaryDirectory(prefix="spade-runner-test-", dir=ROOT) as directory:
            root = Path(directory)
            for name in ("run_spade.sh", "run_spade_helpers.py", "prepare_route_schedules.py"):
                shutil.copy(ROOT / name, root / name)
            source = ROOT / "scenarios" / "2lane4way"
            scenario = root / "scenarios" / "2lane4way"
            shutil.copytree(source / "mapping", scenario / "mapping")
            schedule_path = scenario / "mapping" / "route_schedule.json"
            schedule = json.loads(schedule_path.read_text())
            schedule["sources"]["generator_sha256"] = hashlib.sha256(
                (root / "prepare_route_schedules.py").read_bytes()).hexdigest()
            schedule_path.write_text(json.dumps(schedule))
            (scenario / "application").mkdir()
            shutil.copy(source / "scenario_config.json", scenario)
            for name in ("2lane4way.db", "application_config.json"):
                shutil.copy(source / "application" / name, scenario / "application")

            simulator = root / "simulator"
            simulator.mkdir()
            (simulator / "logs").mkdir()
            (simulator / "logs" / "unrelated.txt").write_text("keep")
            calls = root / "calls.txt"
            mosaic = simulator / "mosaic.sh"
            mosaic.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, pathlib, sys\n"
                "config = pathlib.Path(sys.argv[2])\n"
                "seed = json.loads(config.read_text())['simulation']['randomSeed']\n"
                "output = config.parent / 'application' / ('logs_' + str(seed))\n"
                "output.mkdir(parents=True)\n"
                "(output / 'veh_0_veh_output.csv').write_text("
                "'VEHICLE_DATA,0,veh_0,route,lane,false,1:2,0,0,0,0,0,0\\n')\n"
                "(output / 'attack_labels.csv').write_text('simTimeNs,activeAttacks\\n0,BENIGN\\n')\n"
                "with open(os.environ['FAKE_CALLS'], 'a') as f: f.write('run\\n')\n"
            )
            mosaic.chmod(0o755)
            state = root / ".state"
            state.mkdir()
            marker = state / "density-test_2lane4way_BENIGN_956060311_low-den_high-vis.done"
            marker.write_text("old completion marker")
            old_run = root / "data" / "density-test" / "2lane4way" / "BENIGN" / \
                "956060311" / "low-den_high-vis"
            old_run.mkdir(parents=True)
            (old_run / "notes.txt").write_text("keep")
            env = dict(os.environ, MOSAIC=str(mosaic), SKIP_BUILD="1",
                       SPADE_STATE_DIR=".state", SPADE_DATA_DIR=str(root / "data"),
                       FAKE_CALLS=str(calls))
            command = ["bash", "run_spade.sh", "density-test", "2lane4way"]
            subprocess.run(command, cwd=root, env=env, check=True, capture_output=True, text=True)
            self.assertEqual(calls.read_text().splitlines(), ["run"] * 3)
            self.assertTrue((old_run / "csv" / "veh_0_veh_output.csv").is_file())
            backups = root / "data.previous"
            self.assertEqual([p.read_text() for p in backups.rglob("notes.txt")], ["keep"])
            self.assertEqual([p.read_text() for p in backups.rglob("unrelated.txt")], ["keep"])
            self.assertTrue(marker.is_file())
            subprocess.run(command, cwd=root, env=env, check=True, capture_output=True, text=True)
            self.assertEqual(calls.read_text().splitlines(), ["run"] * 6)
            generator = root / "prepare_route_schedules.py"
            generator.write_text(generator.read_text() + "\n# changed schedule generator\n")
            result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("stale route schedule", result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["run"] * 6)


if __name__ == "__main__":
    unittest.main()
