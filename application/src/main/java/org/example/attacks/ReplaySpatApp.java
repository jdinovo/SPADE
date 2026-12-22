package org.example.attacks;

import org.eclipse.mosaic.fed.application.ambassador.simulation.communication.ReceivedV2xMessage;
import org.eclipse.mosaic.lib.geo.GeoCircle;
import org.eclipse.mosaic.lib.objects.v2x.MessageRouting;
import org.example.AttackLogger;
import org.example.spat.FullSpatContent;
import org.example.spat.FullSpatm;

import java.util.ArrayDeque;
import java.util.Deque;
import java.util.Iterator;

public class ReplaySpatApp extends StandaloneRsuAttackApp {

    private static final long HISTORY_NS = 61 * org.eclipse.mosaic.rti.TIME.SECOND;
    private static final int MAX_CAPTURES = 20_000;
    private final Deque<CapturedMessage> captureBuffer = new ArrayDeque<>();

    @Override
    public void onMessageReceived(ReceivedV2xMessage receivedV2xMessage) {
        if (receivedV2xMessage.getMessage() instanceof FullSpatm spatMessage) {
            long now = getOs().getSimulationTime();
            captureBuffer.addLast(new CapturedMessage(spatMessage.getContent(), now));
            while (!captureBuffer.isEmpty() && (captureBuffer.size() > MAX_CAPTURES
                    || captureBuffer.peekFirst().captureTimeNs < now - HISTORY_NS)) {
                captureBuffer.removeFirst();
            }
        }
    }

    @Override
    protected void attack() {
        long now = getOs().getSimulationTime();
        long replayAgeNs = getRandom().nextInt(5, 61) * org.eclipse.mosaic.rti.TIME.SECOND;
        long cutoff = now - replayAgeNs;
        while (!captureBuffer.isEmpty()
                && captureBuffer.peekFirst().captureTimeNs < now - HISTORY_NS) {
            captureBuffer.removeFirst();
        }
        CapturedMessage capture = latestAtOrBefore(captureBuffer, cutoff);
        if (capture == null) {
            AttackLogger.getInstance().stopAttack("REPLAY", now);
            getLog().debug("No captured SPaT available for requested replay age {}ns", replayAgeNs);
            return;
        }

        AttackLogger.getInstance().startAttack("REPLAY", now);
        MessageRouting routing = getOs().getAdHocModule().createMessageRouting()
                .broadcast()
                .geographical(new GeoCircle(getOs().getPosition(), 300))
                .singlehop()
                .build();
        FullSpatm replayed = new FullSpatm(routing, capture.payload);
        AttackLogger.getInstance().markMessageMalicious(String.valueOf(replayed.getId()), "REPLAY");
        getOs().getAdHocModule().sendV2xMessage(replayed);
        AttackLogger.getInstance().logAttackMessageSent(
                String.valueOf(replayed.getId()), now, "REPLAY");
    }

    @Override
    protected void attackEnd() {
        AttackLogger.getInstance().stopAttack("REPLAY", getOs().getSimulationTime());
    }

    static CapturedMessage latestAtOrBefore(Deque<CapturedMessage> captures, long cutoff) {
        Iterator<CapturedMessage> iterator = captures.descendingIterator();
        while (iterator.hasNext()) {
            CapturedMessage capture = iterator.next();
            if (capture.captureTimeNs <= cutoff) {
                return capture;
            }
        }
        return null;
    }

    record CapturedMessage(FullSpatContent payload, long captureTimeNs) {
    }
}
