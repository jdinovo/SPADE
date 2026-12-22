package org.example;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import org.eclipse.mosaic.lib.geo.GeoPoint;
import org.eclipse.mosaic.lib.math.Vector3d;
import org.eclipse.mosaic.lib.objects.trafficlight.TrafficLight;
import org.eclipse.mosaic.lib.objects.trafficlight.TrafficLightGroup;
import org.eclipse.mosaic.lib.objects.trafficlight.TrafficLightProgram;
import org.eclipse.mosaic.lib.objects.trafficlight.TrafficLightProgramPhase;
import org.eclipse.mosaic.lib.objects.v2x.V2xMessage;
import org.eclipse.mosaic.lib.objects.v2x.etsi.Cam;
import org.eclipse.mosaic.lib.objects.v2x.etsi.cam.AwarenessData;
import org.eclipse.mosaic.lib.objects.v2x.etsi.cam.RsuAwarenessData;
import org.eclipse.mosaic.lib.objects.v2x.etsi.cam.TrafficLightAwarenessData;
import org.eclipse.mosaic.lib.objects.v2x.etsi.cam.VehicleAwarenessData;
import org.example.cpm.CoopPercepData;
import org.example.cpm.CoopPercepMessage;
import org.example.intersection.GenericLane;
import org.example.intersection.IntersectionGeometry;
import org.example.intersection.LaneAttributes;
import org.example.intersection.LaneConnection;
import org.example.intersection.MapData;
import org.example.intersection.MapDataMessage;
import org.example.spat.FullSpatContent;
import org.example.spat.FullSpatm;
import org.example.spat.IntersectionMovement;
import org.example.spat.IntersectionState;
import org.example.spat.TimeChangeDetails;

import java.util.Base64;
import java.util.Map;
import java.util.TreeMap;

/** JSON representation of application-visible message content at receipt. */
final class MessageContent {
    private MessageContent() { }

    static JsonObject from(V2xMessage message) {
        if (message instanceof CoopPercepMessage shared) return shared(shared.getContent());
        if (message instanceof FullSpatm spat) return spat(spat.getContent());
        if (message instanceof MapDataMessage map) return map(map.getContent());
        if (message instanceof Cam cam) return cam(cam);
        return null;
    }

    private static JsonObject shared(CoopPercepData content) {
        JsonObject result = new JsonObject();
        result.addProperty("type", "CoopPercepMessage");
        result.addProperty("message_time", content.getTimeStamp());
        result.addProperty("vehicle_id", content.getSourceVehicle());
        result.add("latitude", number(content.getLatitude()));
        result.add("longitude", number(content.getLongitude()));
        JsonArray perceptions = new JsonArray();
        for (PerceivedTrafficLight item : content.getPerceivedObjects()) {
            JsonObject row = new JsonObject();
            row.addProperty("time", item.getTime());
            row.addProperty("signal_id", item.getTrafficLightId());
            row.add("pos_x", number(item.getPosX()));
            row.add("pos_y", number(item.getPosY()));
            row.addProperty("signal_state", text(item.getSignalState()));
            row.addProperty("incoming_lane", item.getIncomingLane());
            row.add("distance", number(item.getDistance()));
            row.add("angle_off_center", number(item.getAngleOffCenter()));
            if (item.getOneHotState() == null) {
                row.add("one_hot_state", JsonNull.INSTANCE);
            } else {
                JsonArray oneHot = new JsonArray();
                for (int value : item.getOneHotState()) oneHot.add(value);
                row.add("one_hot_state", oneHot);
            }
            row.add("camera_conf", number(item.getCameraConf()));
            row.add("cur_vis_score", number(item.getCurVisScore()));
            row.add("conf_vis_weighted", number(item.getConfVisWeighted()));
            row.add("position", vector(item.getPosition()));
            perceptions.add(row);
        }
        result.add("perceptions", perceptions);
        return result;
    }

