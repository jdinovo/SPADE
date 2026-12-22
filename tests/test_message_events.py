import csv
import json
import tempfile
import unittest
from pathlib import Path

from process_spade import (
    RunIdRemapper, build_event_tail, label_diagnostic, message_event_stream, process_scenario,
)


def generic(time, message_id, malicious=False):
    return (time, "MESSAGE", {
        "message_type": "FullSpatm", "message_id": message_id,
        "is_malicious": malicious, "attack_type": "REPLAY" if malicious else "BENIGN",
    })


def spat(time, message_id, state="RED", intersection="junction"):
    return (time, "SPAT", {
        "signal_id": "light", "message_time": time - 1, "signal_state": state,
        "max_end_time": 30, "min_end_time": 20,
        "_message_id": message_id, "_intersection_id": intersection,
    })


def full_spat_content(intersection="junction", movements=None):
    return {
        "type": "FullSpatm", "message_time": 8,
        "intersections": [{"intersection_id": intersection, "status": "OK",
                           "movements": [] if movements is None else movements}],
    }


def full_content(time, message_id, content):
    return time, "CONTENT", {"message_id": message_id, "content": content}


class MessageEventTests(unittest.TestCase):
    def test_label_diagnostics_do_not_assume_fixed_attack_share(self):
        self.assertIsNone(label_diagnostic(False, 100, 8, None, 0.05))
        self.assertIsNotNone(label_diagnostic(False, 100, 8, 0.2, 0.05))
        self.assertIsNotNone(label_diagnostic(False, 100, 0, None, 0.05))
        self.assertIsNotNone(label_diagnostic(True, 100, 1, None, 0.05))
        self.assertIsNotNone(label_diagnostic(True, 0, 0, None, 0.05))
        self.assertIsNone(label_diagnostic(True, 100, 0, None, 0.05))

    def test_explicit_same_timestamp_receipts_and_targets(self):
        events = [generic(10, "a"), spat(10, "a"), generic(10, "b", True),
                  spat(10, "b", "GREEN")]
        features, targets = message_event_stream(events, RunIdRemapper("run"))
        self.assertEqual([x["message_id"] for x in features], ["a", "b"])
        self.assertEqual([x["payload"][0]["signal_state"] for x in features],
                         ["RED", "GREEN"])
        self.assertEqual([x["received_malicious"] for x in targets], [False, True])
        self.assertNotIn("malicious", str(features))
        self.assertTrue(all(x["sent_malicious"] is None for x in targets))

    def test_legacy_rows_are_not_joined_to_message(self):
        features, targets = message_event_stream(
            [generic(10, "a", True), spat(10, None)], RunIdRemapper("run"))
        self.assertEqual([x["association"] for x in features],
                         ["message_only", "legacy_unassociated_payload"])
        self.assertIsNone(features[1]["message_id"])
        self.assertIsNone(targets[1]["received_malicious"])

    def test_receiver_disagreement_is_not_attack_truth(self):
        tl = (9, "TL", {"signal_id": "light", "signal_red": 1,
                        "signal_yellow": 0, "signal_green": 0})
        features, targets = message_event_stream(
            [tl, generic(10, "a"), spat(10, "a", "GREEN")], RunIdRemapper("run"))
        self.assertEqual(len(features), 1)
        self.assertTrue(targets[0]["receiver_observed_disagreement"])
        self.assertFalse(targets[0]["received_malicious"])

    def test_explicit_mismatch_is_not_guessed(self):
        with self.assertRaisesRegex(ValueError, "unmatched explicit"):
            message_event_stream([generic(10, "a"), spat(10, "b")], RunIdRemapper("run"))

    def test_multiple_movements_and_run_scoped_sender(self):
        events = [generic(10, "a"), spat(10, "a"), spat(10, "a", "GREEN")]
        first, _ = message_event_stream(events, RunIdRemapper("first"))
        second, _ = message_event_stream(events, RunIdRemapper("second"))
        self.assertEqual(len(first[0]["payload"]), 2)
        self.assertNotEqual(first[0]["claimed_sender"], second[0]["claimed_sender"])

    def test_future_observation_does_not_label_past_message(self):
        tl = (11, "TL", {"signal_id": "light", "signal_red": 1,
                         "signal_yellow": 0, "signal_green": 0})
        _, targets = message_event_stream(
            [generic(10, "a"), spat(10, "a", "GREEN"), tl], RunIdRemapper("run"))
        self.assertIsNone(targets[0]["receiver_observed_disagreement"])

    def test_map_with_multiple_intersections_has_no_single_sender(self):
        events = [(1, "MESSAGE", {
            "message_type": "MapDataMessage", "message_id": "m",
            "is_malicious": False, "attack_type": "BENIGN",
        })]
        for intersection in ("one", "two", "one"):
            events.append((1, "MAP", {
                "message_time": 1, "intersection_id": intersection,
                "lane_id": "lane", "lane_attributes": "attr",
                "lane_connections": "light:lane", "position": [1, 2],
                "_message_id": "m",
            }))
        features, _ = message_event_stream(events, RunIdRemapper("run"))
        self.assertIsNone(features[0]["claimed_sender"])
        self.assertEqual(len(features[0]["payload"]), 3)

    def test_tail_does_not_fabricate_snapshot(self):
        events = [{"receive_time_ns": 101}, {"receive_time_ns": 109}]
        targets = [{"received_malicious": False}, {"received_malicious": None}]
        tail = build_event_tail("run", "vehicle", events, targets, None)
        self.assertEqual(tail["record_kind"], "event_tail")
        self.assertEqual(tail["simulation_time_ns"], 109)
        self.assertIsNone(tail["label"])
        self.assertEqual(tail["message_events"], events)
        self.assertEqual(tail["targets"]["message_targets"], targets)
        self.assertNotIn("position", tail)
        self.assertIsNone(build_event_tail("run", "vehicle", [], [], None))

    def test_complete_spat_preserves_fields_without_duplicate_rows(self):
        movement = {"signal_id": "light", "signal_state": "GREEN", "timing": {
            "start_time": 1, "min_end_time": 2, "max_end_time": 3,
            "likely_time": 4, "confidence": 5, "next_time": None}}
        tl = (9, "TL", {"signal_id": "light", "signal_red": 1,
                        "signal_yellow": 0, "signal_green": 0})
        features, targets = message_event_stream(
            [tl, generic(10, "a", True), full_content(10, "a", full_spat_content(movements=[movement])),
             spat(10, "a", "GREEN")], RunIdRemapper("run"))
        event = features[0]
        self.assertEqual(event["payload_format"], "full_content_v1")
        self.assertEqual(len(event["payload"]), 1)
        intersection = event["payload"][0]["intersections"][0]
        self.assertEqual(intersection["status"], "OK")
        self.assertEqual(intersection["movements"][0]["timing"]["confidence"], 5)
        self.assertIsNone(intersection["movements"][0]["timing"]["next_time"])
        self.assertEqual(event["claimed_sender"]["id"], intersection["intersection_id"])
        self.assertTrue(targets[0]["received_malicious"])
        self.assertTrue(targets[0]["receiver_observed_disagreement"])
        self.assertNotIn("malicious", str(event))

    def test_empty_payloads_retain_only_available_claims(self):
        shared = {"type": "CoopPercepMessage", "message_time": 1, "vehicle_id": "peer",
                  "latitude": 1.0, "longitude": 2.0, "perceptions": []}
        map_content = {"type": "MapDataMessage", "message_time": 1,
                       "intersections": [{"intersection_id": "junction",
                                          "reference_position": [1, 2, 3], "lanes": []}]}
        events = []
        for message_id, kind, content in (
            ("a", "CoopPercepMessage", shared), ("b", "FullSpatm", full_spat_content()),
            ("c", "MapDataMessage", map_content),
            ("d", "FullSpatm", {"type": "FullSpatm", "message_time": 1, "intersections": []}),
        ):
            events.append((10, "MESSAGE", {"message_type": kind, "message_id": message_id,
                                           "is_malicious": False, "attack_type": "BENIGN"}))
            events.append(full_content(10, message_id, content))
        features, _ = message_event_stream(events, RunIdRemapper("run"))
        self.assertEqual([x["message_id"] for x in features], ["a", "b", "c", "d"])
        self.assertEqual([x["claimed_sender"]["kind"] if x["claimed_sender"] else None
                          for x in features], ["vehicle", "intersection", "intersection", None])
        self.assertEqual(features[1]["claimed_sender"], features[2]["claimed_sender"])

    def test_cam_and_map_complete_fields_are_remapped(self):
        cam = {"type": "Cam", "message_time": 1, "unit_id": "peer",
               "position": [1, 2, "NaN"], "user_tag_base64": "AQI=",
               "awareness": {"type": "vehicle", "vehicle_class": "CAR", "length": 1.0,
                             "width": 2.0, "heading": 3.0, "speed": 4.0, "lane_index": 1,
                             "longitudinal_acceleration": 5.0, "direction": "FORWARD"}}
        m = {"type": "MapDataMessage", "message_time": 1, "intersections": [
            {"intersection_id": "i", "reference_position": [1, 2, 3], "lanes": [
                {"map_key": "lane", "lane_id": "lane",
                 "attributes": {"directional_use": "INGRESS", "shared_with": "NONE",
                                "lane_type": "VEHICLE"},
                 "connections": [{"connecting_lane": "out", "signal_id": "light"}]}]}]}
        events = []
        for name, kind, content in (("a", "Cam", cam), ("b", "MapDataMessage", m)):
            events += [(1, "MESSAGE", {"message_type": kind, "message_id": name,
                                       "is_malicious": False, "attack_type": "BENIGN"}),
                       full_content(1, name, content)]
        features, _ = message_event_stream(events, RunIdRemapper("run"))
        self.assertEqual(features[0]["claimed_sender"]["id"], features[0]["payload"][0]["unit_id"])
        self.assertEqual(features[0]["payload"][0]["awareness"]["direction"], "FORWARD")
        connection = features[1]["payload"][0]["intersections"][0]["lanes"][0]["connections"][0]
        self.assertNotEqual(connection["signal_id"], "light")

    def test_malformed_complete_content_is_rejected(self):
        content = full_spat_content()
        content["is_malicious"] = True
        with self.assertRaisesRegex(ValueError, "content fields"):
            message_event_stream([generic(10, "a"), full_content(10, "a", content)],
                                 RunIdRemapper("run"))
        with self.assertRaisesRegex(ValueError, "unmatched"):
            message_event_stream([generic(10, "a"), full_content(10, "b", full_spat_content())],
                                 RunIdRemapper("run"))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            message_event_stream([generic(10, "a"), full_content(10, "a", full_spat_content()),
                                  full_content(10, "a", full_spat_content())], RunIdRemapper("run"))

    def test_unavailable_perception_phase_remains_unknown(self):
        tl = (9, "TL", {"signal_id": "light", "signal_red": 1,
                        "signal_yellow": 0, "signal_green": 0})
        content = {"type": "CoopPercepMessage", "message_time": 1, "vehicle_id": "peer",
                   "latitude": 1, "longitude": 2, "perceptions": [{
                       "time": 0, "signal_id": "light", "pos_x": 1, "pos_y": 2,
                       "signal_state": None, "incoming_lane": "lane", "distance": 1,
                       "angle_off_center": 0, "one_hot_state": None, "camera_conf": 0,
                       "cur_vis_score": 0, "conf_vis_weighted": 0, "position": None}]}
        header = (10, "MESSAGE", {"message_type": "CoopPercepMessage", "message_id": "a",
                                   "is_malicious": False, "attack_type": "BENIGN"})
        features, targets = message_event_stream(
            [tl, header, full_content(10, "a", content)], RunIdRemapper("run"))
        self.assertIsNone(targets[0]["receiver_observed_disagreement"])
        self.assertIsNone(features[0]["payload"][0]["perceptions"][0]["one_hot_state"])

    def test_small_csv_processing_keeps_tail_and_separate_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scenario = root / "input" / "map" / "BENIGN" / "seed" / "condition" / "csv"
            scenario.mkdir(parents=True)
            (scenario / "attack_labels.csv").write_text(
                "simTimeNs,activeAttacks\n0,BENIGN\n", encoding="utf-8")
            content = full_spat_content()
            rows = [
                ["VEHICLE_DATA", 100000000, "veh_0", "route", "lane", "false",
                 "1:2", 0, 0, 0, 0, 0, 0],
                ["MESSAGE_RECEIVED", 110000000, "FullSpatm", "a", "false", "BENIGN"],
                ["MESSAGE_CONTENT", 110000000, "a", json.dumps(content)],
            ]
            with (scenario / "veh_0_veh_output.csv").open("w", newline="") as output:
                csv.writer(output).writerows(rows)
            counts = process_scenario(scenario, root / "input", root / "output")
            self.assertEqual(counts, (1, 1, 0))
            files = list((root / "output").rglob("vehicle_*.json"))
            records = json.loads(files[0].read_text())
            self.assertEqual([r["record_kind"] for r in records], ["snapshot", "event_tail"])
            self.assertEqual(records[0]["message_events"], [])
            event = records[1]["message_events"][0]
            self.assertEqual(event["receive_time_ns"], 110000000)
            self.assertEqual(event["payload_format"], "full_content_v1")
            self.assertEqual(event["claimed_sender"]["kind"], "intersection")
            self.assertFalse(records[1]["targets"]["message_targets"][0]["received_malicious"])


if __name__ == "__main__":
    unittest.main()
