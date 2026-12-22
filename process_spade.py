#!/usr/bin/env python3
"""Convert raw MOSAIC vehicle logs into 10 Hz SPADE records."""

from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import json
import math
import re
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
INTERVAL_NS = 100_000_000
CAM_MESSAGE_TTL_SECONDS = 2.0
CAM_MESSAGE_TTL_NS = int(CAM_MESSAGE_TTL_SECONDS * 1_000_000_000)
SHARED_PERCEPTION_TTL_SECONDS = 1.0
SHARED_PERCEPTION_TTL_NS = int(SHARED_PERCEPTION_TTL_SECONDS * 1_000_000_000)
PROCESSOR_VERSION = 8
SHARED_PERCEPTION_DICTIONARY = "_shared_perception_dictionary.dict"
VEHICLE_OUTPUT_PATTERN = re.compile(r"vehicle_[0-9a-f]{32}\.json")
SHARED_PERCEPTION_FIELDS = (
    "signal_id", "incoming_lane", "distance", "angle_off_center", "signal_red",
    "signal_yellow", "signal_green", "camera_conf", "cur_vis_score",
    "conf_vis_weighted", "report_count",
)
FEATURES = [
    "vehicle_id", "route_id", "lane_id", "is_parked", "position", "heading",
    "speed", "throttle", "brake", "longitudinal_accel", "slope",
    "cam_vehicle_id", "cam_message_time", "cam_position", "cam_distance",
    "cam_vehicle_awareness", "tl_signal_id", "tl_incoming_lane", "tl_distance",
    "tl_angle_off_center", "tl_signal_red", "tl_signal_yellow", "tl_signal_green",
    "tl_camera_conf", "tl_cur_vis_score", "tl_conf_vis_weighted",
    "shared_vehicle_id", "shared_vehicle_pos", "shared_perceptions_by_peer",
    "map_message_time", "map_intersection_id", "map_lane_id", "map_lane_attributes",
    "map_lane_connections", "map_position", "spat_signal_id", "spat_message_time",
    "spat_signal_state", "spat_max_end_time", "spat_min_end_time",
]