    private static JsonObject spat(FullSpatContent content) {
        JsonObject result = new JsonObject();
        result.addProperty("type", "FullSpatm");
        result.addProperty("message_time", content.getTime());
        JsonArray intersections = new JsonArray();
        for (IntersectionState state : content.getIntersectionStateList()) {
            JsonObject intersection = new JsonObject();
            intersection.addProperty("intersection_id", state.getId());
            intersection.addProperty("status", text(state.getStatus()));
            JsonArray movements = new JsonArray();
            for (IntersectionMovement movement : state.getMovementList()) {
                JsonObject row = new JsonObject();
                row.addProperty("signal_id", movement.getSignalId());
                row.addProperty("signal_state", text(movement.getState()));
                TimeChangeDetails time = movement.getTime();
                if (time == null) {
                    row.add("timing", JsonNull.INSTANCE);
                } else {
                    JsonObject timing = new JsonObject();
                    timing.addProperty("start_time", time.getStartTime());
                    timing.addProperty("min_end_time", time.getMinEndTime());
                    timing.addProperty("max_end_time", time.getMaxEndTime());
                    timing.addProperty("likely_time", time.getLikelyTime());
                    timing.addProperty("confidence", time.getConfidence());
                    timing.addProperty("next_time", time.getNextTime());
                    row.add("timing", timing);
                }
                movements.add(row);
            }
            intersection.add("movements", movements);
            intersections.add(intersection);
        }
        result.add("intersections", intersections);
        return result;
    }

    private static JsonObject map(MapData content) {
        JsonObject result = new JsonObject();
        result.addProperty("type", "MapDataMessage");
        result.addProperty("message_time", content.getTimeStamp());
        JsonArray intersections = new JsonArray();
        for (IntersectionGeometry geometry : content.getIntersectionGeometryList()) {
            JsonObject intersection = new JsonObject();
            intersection.addProperty("intersection_id", geometry.getId());
            intersection.add("reference_position", position(geometry.getRefPoint()));
            JsonArray lanes = new JsonArray();
            for (Map.Entry<String, GenericLane> entry : new TreeMap<>(geometry.getLaneSet()).entrySet()) {
                GenericLane lane = entry.getValue();
                JsonObject row = new JsonObject();
                row.addProperty("map_key", entry.getKey());
                row.addProperty("lane_id", lane.getLaneId());
                LaneAttributes attributes = lane.getLaneAttributes();
                if (attributes == null) {
                    row.add("attributes", JsonNull.INSTANCE);
                } else {
                    JsonObject attrs = new JsonObject();
                    attrs.addProperty("directional_use", text(attributes.getDirectionalUse()));
                    attrs.addProperty("shared_with", text(attributes.getSharedWith()));
                    attrs.addProperty("lane_type", text(attributes.getLaneType()));
                    row.add("attributes", attrs);
                }
                JsonArray connections = new JsonArray();
                for (LaneConnection connection : lane.getConnectsTo()) {
                    JsonObject linked = new JsonObject();
                    linked.addProperty("connecting_lane", connection.getConnectingLane());
                    linked.addProperty("signal_id", connection.getSignalId());
                    connections.add(linked);
                }
                row.add("connections", connections);
                lanes.add(row);
            }
            intersection.add("lanes", lanes);
            intersections.add(intersection);
        }
        result.add("intersections", intersections);
        return result;
    }

