package org.example.attacks;

import org.example.spat.IntersectionMovement;
import org.example.spat.IntersectionState;
import org.example.spat.enums.TrafficLightState;

import java.util.ArrayDeque;
import java.util.Deque;
import java.util.List;

public class AttackLogicTest {
    public static void main(String[] args) {
        replaySelectionDoesNotConsumeHistory();
        impersonationChangesAnEligibleMovement();
    }

    private static void replaySelectionDoesNotConsumeHistory() {
        ReplaySpatApp.CapturedMessage old = new ReplaySpatApp.CapturedMessage(null, 10);
        ReplaySpatApp.CapturedMessage newer = new ReplaySpatApp.CapturedMessage(null, 20);
        Deque<ReplaySpatApp.CapturedMessage> history = new ArrayDeque<>(List.of(old, newer));
        require(ReplaySpatApp.latestAtOrBefore(history, 25) == newer, "latest eligible capture");
        require(ReplaySpatApp.latestAtOrBefore(history, 15) == old, "older capture retained");
        require(ReplaySpatApp.latestAtOrBefore(history, 9) == null, "insufficient history");
        require(history.size() == 2, "selection must not consume captures");
    }

    private static void impersonationChangesAnEligibleMovement() {
        List<IntersectionState> states = List.of(new IntersectionState("i", null, List.of(
                new IntersectionMovement("1", TrafficLightState.RED, null),
                new IntersectionMovement("2", TrafficLightState.GREEN, null),
                new IntersectionMovement("3", TrafficLightState.YELLOW, null))));
        require(ImpersonationSpatApp.countEligible(states) == 2, "eligible movement count");
        List<IntersectionMovement> result = ImpersonationSpatApp.alterStates(
                states, 1, 0.25, () -> 1.0).get(0).getMovementList();
        require(result.get(0).getState() == TrafficLightState.RED, "unselected movement");
        require(result.get(1).getState() == TrafficLightState.RED, "forced movement changed");
        require(result.get(2).getState() == TrafficLightState.YELLOW, "ineligible movement");
        require(states.get(0).getMovementList().get(1).getState() == TrafficLightState.GREEN,
                "template unchanged");
        List<IntersectionState> ineligible = List.of(new IntersectionState("i", null, List.of(
                new IntersectionMovement("1", TrafficLightState.YELLOW, null))));
        require(ImpersonationSpatApp.countEligible(ineligible) == 0, "no eligible movements");
    }

    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
