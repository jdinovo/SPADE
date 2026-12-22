package org.example.attacks;

import org.eclipse.mosaic.fed.application.ambassador.simulation.communication.ReceivedV2xMessage;
import org.eclipse.mosaic.lib.geo.GeoCircle;
import org.eclipse.mosaic.lib.objects.v2x.MessageRouting;
import org.example.AttackLogger;
import org.example.spat.FullSpatContent;
import org.example.spat.FullSpatm;
import org.example.spat.IntersectionMovement;
import org.example.spat.IntersectionState;
import org.example.spat.enums.TrafficLightState;

import java.util.ArrayList;
import java.util.List;
import java.util.function.DoubleSupplier;

public class ImpersonationSpatApp extends StandaloneRsuAttackApp {

    private FullSpatContent template;

    @Override
    public void onMessageReceived(ReceivedV2xMessage receivedV2xMessage) {
        if (receivedV2xMessage.getMessage() instanceof FullSpatm spatMessage) {
            template = spatMessage.getContent();
        }
    }

    @Override
    protected void attack() {
        if (template == null) {
            return;
        }

        int eligibleCount = countEligible(template.getIntersectionStateList());
        if (eligibleCount == 0) {
            AttackLogger.getInstance().stopAttack("IMPERSONATION", getOs().getSimulationTime());
            return;
        }
        int forcedChange = getRandom().nextInt(0, eligibleCount);
        double changedMovementFraction = 0.25 + getRandom().nextDouble() * 0.5;
        List<IntersectionState> stateList = alterStates(
                template.getIntersectionStateList(), forcedChange,
                changedMovementFraction, () -> getRandom().nextDouble());

        FullSpatContent content = new FullSpatContent(getOs().getSimulationTime(), stateList);
        AttackLogger.getInstance().startAttack("IMPERSONATION", getOs().getSimulationTime());
        MessageRouting routing = getOs().getAdHocModule().createMessageRouting()
                .broadcast()
                .geographical(new GeoCircle(getOs().getPosition(), 300))
                .singlehop()
                .build();
        FullSpatm message = new FullSpatm(routing, content);
        AttackLogger.getInstance().markMessageMalicious(String.valueOf(message.getId()), "IMPERSONATION");
        getOs().getAdHocModule().sendV2xMessage(message);
        AttackLogger.getInstance().logAttackMessageSent(
                String.valueOf(message.getId()), getOs().getSimulationTime(), "IMPERSONATION");
    }

    static int countEligible(List<IntersectionState> states) {
        int count = 0;
        for (IntersectionState state : states) {
            for (IntersectionMovement movement : state.getMovementList()) {
                if (movement.getState() == TrafficLightState.RED
                        || movement.getState() == TrafficLightState.GREEN) {
                    count++;
                }
            }
        }
        return count;
    }

    static List<IntersectionState> alterStates(
            List<IntersectionState> states, int forcedChange, double fraction, DoubleSupplier random) {
        int eligibleCount = countEligible(states);
        if (forcedChange < 0 || forcedChange >= eligibleCount) {
            throw new IllegalArgumentException("forced movement must be eligible");
        }
        int eligibleIndex = 0;
        List<IntersectionState> stateList = new ArrayList<>();
        for (IntersectionState state : states) {
            List<IntersectionMovement> movements = new ArrayList<>();
            for (IntersectionMovement movement : state.getMovementList()) {
                TrafficLightState falseState = movement.getState();
                if (falseState == TrafficLightState.RED || falseState == TrafficLightState.GREEN) {
                    boolean change = eligibleIndex == forcedChange
                            || random.getAsDouble() < fraction;
                    eligibleIndex++;
                    if (change) {
                        falseState = falseState == TrafficLightState.RED
                                ? TrafficLightState.GREEN : TrafficLightState.RED;
                    }
                }
                movements.add(new IntersectionMovement(
                        movement.getSignalId(), falseState, movement.getTime()));
            }
            stateList.add(new IntersectionState(state.getId(), state.getStatus(), movements));
        }

        return stateList;
    }

    @Override
    protected void attackEnd() {
        AttackLogger.getInstance().stopAttack("IMPERSONATION", getOs().getSimulationTime());
    }

    @Override
    public void onShutdown() {
        super.onShutdown();
        AttackLogger.getInstance().stopAttack("IMPERSONATION", getOs().getSimulationTime());
    }
}
