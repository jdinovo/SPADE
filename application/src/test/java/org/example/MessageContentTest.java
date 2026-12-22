package org.example;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.eclipse.mosaic.lib.geo.GeoPoint;
import org.eclipse.mosaic.lib.enums.AdHocChannel;
import org.eclipse.mosaic.lib.enums.ProtocolType;
import org.eclipse.mosaic.lib.enums.RoutingType;
import org.eclipse.mosaic.lib.math.Vector3d;
import org.eclipse.mosaic.lib.objects.addressing.DestinationAddressContainer;
import org.eclipse.mosaic.lib.objects.addressing.NetworkAddress;
import org.eclipse.mosaic.lib.objects.addressing.SourceAddressContainer;
import org.eclipse.mosaic.lib.objects.v2x.etsi.Cam;
import org.eclipse.mosaic.lib.objects.v2x.etsi.CamContent;
import org.eclipse.mosaic.lib.objects.v2x.etsi.cam.VehicleAwarenessData;
import org.eclipse.mosaic.lib.objects.v2x.etsi.cam.TrafficLightAwarenessData;
import org.eclipse.mosaic.lib.objects.v2x.MessageRouting;
import org.eclipse.mosaic.lib.objects.trafficlight.TrafficLightGroup;
import org.example.cpm.CoopPercepData;
import org.example.cpm.CoopPercepMessage;
import org.example.intersection.GenericLane;
import org.example.intersection.IntersectionGeometry;
import org.example.intersection.LaneAttributes;
import org.example.intersection.LaneConnection;
import org.example.intersection.MapData;
import org.example.intersection.MapDataMessage;
import org.example.intersection.enums.LaneDirection;
import org.example.intersection.enums.LaneSharing;
import org.example.intersection.enums.LaneTypeAttribute;
import org.example.spat.FullSpatContent;
import org.example.spat.FullSpatm;
import org.example.spat.IntersectionMovement;
import org.example.spat.IntersectionState;
import org.example.spat.TimeChangeDetails;
import org.example.spat.enums.TrafficLightState;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class MessageContentTest {
    public static void main(String[] args) {
        NetworkAddress address = new NetworkAddress(new byte[]{1, 2, 3, 4});
        MessageRouting routing = new MessageRouting(
                new DestinationAddressContainer(RoutingType.values()[0], address,
                        AdHocChannel.values()[0], 1, null, ProtocolType.values()[0]),
                new SourceAddressContainer(address, "unit", GeoPoint.latLon(0, 0)));
        IntersectionMovement movement = new IntersectionMovement(
                "s", TrafficLightState.RED, new TimeChangeDetails(2, 3, 4, 5, 6, null));
        IntersectionState state = new IntersectionState("i", null, List.of(movement));
        JsonObject spat = MessageContent.from(new FullSpatm(routing, new FullSpatContent(1, List.of(state))));
        JsonObject intersection = spat.getAsJsonArray("intersections").get(0).getAsJsonObject();
        JsonObject timing = intersection.getAsJsonArray("movements").get(0).getAsJsonObject()
                .getAsJsonObject("timing");
        require(intersection.has("status") && intersection.get("status").isJsonNull(), "null status");
        require(timing.get("start_time").getAsLong() == 2 && timing.get("likely_time").getAsLong() == 5,
                "SPaT timing");
        require(timing.get("confidence").getAsInt() == 6 && timing.get("next_time").isJsonNull(),
                "SPaT confidence and null next time");
        JsonObject parsed = JsonParser.parseString(spat.toString()).getAsJsonObject()
                .getAsJsonArray("intersections").get(0).getAsJsonObject();
        require(parsed.has("status") && parsed.get("status").isJsonNull(), "serialized null status");

        PerceivedTrafficLight perception = new PerceivedTrafficLight(8, "signal", 1, 2,
                TrafficLightState.GREEN, "lane", 3, 4, new int[]{0, 0, 1}, 0.5, 0.6, 0.3,
                new Vector3d(7, 8, 9));
        JsonObject shared = MessageContent.from(new CoopPercepMessage(routing,
                new CoopPercepData(10, "vehicle", 11, 12, List.of(perception))));
        JsonObject report = shared.getAsJsonArray("perceptions").get(0).getAsJsonObject();
        require(report.get("time").getAsLong() == 8 && report.get("pos_x").getAsDouble() == 1,
                "perception source details");
        require(report.getAsJsonArray("position").get(2).getAsDouble() == 9, "perception vector");
        JsonObject empty = MessageContent.from(new CoopPercepMessage(routing,
                new CoopPercepData(10, "vehicle", 11, 12, List.of())));
        require(empty.get("vehicle_id").getAsString().equals("vehicle")
                && empty.getAsJsonArray("perceptions").isEmpty(), "empty shared sender");

        JsonObject map = MessageContent.from(new MapDataMessage(routing, new MapData(20, List.of(
                new IntersectionGeometry("junction", GeoPoint.latLon(1, 2, 3), new HashMap<>())))));
        JsonObject geometry = map.getAsJsonArray("intersections").get(0).getAsJsonObject();
        require(geometry.get("intersection_id").getAsString().equals("junction")
                && geometry.getAsJsonArray("lanes").isEmpty(), "empty MAP geometry");
        require(geometry.getAsJsonArray("reference_position").get(2).getAsDouble() == 3, "altitude");
        HashMap<String, GenericLane> lanes = new HashMap<>();
        lanes.put("map-key", new GenericLane("lane", new LaneAttributes(
                LaneDirection.values()[0], LaneSharing.values()[0], LaneTypeAttribute.values()[0]),
                List.of(new LaneConnection("out", "signal"))));
        JsonObject nonemptyMap = MessageContent.from(new MapDataMessage(routing, new MapData(20, List.of(
                new IntersectionGeometry("junction", GeoPoint.latLon(1, 2, 3), lanes)))));
        JsonObject lane = nonemptyMap.getAsJsonArray("intersections").get(0).getAsJsonObject()
                .getAsJsonArray("lanes").get(0).getAsJsonObject();
        require(lane.get("map_key").getAsString().equals("map-key")
                && lane.getAsJsonArray("connections").get(0).getAsJsonObject()
                .get("signal_id").getAsString().equals("signal"), "MAP lane and connection");

        VehicleAwarenessData awareness = new VehicleAwarenessData(null, 4, 2, 1);
        JsonObject cam = MessageContent.from(new Cam(routing, new CamContent(
                40, awareness, "v", GeoPoint.latLon(1, 2, 3), new byte[]{1, 2}), 0));
        require(cam.get("user_tag_base64").getAsString().equals("AQI="), "CAM tagged bytes");
        require(cam.getAsJsonObject("awareness").has("direction"), "CAM direction");
        JsonObject trafficCam = MessageContent.from(new Cam(routing, new CamContent(40,
                new TrafficLightAwarenessData(new TrafficLightGroup("group", Map.of(), List.of())),
                "rsu", GeoPoint.latLon(1, 2, 3), null), 0));
        require(trafficCam.getAsJsonObject("awareness").getAsJsonObject("traffic_light_group")
                .get("group_id").getAsString().equals("group"), "traffic-light awareness");
        if (args.length == 1 && args[0].equals("emit")) {
            for (JsonObject item : List.of(spat, shared, empty, map, nonemptyMap, cam, trafficCam)) {
                System.out.println(item);
            }
        }
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
