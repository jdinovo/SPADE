package org.example.attacks;

import org.eclipse.mosaic.fed.application.ambassador.simulation.communication.ReceivedV2xMessage;
import org.eclipse.mosaic.lib.objects.v2x.MessageRouting;
import org.example.AttackLogger;
import org.example.PerceivedTrafficLight;
import org.example.cpm.CoopPercepData;
import org.example.cpm.CoopPercepMessage;
import org.example.spat.enums.TrafficLightState;

import java.util.ArrayList;
import java.util.List;

public class SybilSpatApp extends StandaloneRsuAttackApp {

    private CoopPercepMessage templateCoopMessage;
    private final List<String> identities = new ArrayList<>();
    private final List<Double> northOffsets = new ArrayList<>();
    private final List<Double> eastOffsets = new ArrayList<>();
    private long identityStartTime;

    @Override
    public void onMessageReceived(ReceivedV2xMessage receivedV2xMessage) {
        if (receivedV2xMessage.getMessage() instanceof CoopPercepMessage cpm) {
            templateCoopMessage = cpm;
        }
    }

    @Override
    protected void attack() {
        if (templateCoopMessage == null) {
            return;
        }

        long now = getOs().getSimulationTime();
        AttackLogger.getInstance().startAttack("SYBIL", now);
        if (identities.isEmpty()) {
            identityStartTime = now;
            int count = getRandom().nextInt(1, 4);
            for (int i = 0; i < count; i++) {
                identities.add("veh_syb_" + getOs().getId() + "_" + i);
                northOffsets.add((getRandom().nextDouble() - 0.5) * 0.0001);
                eastOffsets.add((getRandom().nextDouble() - 0.5) * 0.0001);
            }
        }
        List<PerceivedTrafficLight> fakePerceptions = new ArrayList<>();
        for (PerceivedTrafficLight perception : templateCoopMessage.getContent().getPerceivedObjects()) {
            PerceivedTrafficLight fakePerception = perception.clone();
            switch (perception.getSignalState()) {
                case RED -> {
                    fakePerception.setSignalState(TrafficLightState.GREEN);
                    fakePerception.setOneHotState(new int[]{0, 0, 1});
                }
                case GREEN -> {
                    fakePerception.setSignalState(TrafficLightState.RED);
                    fakePerception.setOneHotState(new int[]{1, 0, 0});
                }
                default -> {
                }
            }
            fakePerceptions.add(fakePerception);
        }
        double elapsedSeconds = (now - identityStartTime) / 1_000_000_000.0;
        for (int i = 0; i < identities.size(); i++) {
            CoopPercepData fakeContent = new CoopPercepData(templateCoopMessage.getContent());
            fakeContent.setTimeStamp(now);
            fakeContent.setSourceVehicle(identities.get(i));
            fakeContent.setLatitude(fakeContent.getLatitude() + northOffsets.get(i)
                    + elapsedSeconds * 0.000002 * (i + 1));
            fakeContent.setLongitude(fakeContent.getLongitude() + eastOffsets.get(i));
            fakeContent.setPerceivedObjects(fakePerceptions);
            MessageRouting routing = getOs().getAdHocModule().createMessageRouting()
                    .broadcast().topological().singlehop().build();
            CoopPercepMessage fakeMessage = new CoopPercepMessage(routing, fakeContent);
            AttackLogger.getInstance().markMessageMalicious(String.valueOf(fakeMessage.getId()), "SYBIL");
            getOs().getAdHocModule().sendV2xMessage(fakeMessage);
            AttackLogger.getInstance().logAttackMessageSent(
                    String.valueOf(fakeMessage.getId()), now, "SYBIL");
        }
    }

    @Override
    protected void attackEnd() {
        AttackLogger.getInstance().stopAttack("SYBIL", getOs().getSimulationTime());
    }
}