    private static JsonObject cam(Cam cam) {
        JsonObject result = new JsonObject();
        result.addProperty("type", "Cam");
        result.addProperty("message_time", cam.getGenerationTime());
        result.addProperty("unit_id", cam.getUnitID());
        result.add("position", position(cam.getPosition()));
        byte[] tag = cam.getUserTaggedValue();
        result.addProperty("user_tag_base64", tag == null ? null : Base64.getEncoder().encodeToString(tag));
        AwarenessData data = cam.getAwarenessData();
        if (data == null) {
            result.add("awareness", JsonNull.INSTANCE);
        } else {
            JsonObject awareness = new JsonObject();
            if (data instanceof VehicleAwarenessData vehicle) {
                awareness.addProperty("type", "vehicle");
                awareness.addProperty("vehicle_class", text(vehicle.getVehicleClass()));
                awareness.add("length", number(vehicle.getLength()));
                awareness.add("width", number(vehicle.getWidth()));
                awareness.add("heading", number(vehicle.getHeading()));
                awareness.add("speed", number(vehicle.getSpeed()));
                awareness.addProperty("lane_index", vehicle.getLaneIndex());
                awareness.add("longitudinal_acceleration", number(vehicle.getLongitudinalAcceleration()));
                awareness.addProperty("direction", text(vehicle.getDirection()));
            } else if (data instanceof TrafficLightAwarenessData trafficLight) {
                awareness.addProperty("type", "traffic_light");
                awareness.addProperty("rsu_type", text(trafficLight.getRsuType()));
                awareness.add("traffic_light_group", trafficLightGroup(trafficLight.getTrafficLightGroup()));
            } else if (data instanceof RsuAwarenessData rsu) {
                awareness.addProperty("type", "rsu");
                awareness.addProperty("rsu_type", text(rsu.getRsuType()));
            } else {
                throw new IllegalArgumentException("Unsupported CAM awareness: " + data.getClass().getName());
            }
            result.add("awareness", awareness);
        }
        return result;
    }

    private static JsonElement trafficLightGroup(TrafficLightGroup group) {
        if (group == null) return JsonNull.INSTANCE;
        JsonObject result = new JsonObject();
        result.addProperty("group_id", group.getGroupId());
        JsonArray lights = new JsonArray();
        for (TrafficLight light : group.getTrafficLights()) {
            JsonObject row = new JsonObject();
            row.addProperty("index", light.getIndex());
            row.addProperty("incoming_lane", light.getIncomingLane());
            row.addProperty("outgoing_lane", light.getOutgoingLane());
            row.add("position", position(light.getPosition()));
            row.addProperty("current_state", text(light.getCurrentState()));
            lights.add(row);
        }
        result.add("traffic_lights", lights);
        JsonArray programs = new JsonArray();
        for (Map.Entry<String, TrafficLightProgram> entry : new TreeMap<>(group.getPrograms()).entrySet()) {
            TrafficLightProgram program = entry.getValue();
            JsonObject row = new JsonObject();
            row.addProperty("map_key", entry.getKey());
            row.addProperty("program_id", program.getProgramId());
            row.addProperty("current_phase_index", program.getCurrentPhaseIndex());
            JsonArray phases = new JsonArray();
            for (TrafficLightProgramPhase phase : program.getPhases()) {
                JsonObject phaseRow = new JsonObject();
                phaseRow.addProperty("index", phase.getIndex());
                phaseRow.addProperty("configured_duration", phase.getConfiguredDuration());
                phaseRow.addProperty("remaining_duration", phase.getRemainingDuration());
                JsonArray states = new JsonArray();
                phase.getStates().forEach(state -> states.add(text(state)));
                phaseRow.add("states", states);
                phases.add(phaseRow);
            }
            row.add("phases", phases);
            programs.add(row);
        }
        result.add("programs", programs);
        return result;
    }

    private static JsonElement position(GeoPoint point) {
        if (point == null) return JsonNull.INSTANCE;
        JsonArray result = new JsonArray();
        result.add(number(point.getLatitude()));
        result.add(number(point.getLongitude()));
        result.add(number(point.getAltitude()));
        return result;
    }

    private static JsonElement vector(Vector3d point) {
        if (point == null) return JsonNull.INSTANCE;
        double[] values = new double[3];
        point.toArray(values, 0);
        JsonArray result = new JsonArray();
        for (double value : values) result.add(number(value));
        return result;
    }

    private static JsonElement number(double value) {
        return Double.isFinite(value) ? new JsonPrimitive(value) : new JsonPrimitive(Double.toString(value));
    }

    private static String text(Object value) {
        return value == null ? null : value.toString();
    }
}