class RunIdRemapper:
    """Create stable, run-scoped pseudonyms for entity identifiers."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id.encode("utf-8")

    def map(self, entity_type: str, identifier: str) -> str:
        digest = hashlib.blake2b(digest_size=16, person=b"spade-id-v1")
        digest.update(self.run_id)
        digest.update(b"\0")
        digest.update(entity_type.encode("utf-8"))
        digest.update(b"\0")
        digest.update(identifier.encode("utf-8"))
        return f"{entity_type}_{digest.hexdigest()}"


class SharedPerceptionDictionary:
    """Encode peer perceptions as [vehicle index, position, perception rows, age]."""

    def __init__(self) -> None:
        self.vehicles: list[str] = []
        self.signals: list[str] = []
        self.lanes: list[str] = []
        self.vehicle_indices: dict[str, int] = {}
        self.signal_indices: dict[str, int] = {}
        self.lane_indices: dict[str, int] = {}

    @staticmethod
    def index(
        value: str, values: list[str], indices: dict[str, int],
    ) -> int:
        if value not in indices:
            indices[value] = len(values)
            values.append(value)
        return indices[value]

    def encode(self, peers: list[dict[str, Any]]) -> list[list[Any]]:
        # Perception rows are [signal, lane, distance, angle, red, yellow, green,
        # camera confidence, visibility, weighted confidence, report count].
        return [
            [
                self.index(peer["vehicle_id"], self.vehicles, self.vehicle_indices),
                peer["vehicle_pos"],
                [
                    [
                        self.index(
                            perception["signal_id"], self.signals, self.signal_indices,
                        ),
                        self.index(
                            perception["incoming_lane"], self.lanes, self.lane_indices,
                        ),
                        perception["distance"],
                        perception["angle_off_center"],
                        perception["signal_red"],
                        perception["signal_yellow"],
                        perception["signal_green"],
                        perception["camera_conf"],
                        perception["cur_vis_score"],
                        perception["conf_vis_weighted"],
                        perception["report_count"],
                    ]
                    for perception in peer["signal_perceptions"]
                ],
                peer["age_s"],
            ]
            for peer in peers
        ]

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "vehicles": self.vehicles,
            "signals": self.signals,
            "lanes": self.lanes,
            "perception_fields": list(SHARED_PERCEPTION_FIELDS),
        }


def position(raw: str, longitude_first: bool = False) -> list[float]:
    parts = raw.split(":")
    if len(parts) != 2:
        raise ValueError(f"invalid position {raw!r}")
    first, second = map(float, parts)
    return [second, first] if longitude_first else [first, second]


def awareness(raw: str) -> dict[str, Any]:
    parts = raw.split(":")
    if len(parts) != 7:
        raise ValueError(f"expected seven CAM awareness fields, got {raw!r}")
    return {
        "vehicle_class": parts[0], "length": float(parts[1]), "width": float(parts[2]),
        "heading": float(parts[3]), "speed": float(parts[4]),
        "lane_index": int(parts[5]), "longitudinal_acceleration": float(parts[6]),
    }


def label_name(raw: str) -> str:
    labels = [part.strip().upper() for part in raw.split("|") if part.strip()]
    aliases = {"TAMPER": "FALSE_STATE", "TIMING": "TIMING_MANIP"}
    return "|".join(aliases.get(part, part) for part in labels) or "BENIGN"


def load_labels(path: Path, attack_class: str) -> tuple[list[int], list[str]]:
    if not path.exists():
        raise ValueError(f"missing attack label file: {path}")
    entries = []
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames and {"simTimeNs", "activeAttacks"} <= set(reader.fieldnames):
            for line, row in enumerate(reader, 2):
                try:
                    entries.append((int(row["simTimeNs"]), label_name(row["activeAttacks"])))
                except (TypeError, ValueError) as error:
                    raise ValueError(f"{path}:{line}: invalid attack label row") from error
    if not entries and attack_class.upper() != "BENIGN":
        raise ValueError(f"{path} has no ground-truth labels for {attack_class}")
    entries.sort(key=lambda entry: entry[0])
    return [entry[0] for entry in entries], [entry[1] for entry in entries]


def load_vehicle_log(
    path: Path,
) -> tuple[dict[int, dict[str, Any]], list[tuple[int, str, dict[str, Any]]]]:
    events: list[tuple[int, str, dict[str, Any]]] = []
    vehicle_rows: dict[int, dict[str, Any]] = {}
    with path.open(newline="", encoding="utf-8-sig") as source:
        for line, row in enumerate(csv.reader(source), 1):
            if not row:
                continue
            kind = row[0]
            try:
                if kind == "VEHICLE_DATA":
                    if len(row) != 13:
                        raise ValueError("expected 13 fields")
                    time = int(row[1])
                    vehicle_rows[time] = {
                        "vehicle_id": row[2], "route_id": row[3], "lane_id": row[4],
                        "is_parked": row[5].lower() == "true", "position": position(row[6]),
                        "heading": float(row[7]), "speed": float(row[8]),
                        "throttle": float(row[9]), "brake": float(row[10]),
                        "longitudinal_accel": float(row[11]), "slope": float(row[12]),
                        "time": time,
                    }
                elif kind == "MESSAGE_RECEIVED":
                    if len(row) != 6:
                        raise ValueError("expected 6 fields")
                    if row[4].lower() not in ("true", "false"):
                        raise ValueError("invalid malicious flag")
                    events.append((int(row[1]), "MESSAGE", {
                        "message_type": row[2],
                        "message_id": row[3],
                        "is_malicious": row[4].lower() == "true",
                        "attack_type": row[5],
                    }))
                elif kind == "MESSAGE_CONTENT":
                    if len(row) != 4 or not row[2]:
                        raise ValueError("expected message ID and JSON content")
                    def reject_constant(value: str) -> None:
                        raise ValueError(f"invalid JSON number {value}")
                    content = json.loads(row[3], parse_constant=reject_constant)
                    if not isinstance(content, dict):
                        raise ValueError("message content must be an object")
                    events.append((int(row[1]), "CONTENT", {
                        "message_id": row[2], "content": content,
                    }))
                elif kind == "CAM_RECEIVED":
                    if len(row) not in (7, 8):
                        raise ValueError("expected 7 or 8 fields")
                    events.append((int(row[1]), "CAM", {
                        "vehicle_id": row[2], "message_time": int(row[3]),
                        "position": position(row[4], True), "distance": float(row[5]),
                        "vehicle_awareness": awareness(row[6]),
                        "_message_id": row[7] if len(row) == 8 else None,
                    }))
                elif kind == "TL_PERCEPTION":
                    if len(row) != 12:
                        raise ValueError("expected 12 fields")
                    events.append((int(row[1]), "TL", {
                        "signal_id": row[2], "incoming_lane": row[3],
                        "distance": float(row[4]), "angle_off_center": float(row[5]),
                        "signal_red": int(row[6]), "signal_yellow": int(row[7]),
                        "signal_green": int(row[8]), "camera_conf": float(row[9]),
                        "cur_vis_score": float(row[10]), "conf_vis_weighted": float(row[11]),
                    }))
                elif kind == "TL_PERCEPTION_ABSENT":
                    if len(row) != 2:
                        raise ValueError("expected 2 fields")
                    events.append((int(row[1]), "TL_ABSENT", {}))
                elif kind == "SHARED_TL_PERCEPTION":
                    if len(row) not in (14, 16):
                        raise ValueError("expected 14 or 16 fields")
                    events.append((int(row[1]), "SHARED", {
                        "vehicle_id": row[2], "vehicle_pos": position(row[3]),
                        "signal_id": row[4], "incoming_lane": row[5],
                        "distance": float(row[6]), "angle_off_center": float(row[7]),
                        "signal_red": int(row[8]), "signal_yellow": int(row[9]),
                        "signal_green": int(row[10]), "camera_conf": float(row[11]),
                        "cur_vis_score": float(row[12]), "conf_vis_weighted": float(row[13]),
                        "message_time": int(row[14]) if len(row) == 16 else None,
                        "_message_id": row[15] if len(row) == 16 else None,
                    }))
                elif kind == "SPAT_RECEIVED":
                    if len(row) not in (7, 9):
                        raise ValueError("expected 7 or 9 fields")
                    events.append((int(row[1]), "SPAT", {
                        "signal_id": row[2], "message_time": int(row[3]),
                        "signal_state": row[4], "max_end_time": int(row[5]),
                        "min_end_time": int(row[6]),
                        "_intersection_id": row[7] if len(row) == 9 else None,
                        "_message_id": row[8] if len(row) == 9 else None,
                    }))
                elif kind == "MAP_LANE_RECEIVED":
                    if len(row) not in (8, 9):
                        raise ValueError("expected 8 or 9 fields")
                    events.append((int(row[1]), "MAP", {
                        "message_time": int(row[2]), "intersection_id": row[3],
                        "lane_id": row[4], "lane_attributes": row[5],
                        "lane_connections": row[6], "position": position(row[7]),
                        "_message_id": row[8] if len(row) == 9 else None,
                    }))
            except (IndexError, ValueError) as error:
                raise ValueError(f"{path}:{line}: invalid {kind} row: {error}") from error
    events.sort(key=lambda event: event[0])
    return vehicle_rows, events


def shared_features(
    reports: list[dict[str, Any]],
) -> tuple[list[str], list[list[float]], int, list[dict[str, Any]]]:
    peers: dict[str, list[float]] = {}
    grouped_by_peer: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for report in reports:
        peers.setdefault(report["vehicle_id"], report["vehicle_pos"])
        grouped_by_peer[
            (report["vehicle_id"], report["signal_id"], report["incoming_lane"])
        ].append(report)
    peer_perceptions: dict[str, dict[str, Any]] = {}
    for (vehicle_id, signal_id, lane), rows in sorted(grouped_by_peer.items()):
        peer = peer_perceptions.setdefault(vehicle_id, {
            "vehicle_id": vehicle_id,
            "vehicle_pos": rows[0]["vehicle_pos"],
            "age_s": rows[0]["age_s"],
            "signal_perceptions": [],
        })
        counts = {
            "RED": sum(item["signal_red"] for item in rows),
            "YELLOW": sum(item["signal_yellow"] for item in rows),
            "GREEN": sum(item["signal_green"] for item in rows),
        }
        phase = max(("RED", "YELLOW", "GREEN"), key=lambda item: counts[item])

        def peer_mean(key: str) -> float:
            return sum(item[key] for item in rows) / len(rows)

        peer["signal_perceptions"].append({
            "signal_id": signal_id,
            "incoming_lane": lane,
            "distance": peer_mean("distance"),
            "angle_off_center": peer_mean("angle_off_center"),
            "signal_red": int(phase == "RED"),
            "signal_yellow": int(phase == "YELLOW"),
            "signal_green": int(phase == "GREEN"),
            "camera_conf": peer_mean("camera_conf"),
            "cur_vis_score": peer_mean("cur_vis_score"),
            "conf_vis_weighted": peer_mean("conf_vis_weighted"),
            "report_count": len(rows),
        })
    return (
        list(peers), list(peers.values()), len(peers), list(peer_perceptions.values()),
    )


def remap_lane_connections(raw: str, identifiers: RunIdRemapper) -> str:
    connections = []
    for connection in raw.split(";"):
        signal_id, separator, lane_id = connection.partition(":")
        if separator:
            connection = f"{identifiers.map('light', signal_id)}:{lane_id}"
        connections.append(connection)
    return ";".join(connections)


def remap_message_content(
    content: dict[str, Any], identifiers: RunIdRemapper,
) -> tuple[dict[str, Any], set[tuple[str, str]]]:
    """Validate the logged content shape and pseudonymize its claimed IDs."""
    senders: set[tuple[str, str]] = set()

    def fields(value: Any, keys: set[str]) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError(f"invalid complete message content fields; expected {sorted(keys)}")
        return value

    def items(value: Any) -> list[Any]:
        if not isinstance(value, list):
            raise ValueError("expected content array")
        return value

    def remap(obj: dict[str, Any], key: str, kind: str) -> str | None:
        value = obj[key]
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise ValueError(f"invalid {key} in message content")
        obj[key] = identifiers.map(kind, value)
        return obj[key]

    kind = content.get("type")
    if kind == "CoopPercepMessage":
        fields(content, {"type", "message_time", "vehicle_id", "latitude", "longitude", "perceptions"})
        sender = remap(content, "vehicle_id", "vehicle")
        if sender is not None:
            senders.add(("vehicle", sender))
        for item in items(content["perceptions"]):
            fields(item, {"time", "signal_id", "pos_x", "pos_y", "signal_state", "incoming_lane",
                          "distance", "angle_off_center", "one_hot_state", "camera_conf",
                          "cur_vis_score", "conf_vis_weighted", "position"})
            one_hot = item["one_hot_state"]
            if one_hot is not None and (
                not isinstance(one_hot, list) or any(type(value) is not int for value in one_hot)
            ):
                raise ValueError("invalid perception one-hot state")
            remap(item, "signal_id", "light")
    elif kind == "FullSpatm":
        fields(content, {"type", "message_time", "intersections"})
        for intersection in items(content["intersections"]):
            fields(intersection, {"intersection_id", "status", "movements"})
            sender = remap(intersection, "intersection_id", "rsu")
            if sender is not None:
                senders.add(("intersection", sender))
            for movement in items(intersection["movements"]):
                fields(movement, {"signal_id", "signal_state", "timing"})
                remap(movement, "signal_id", "light")
                if movement["timing"] is not None:
                    fields(movement["timing"], {"start_time", "min_end_time", "max_end_time",
                                                "likely_time", "confidence", "next_time"})
    elif kind == "MapDataMessage":
        fields(content, {"type", "message_time", "intersections"})
        for intersection in items(content["intersections"]):
            fields(intersection, {"intersection_id", "reference_position", "lanes"})
            sender = remap(intersection, "intersection_id", "rsu")
            if sender is not None:
                senders.add(("intersection", sender))
            for lane in items(intersection["lanes"]):
                fields(lane, {"map_key", "lane_id", "attributes", "connections"})
                if lane["attributes"] is not None:
                    fields(lane["attributes"], {"directional_use", "shared_with", "lane_type"})
                for connection in items(lane["connections"]):
                    fields(connection, {"connecting_lane", "signal_id"})
                    remap(connection, "signal_id", "light")
    elif kind == "Cam":
        fields(content, {"type", "message_time", "unit_id", "position", "user_tag_base64", "awareness"})
        awareness = content["awareness"]
        awareness_type = awareness.get("type") if isinstance(awareness, dict) else None
        sender_kind = "vehicle" if awareness_type == "vehicle" else "unit"
        sender = remap(content, "unit_id", sender_kind)
        if sender is not None:
            senders.add((sender_kind, sender))
        if awareness is not None:
            if awareness_type == "vehicle":
                fields(awareness, {"type", "vehicle_class", "length", "width", "heading", "speed",
                                   "lane_index", "longitudinal_acceleration", "direction"})
            elif awareness_type == "rsu":
                fields(awareness, {"type", "rsu_type"})
            elif awareness_type == "traffic_light":
                fields(awareness, {"type", "rsu_type", "traffic_light_group"})
                group = awareness["traffic_light_group"]
                if group is not None:
                    fields(group, {"group_id", "traffic_lights", "programs"})
                    remap(group, "group_id", "rsu")
                    for light in items(group["traffic_lights"]):
                        fields(light, {"index", "incoming_lane", "outgoing_lane", "position", "current_state"})
                    for program in items(group["programs"]):
                        fields(program, {"map_key", "program_id", "current_phase_index", "phases"})
                        for phase in items(program["phases"]):
                            fields(phase, {"index", "configured_duration", "remaining_duration", "states"})
            else:
                raise ValueError("unsupported CAM awareness content")
    else:
        raise ValueError(f"unsupported complete message type {kind!r}")
    return content, senders


def message_event_stream(
    events: list[tuple[int, str, dict[str, Any]]], identifiers: RunIdRemapper,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep predictive event data separate from simulator-only targets."""
    message_types = {"CAM": "Cam", "SHARED": "CoopPercepMessage",
                     "SPAT": "FullSpatm", "MAP": "MapDataMessage"}
    features: list[dict[str, Any]] = []
    targets: list[dict[str, Any]] = []
    pending: int | None = None
    latest_tl: dict[str, Any] | None = None
    comparisons: list[list[bool]] = []
    sender_sets: list[set[tuple[str, str]]] = []
    for timestamp, kind, value in events:
        if kind == "TL":
            latest_tl = value
            pending = None
            continue
        if kind == "TL_ABSENT":
            latest_tl = None
            pending = None
            continue
        if kind == "MESSAGE":
            message_type = value["message_type"]
            if message_type not in message_types.values():
                message_type = "UNKNOWN"
            features.append({
                "receive_time_ns": timestamp, "message_type": message_type,
                "message_id": value["message_id"], "claimed_sender": None,
                "payload": [], "payload_format": "logged_rows", "association": "message_only",
            })
            targets.append({
                "received_malicious": value["is_malicious"],
                "received_attack_type": label_name(value["attack_type"]),
                "sent_malicious": None, "sent_attack_type": None,
                "receiver_observed_disagreement": None,
            })
            comparisons.append([])
            sender_sets.append(set())
            pending = len(features) - 1
            continue
        if kind == "CONTENT":
            if (pending is None or features[pending]["message_id"] != value["message_id"]
                    or features[pending]["receive_time_ns"] != timestamp
                    or features[pending]["message_type"] != value["content"].get("type")
                    or features[pending]["payload_format"] != "logged_rows"
                    or features[pending]["payload"]):
                raise ValueError(f"unmatched or duplicate complete message content at {timestamp}")
            content, senders = remap_message_content(value["content"], identifiers)
            features[pending]["payload"] = [content]
            features[pending]["payload_format"] = "full_content_v1"
            features[pending]["association"] = "explicit_message_id"
            sender_sets[pending].update(senders)
            if len(senders) == 1:
                sender_kind, sender_id = next(iter(senders))
                features[pending]["claimed_sender"] = {"kind": sender_kind, "id": sender_id}
            if latest_tl:
                phases = {(1, 0, 0): "RED", (0, 1, 0): "YELLOW", (0, 0, 1): "GREEN"}
                observed = phases.get((latest_tl["signal_red"], latest_tl["signal_yellow"],
                                       latest_tl["signal_green"]))
                signal_id = identifiers.map("light", latest_tl["signal_id"])
                if content["type"] == "FullSpatm":
                    reported = ((movement["signal_id"], movement["signal_state"])
                                for intersection in content["intersections"]
                                for movement in intersection["movements"])
                elif content["type"] == "CoopPercepMessage":
                    reported = ((item["signal_id"], phases.get(tuple(item["one_hot_state"]))
                                 if isinstance(item["one_hot_state"], list) else None)
                                for item in content["perceptions"])
                else:
                    reported = ()
                for reported_id, claimed in reported:
                    if observed and reported_id == signal_id and claimed in phases.values():
                        comparisons[pending].append(observed != claimed)
                        targets[pending]["receiver_observed_disagreement"] = any(comparisons[pending])
            continue
        if kind not in message_types:
            pending = None
            continue
        message_id = value.get("_message_id")
        if message_id is not None:
            if (not message_id or pending is None
                    or features[pending]["message_id"] != message_id
                    or features[pending]["receive_time_ns"] != timestamp
                    or features[pending]["message_type"] != message_types[kind]):
                raise ValueError(f"unmatched explicit {kind} payload at {timestamp}")
            target_index = pending
            features[target_index]["association"] = "explicit_message_id"
        else:
            features.append({
                "receive_time_ns": timestamp, "message_type": message_types[kind],
                "message_id": None, "claimed_sender": None, "payload": [],
                "payload_format": "logged_rows", "association": "legacy_unassociated_payload",
            })
            targets.append({
                "received_malicious": None, "received_attack_type": None,
                "sent_malicious": None, "sent_attack_type": None,
                "receiver_observed_disagreement": None,
            })
            comparisons.append([])
            sender_sets.append(set())
            target_index = len(features) - 1
            pending = None

        payload = {key: item for key, item in value.items() if not key.startswith("_")}
        sender = None
        if kind in ("CAM", "SHARED"):
            sender = {"kind": "vehicle", "id": identifiers.map("vehicle", value["vehicle_id"])}
            payload["vehicle_id"] = sender["id"]
        if kind == "MAP":
            sender = {"kind": "intersection",
                      "id": identifiers.map("rsu", value["intersection_id"])}
            payload["intersection_id"] = sender["id"]
            payload["lane_connections"] = remap_lane_connections(value["lane_connections"], identifiers)
        if kind == "SPAT" and value.get("_intersection_id"):
            sender = {"kind": "intersection",
                      "id": identifiers.map("rsu", value["_intersection_id"])}
            payload["intersection_id"] = sender["id"]
        if kind in ("SHARED", "SPAT"):
            payload["signal_id"] = identifiers.map("light", value["signal_id"])
            if latest_tl and latest_tl["signal_id"] == value["signal_id"]:
                one_hot = (latest_tl["signal_red"], latest_tl["signal_yellow"],
                           latest_tl["signal_green"])
                phases = {(1, 0, 0): "RED", (0, 1, 0): "YELLOW", (0, 0, 1): "GREEN"}
                observed = phases.get(one_hot)
                claimed = (value["signal_state"] if kind == "SPAT" else
                           phases.get((value["signal_red"], value["signal_yellow"],
                                       value["signal_green"])))
                if observed and claimed in phases.values():
                    comparisons[target_index].append(observed != claimed)
                    targets[target_index]["receiver_observed_disagreement"] = any(
                        comparisons[target_index])
        if sender is not None:
            sender_sets[target_index].add((sender["kind"], sender["id"]))
            if len(sender_sets[target_index]) == 1:
                features[target_index]["claimed_sender"] = sender
            elif kind in ("MAP", "SPAT"):
                features[target_index]["claimed_sender"] = None
            else:
                raise ValueError(f"conflicting claimed senders at {timestamp}")
        if features[target_index]["payload_format"] == "logged_rows":
            features[target_index]["payload"].append(payload)
    return features, targets


def load_sent_attacks(path: Path) -> list[dict[str, Any]] | None:
    if not path.exists():
        return None
    result = []
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        expected = {"message_id", "send_sim_time_ns", "attack_type", "attack_status"}
        if not reader.fieldnames or not expected <= set(reader.fieldnames):
            raise ValueError(f"{path}: invalid sent attack log header")
        for line, row in enumerate(reader, 2):
            try:
                if not row["message_id"] or row["attack_status"] != "SEND_API_RETURNED":
                    raise ValueError("invalid sent attack record")
                result.append({"message_id": row["message_id"],
                               "send_time_ns": int(row["send_sim_time_ns"]),
                               "attack_type": label_name(row["attack_type"]),
                               "status": row["attack_status"]})
            except (TypeError, ValueError, KeyError) as error:
                raise ValueError(f"{path}:{line}: invalid sent attack record") from error
    return result


def build_event_tail(
    run_id: str, vehicle_id: str, messages: list[dict[str, Any]],
    targets: list[dict[str, Any]], sent_attacks: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    if not messages:
        return None
    return {
        "run_id": run_id,
        "record_schema_version": PROCESSOR_VERSION,
        "record_kind": "event_tail",
        "simulation_time_ns": messages[-1]["receive_time_ns"],
        "vehicle_id": vehicle_id,
        "label": None,
        "message_events": messages,
        "targets": {"message_targets": targets, "sent_attacks": sent_attacks},
    }


def build_record(
    run_id: str,
    timestamp: int,
    vehicle: dict[str, Any],
    current: dict[str, Any],
    label: str,
    map_snapshot: list[dict[str, Any]],
    identifiers: RunIdRemapper,
    shared_dictionary: SharedPerceptionDictionary,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "run_id": run_id,
        "record_schema_version": PROCESSOR_VERSION,
        "record_kind": "snapshot",
        "simulation_time_ns": timestamp,
        "label": label,
        **{key: value for key, value in vehicle.items() if key != "time"},
    }
    row["vehicle_id"] = identifiers.map("vehicle", vehicle["vehicle_id"])

    cams = current["cams"]
    row.update({
        "cam_vehicle_id": [identifiers.map("vehicle", item["vehicle_id"]) for item in cams],
        "cam_message_time": [item["message_time"] for item in cams],
        "cam_position": [item["position"] for item in cams],
        "cam_distance": [item["distance"] for item in cams],
        "cam_vehicle_awareness": [item["vehicle_awareness"] for item in cams],
    })

    tl = current.get("tl")
    for column, field in zip(FEATURES[16:26], (
        "signal_id", "incoming_lane", "distance", "angle_off_center", "signal_red",
        "signal_yellow", "signal_green", "camera_conf", "cur_vis_score",
        "conf_vis_weighted",
    )):
        row[column] = tl[field] if tl else ""
    if tl:
        row["tl_signal_id"] = identifiers.map("light", tl["signal_id"])

    peer_ids, peer_positions, peer_count, perceptions_by_peer = shared_features(current["shared"])
    peer_ids = [identifiers.map("vehicle", peer_id) for peer_id in peer_ids]
    for peer in perceptions_by_peer:
        peer["vehicle_id"] = identifiers.map("vehicle", peer["vehicle_id"])
        for perception in peer["signal_perceptions"]:
            perception["signal_id"] = identifiers.map("light", perception["signal_id"])
    row.update({
        "peer_count": peer_count,
        "shared_vehicle_id": peer_ids if peer_count else 0,
        "shared_vehicle_pos": peer_positions if peer_count else 0,
        "shared_perceptions_by_peer": shared_dictionary.encode(perceptions_by_peer),
    })

    for column, field in zip(FEATURES[29:35], (
        "message_time", "intersection_id", "lane_id", "lane_attributes",
        "lane_connections", "position",
    )):
        if field == "intersection_id":
            row[column] = [identifiers.map("rsu", item[field]) for item in map_snapshot]
        elif field == "lane_connections":
            row[column] = [remap_lane_connections(item[field], identifiers) for item in map_snapshot]
        else:
            row[column] = [item[field] for item in map_snapshot]
    for column, field in zip(FEATURES[35:40], (
        "signal_id", "message_time", "signal_state", "max_end_time", "min_end_time",
    )):
        row[column] = [item[field] for item in current["spats"]]
    row["spat_signal_id"] = [
        identifiers.map("light", item["signal_id"]) for item in current["spats"]
    ]
    return row


def process_scenario(
    scenario: Path, input_root: Path, output_root: Path,
    cam_message_ttl_ns: int = CAM_MESSAGE_TTL_NS,
    shared_perception_ttl_ns: int = SHARED_PERCEPTION_TTL_NS,
) -> tuple[int, int, int]:
    attack_class = scenario.parent.parent.parent.name
    label_times, label_values = load_labels(scenario / "attack_labels.csv", attack_class)
    run_id = scenario.relative_to(input_root).parent.as_posix()
    identifiers = RunIdRemapper(run_id)
    logs = sorted(scenario.glob("*_veh_output.csv"))
    if not logs:
        raise ValueError(f"no vehicle output CSV files found in {scenario}")

    run_output = output_root.joinpath(*scenario.relative_to(input_root).parent.parts)
    run_output.mkdir(parents=True, exist_ok=True)
    sent_attacks = load_sent_attacks(scenario / "attack_messages.csv")
    if sent_attacks is not None:
        sent_attacks.sort(key=lambda sent: sent["send_time_ns"])
    shared_dictionary = SharedPerceptionDictionary()
    count = 0
    benign_count = 0
    attack_count = 0
    written_vehicles: set[str] = set()
    for log in logs:
        vehicles, events = load_vehicle_log(log)
        vehicle_times = sorted(vehicles)
        if not vehicle_times:
            continue
        vehicle_ids = {vehicle["vehicle_id"] for vehicle in vehicles.values()}
        if len(vehicle_ids) != 1:
            raise ValueError(f"{log} contains records for multiple vehicles")
        vehicle_id = vehicle_ids.pop()
        if Path(vehicle_id).name != vehicle_id or vehicle_id in {"", ".", ".."}:
            raise ValueError(f"invalid vehicle ID {vehicle_id!r} in {log}")
        if vehicle_id in written_vehicles:
            raise ValueError(f"duplicate vehicle ID {vehicle_id!r} in {scenario}")
        written_vehicles.add(vehicle_id)

        cam_latest: dict[str, dict[str, Any]] = {}
        shared_latest: dict[str, dict[str, Any]] = {}
        spat_latest: dict[str, dict[str, Any]] = {}
        map_latest: dict[tuple[str, str], dict[str, Any]] = {}
        tl_latest = None
        vehicle_index = 0
        event_index = 0
        tick = vehicle_times[0]
        last_tick = vehicle_times[-1]
        current_vehicle = vehicles[vehicle_times[0]]
        records: list[dict[str, Any]] = []
        message_events, message_targets = message_event_stream(events, identifiers)
        message_index = 0
        sent_index = 0

        while tick <= last_tick:
            tick_messages = []
            while vehicle_index < len(vehicle_times) and vehicle_times[vehicle_index] <= tick:
                current_vehicle = vehicles[vehicle_times[vehicle_index]]
                vehicle_index += 1
            shared_events: dict[tuple[int, str], dict[tuple[str, str], dict[str, Any]]] = {}
            while event_index < len(events) and events[event_index][0] <= tick:
                event_time, kind, message = events[event_index]
                event_index += 1
                if kind == "MESSAGE":
                    tick_messages.append(message)
                elif kind == "CAM":
                    cam_latest[message["vehicle_id"]] = {
                        **message, "_received_at_ns": event_time,
                    }
                elif kind == "TL":
                    tl_latest = message
                elif kind == "TL_ABSENT":
                    tl_latest = None
                elif kind == "SHARED":
                    sender = message["vehicle_id"]
                    report_key = (message["signal_id"], message["incoming_lane"])
                    shared_events.setdefault((event_time, sender), {})[report_key] = message
                elif kind == "SPAT":
                    spat_latest[message["signal_id"]] = message
                elif kind == "MAP":
                    key = (message["intersection_id"], message["lane_id"])
                    map_latest[key] = message

            time = tick
            for (received_at, sender), reports in shared_events.items():
                shared_latest[sender] = {
                    "received_at_ns": received_at,
                    "reports": reports,
                }
            cam_latest = {
                sender: message for sender, message in cam_latest.items()
                if time - message["_received_at_ns"] <= cam_message_ttl_ns
            }
            shared_latest = {
                sender: snapshot for sender, snapshot in shared_latest.items()
                if time - snapshot["received_at_ns"] <= shared_perception_ttl_ns
            }
            label_index = bisect.bisect_right(label_times, time) - 1
            label = label_values[label_index] if label_index >= 0 else "BENIGN"
            if label == "BENIGN":
                benign_count += 1
            else:
                attack_count += 1
            current = {
                "cams": [
                    {key: value for key, value in cam_latest[sender].items()
                     if key != "_received_at_ns"}
                    for sender in sorted(cam_latest)
                ],
                "tl": tl_latest,
                "shared": [
                    {**report, "age_s": (time - snapshot["received_at_ns"]) / 1_000_000_000}
                    for sender in sorted(shared_latest)
                    for snapshot in (shared_latest[sender],)
                    for _, report in sorted(snapshot["reports"].items())
                ],
                "spats": [spat_latest[key] for key in sorted(spat_latest)],
                "received_messages": tick_messages,
            }
            map_snapshot = [map_latest[key] for key in sorted(map_latest)]
            record = build_record(
                run_id, time, current_vehicle, current, label, map_snapshot, identifiers,
                shared_dictionary,
            )
            arrival_start = message_index
            while (message_index < len(message_events)
                   and message_events[message_index]["receive_time_ns"] <= tick):
                message_index += 1
            record["message_events"] = message_events[arrival_start:message_index]
            sent_start = sent_index
            if sent_attacks is not None:
                while (sent_index < len(sent_attacks)
                       and sent_attacks[sent_index]["send_time_ns"] <= tick):
                    sent_index += 1
            record["targets"] = {
                "message_targets": message_targets[arrival_start:message_index],
                "sent_attacks": (sent_attacks[sent_start:sent_index]
                                 if sent_attacks is not None else None),
            }
            records.append(record)
            count += 1
            tick += INTERVAL_NS

        output_file = run_output / f"{identifiers.map('vehicle', vehicle_id)}.json"
        if message_index < len(message_events):
            tail_time = message_events[-1]["receive_time_ns"]
            sent_start = sent_index
            if sent_attacks is not None:
                while (sent_index < len(sent_attacks)
                       and sent_attacks[sent_index]["send_time_ns"] <= tail_time):
                    sent_index += 1
            tail = build_event_tail(
                run_id, identifiers.map("vehicle", vehicle_id), message_events[message_index:],
                message_targets[message_index:],
                sent_attacks[sent_start:sent_index] if sent_attacks is not None else None,
            )
            if tail is not None:
                records.append(tail)
        with output_file.open("w", encoding="utf-8") as destination:
            json.dump(records, destination, separators=(",", ":"), ensure_ascii=True)
            destination.write("\n")
    dictionary_file = run_output / SHARED_PERCEPTION_DICTIONARY
    temporary_dictionary = dictionary_file.with_suffix(".tmp")
    temporary_dictionary.write_text(
        json.dumps(shared_dictionary.payload(), separators=(",", ":"), ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    temporary_dictionary.replace(dictionary_file)
    return count, benign_count, attack_count


def has_processor_metadata(directory: Path) -> bool:
    dictionary = directory / SHARED_PERCEPTION_DICTIONARY
    try:
        value = json.loads(dictionary.read_text(encoding="utf-8"))
        if (isinstance(value, dict) and value.get("schema_version") == 2
                and all(isinstance(value.get(key), list)
                        for key in ("vehicles", "signals", "lanes", "perception_fields"))):
            return True
    except (OSError, ValueError):
        pass
    try:
        value = json.loads((directory / ".process_spade.json").read_text(encoding="utf-8"))
        return (isinstance(value, dict) and isinstance(value.get("signature"), dict)
                and isinstance(value.get("counts"), dict) and isinstance(value.get("outputs"), list))
    except (OSError, ValueError):
        return False


def replace_scenario_outputs(staged: Path, run_output: Path) -> None:
    """Replace processor-owned outputs while leaving other files untouched."""
    run_output.mkdir(parents=True, exist_ok=True)
    staged_names = {path.name for path in staged.iterdir() if path.is_file()}
    reserved = [path for path in run_output.iterdir()
                if path.is_file() and (VEHICLE_OUTPUT_PATTERN.fullmatch(path.name)
                                       or path.name == SHARED_PERCEPTION_DICTIONARY)]
    if reserved and not has_processor_metadata(run_output):
        raise ValueError(f"ambiguous existing processor filenames in {run_output}; move them before rerunning")
    (staged / SHARED_PERCEPTION_DICTIONARY).replace(run_output / SHARED_PERCEPTION_DICTIONARY)
    for path in staged.iterdir():
        if path.is_file():
            path.replace(run_output / path.name)
    for path in run_output.iterdir():
        if VEHICLE_OUTPUT_PATTERN.fullmatch(path.name) and path.name not in staged_names and path.is_file():
            path.unlink()
    (run_output / ".process_spade.json").unlink(missing_ok=True)


def remove_orphaned_outputs(output: Path, current_runs: set[Path]) -> None:
    """Remove processor-owned files for runs absent from the current input."""
    candidates: dict[Path, list[Path]] = defaultdict(list)
    for path in output.rglob("*"):
        if path.parent not in current_runs and path.is_file() and (
            VEHICLE_OUTPUT_PATTERN.fullmatch(path.name)
            or path.name in (SHARED_PERCEPTION_DICTIONARY, ".process_spade.json")
        ):
            candidates[path.parent].append(path)
    for directory, paths in candidates.items():
        if any(VEHICLE_OUTPUT_PATTERN.fullmatch(path.name) for path in paths) \
                and not has_processor_metadata(directory):
            raise ValueError(f"ambiguous existing processor filenames in {directory}; move them before rerunning")
    for directory, paths in candidates.items():
        if has_processor_metadata(directory):
            for path in paths:
                path.unlink()


def label_diagnostic(
    is_benign_run: bool, written: int, attack: int,
    expected_share: float | None, tolerance: float,
) -> str | None:
    if written == 0:
        return "no snapshot records"
    if is_benign_run:
        return "BENIGN run contains active attack labels" if attack else None
    if attack == 0:
        return "attack run has no active attack labels in observed snapshots"
    if expected_share is not None and abs(attack / written - expected_share) > tolerance:
        return f"expected attack share {expected_share:.1%} +/- {tolerance:.1%}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build 10 Hz, vehicle-centered SPADE JSON records from MOSAIC CSV logs."
    )
    parser.add_argument("--input", type=Path, default=ROOT / "data",
                        help="root directory containing generated scenario runs")
    parser.add_argument("--output", type=Path, default=ROOT / "processed" / "spade_records",
                        help="output directory for per-run, per-vehicle JSON files")
    parser.add_argument(
        "--expected-attack-share", type=float, default=None, metavar="FRACTION",
        help="optionally check attack runs against this expected active-label share",
    )
    parser.add_argument(
        "--split-tolerance", type=float, default=0.05, metavar="FRACTION",
        help="allowed deviation from --expected-attack-share (default: 0.05)",
    )
    parser.add_argument(
        "--strict-split", action="store_true",
        help="fail on label diagnostics, including an optional expected-share check",
    )
    parser.add_argument(
        "--message-ttl-seconds", "--cam-message-ttl-seconds",
        dest="cam_message_ttl_seconds", type=float, default=CAM_MESSAGE_TTL_SECONDS,
        metavar="SECONDS",
        help=f"discard CAM snapshots older than this (default: {CAM_MESSAGE_TTL_SECONDS:g}s)",
    )
    parser.add_argument(
        "--shared-perception-ttl-seconds", type=float,
        default=SHARED_PERCEPTION_TTL_SECONDS, metavar="SECONDS",
        help=(
            "discard shared-perception snapshots older than this "
            f"(default: {SHARED_PERCEPTION_TTL_SECONDS:g}s)"
        ),
    )
    args = parser.parse_args()
    input_root = args.input.expanduser().resolve()
    output = args.output.expanduser().resolve()
    if not input_root.is_dir():
        parser.error(f"input directory does not exist: {input_root}")
    scenarios = sorted(
        path.parent
        for path in input_root.rglob("attack_labels.csv")
        if path.parent.name == "csv"
        and "_stale" not in path.relative_to(input_root).parts
        and any(path.parent.glob("veh_*_veh_output.csv"))
    )
    if not scenarios:
        parser.error(f"no attack_labels.csv files found under {input_root}")
    if not math.isfinite(args.split_tolerance) or not 0 <= args.split_tolerance <= 1:
        parser.error("--split-tolerance must be a finite value in [0, 1]")
    if args.expected_attack_share is not None and (
        not math.isfinite(args.expected_attack_share) or not 0 <= args.expected_attack_share <= 1
    ):
        parser.error("--expected-attack-share must be a finite value in [0, 1]")
    if not math.isfinite(args.cam_message_ttl_seconds) or args.cam_message_ttl_seconds < 0:
        parser.error("--message-ttl-seconds must be a finite non-negative value")
    if (
        not math.isfinite(args.shared_perception_ttl_seconds)
        or args.shared_perception_ttl_seconds < 0
    ):
        parser.error("--shared-perception-ttl-seconds must be a finite non-negative value")
    if output == input_root or input_root in output.parents or output in input_root.parents:
        parser.error("input and output directories must not overlap")
    if output.exists() and not output.is_dir():
        parser.error(f"output path is not a directory: {output}")
    output.mkdir(parents=True, exist_ok=True)

    total = 0
    split_failures = 0
    current_runs: set[Path] = set()
    cam_message_ttl_ns = int(args.cam_message_ttl_seconds * 1_000_000_000)
    shared_perception_ttl_ns = int(args.shared_perception_ttl_seconds * 1_000_000_000)
    try:
        for scenario in scenarios:
            run_output = output.joinpath(*scenario.relative_to(input_root).parent.parts)
            current_runs.add(run_output)
            candidate = output
            for part in run_output.relative_to(output).parts:
                candidate = candidate / part
                if candidate.is_symlink():
                    raise ValueError(f"refusing to write through output symlink {candidate}")
            with tempfile.TemporaryDirectory(prefix=".spade-processing-", dir=output) as temporary:
                temporary_root = Path(temporary)
                written, benign, attack = process_scenario(
                    scenario, input_root, temporary_root, cam_message_ttl_ns,
                    shared_perception_ttl_ns,
                )
                staged = temporary_root.joinpath(*scenario.relative_to(input_root).parent.parts)
                replace_scenario_outputs(staged, run_output)
            total += written
            attack_share = attack / written if written else 0.0
            is_benign_run = scenario.parent.parent.parent.name.upper() == "BENIGN"
            diagnostic = label_diagnostic(
                is_benign_run, written, attack,
                args.expected_attack_share, args.split_tolerance,
            )
            print(
                f"{scenario}: {written} records; benign={benign}, attack={attack} "
                f"({attack_share:.1%} attack)",
                file=sys.stderr,
            )
            if diagnostic:
                split_failures += 1
                print(f"warning: {diagnostic}; observed {attack_share:.1%}", file=sys.stderr)
        remove_orphaned_outputs(output, current_runs)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Wrote {total} records to {output}", file=sys.stderr)
    if args.strict_split and split_failures:
        print(f"error: {split_failures} scenario(s) failed label diagnostics", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
