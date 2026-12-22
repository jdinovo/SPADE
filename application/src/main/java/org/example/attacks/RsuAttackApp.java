package org.example.attacks;

import org.eclipse.mosaic.lib.math.RandomNumberGenerator;
import org.example.RsuSpatApp;
import org.eclipse.mosaic.lib.util.scheduling.Event;

import java.util.Random;
import java.util.function.Consumer;
import java.util.Set;
import java.util.HashSet;

public abstract class RsuAttackApp extends RsuSpatApp {

    // Interval between attack scheduling (uses SPAT send interval by default)
    public static final long ATTACK_INTERVAL = SPAT_SEND_INTERVAL;
    private static final int BLOCK_SIZE = 5;
    private static final Scheduler.ScheduleProfile SCHEDULE =
            new Scheduler.ScheduleProfile(0, 50, 1, 4, 4, 16);

    /**
     * Optional inclusive attack window, expressed in scheduler ticks.
     * Return a negative value from either method to retain block-randomized scheduling.
     */
    protected long getAttackStartTick() {
        return -1;
    }

    protected long getAttackEndTick() {
        return -1;
    }

    private Scheduler scheduler;

    // Flag indicating an attack is in progress (set on the attack tick and cleared when control returns to benign)
    private volatile boolean attackInProgress = false;
    // SPaT is suppressed during attacks; MAP geometry remains available.
    private final Set<String> suppressedDuringAttack = new HashSet<>(Set.of("SPAT"));

    @Override
    public void onStartup() {
        super.onStartup();
        // disable the RSU's auto-scheduler from scheduling SPAT/MAP events; RsuAttackApp controls schedule
        // by overriding isAutoSchedulingEnabled() we prevent RsuSpatApp from re-adding events.
        // initialize and start scheduler
        getOs().getEventManager().addEvent(new Event(
                getOs().getSimulationTime() + MAP_SEND_INTERVAL, this, "MAP"
        ));
        scheduler = new Scheduler(this, ATTACK_INTERVAL, BLOCK_SIZE,
                getAttackStartTick(), getAttackEndTick(), this::onScheduledTick, getRandom(), SCHEDULE);
        scheduler.start();
    }

    @Override
    protected boolean isAutoSchedulingEnabled() {
        return false;
    }

    @Override
    public void processEvent(Event event) {
        Object resource = event.getResource();

        // If scheduler posted this event, forward to it
        if (resource instanceof Scheduler s && s == scheduler) {
            scheduler.handleEvent(event);
            return;
        }

        if ("MAP".equals(resource)) {
            super.broadcastMapMessage();
            getOs().getEventManager().addEvent(new Event(
                    getOs().getSimulationTime() + MAP_SEND_INTERVAL, this, "MAP"
            ));
            return;
        }

        // If an attack is in progress, suppress delegated events listed in suppressedDuringAttack
        if (attackInProgress && resource instanceof String id && suppressedDuringAttack.contains(id)) {
            getLog().debug("Suppressing event '{}' because an attack is in progress", id);
            return; // drop the event while attack is in progress
        }

        // Delegate other events to parent
        super.processEvent(event);
    }

    @Override
    protected void broadcastSpatMessage() {
        if (attackInProgress) {
            getLog().debug("Skipping SPAT broadcast because attack is in progress");
            return;
        }
        super.broadcastSpatMessage();
    }

    // Called by scheduler on every scheduled tick. Default behavior: perform attack or benign broadcast.
    protected void onScheduledTick(boolean isAttack) {
        long now = getOs().getSimulationTime();
        if (isAttack) {
            getLog().info("Scheduler triggered attack tick at {}", now);
            // mark that an attack has started; attackEnd() will be called on the next benign tick
            attackInProgress = true;
            attack();
        } else {
            // if we were in an attack previously, end it now before doing benign behavior
            if (attackInProgress) {
                getLog().info("Scheduler transitioning from attack to benign at {}", now);
                attackEnd();
                attackInProgress = false;
            }

            getLog().debug("Scheduler triggered benign tick at {}", now);
            super.broadcastSpatMessage();
        }
    }

    protected void stopAttackSchedule() {
        if (scheduler != null) scheduler.stop();
    }

    protected void startAttackSchedule() {
        if (scheduler == null) {
            scheduler = new Scheduler(this, ATTACK_INTERVAL, BLOCK_SIZE,
                    getAttackStartTick(), getAttackEndTick(), this::onScheduledTick, getRandom(), SCHEDULE);
        }
        scheduler.start();
    }

    @Override
    public void onShutdown() {
        stopAttackSchedule();
        if (attackInProgress) {
            attackEnd();
            attackInProgress = false;
        }
        super.onShutdown();
    }

    // Implemented by subclasses to perform the actual attack actions
    abstract void attack();

    // Called when an attack tick finishes and control returns to benign behavior
    protected abstract void attackEnd();

    // Static nested scheduler class so other apps in the same package can reuse it without a separate file.
    public static class Scheduler {
        private final org.eclipse.mosaic.fed.application.app.AbstractApplication<?> owner;
        private final long intervalNs;
        private final int blockSize;
        private final long attackStartTick;
        private final long attackEndTick;
        private final Consumer<Boolean> tickHandler;
        private final RandomNumberGenerator random;
        private final ScheduleProfile profile;

        private long tickNumber = 0;
        private int initialDelayTicks;
        private int remainingAttackTicks;
        private int remainingCooldownTicks;
        private Event scheduledEvent;
        private boolean running = false;

        public Scheduler(org.eclipse.mosaic.fed.application.app.AbstractApplication<?> owner,
                         long intervalNs,
                         int blockSize,
                         long attackStartTick,
                         long attackEndTick,
                         Consumer<Boolean> tickHandler,
                         RandomNumberGenerator random) {
            this(owner, intervalNs, blockSize, attackStartTick, attackEndTick,
                    tickHandler, random, new ScheduleProfile(0, 0, 1, 1, blockSize - 1, blockSize - 1));
        }

        public Scheduler(org.eclipse.mosaic.fed.application.app.AbstractApplication<?> owner,
                         long intervalNs,
                         int blockSize,
                         long attackStartTick,
                         long attackEndTick,
                         Consumer<Boolean> tickHandler,
                         RandomNumberGenerator random,
                         ScheduleProfile profile) {
            this.owner = owner;
            this.intervalNs = intervalNs;
            this.blockSize = Math.max(1, blockSize);
            if ((attackStartTick < 0) != (attackEndTick < 0)
                    || attackStartTick >= 0 && attackEndTick < attackStartTick) {
                throw new IllegalArgumentException("Attack start/end ticks must both be set and start <= end");
            }
            this.attackStartTick = attackStartTick;
            this.attackEndTick = attackEndTick;
            this.tickHandler = tickHandler;
            this.random = random;
            this.profile = profile;
        }

        public record ScheduleProfile(int initialDelayMinTicks,
                                     int initialDelayMaxTicks,
                                     int attackDurationMinTicks,
                                     int attackDurationMaxTicks,
                                     int cooldownMinTicks,
                                     int cooldownMaxTicks) {
            public ScheduleProfile {
                if (initialDelayMinTicks < 0 || initialDelayMaxTicks < initialDelayMinTicks
                        || attackDurationMinTicks < 1
                        || attackDurationMaxTicks < attackDurationMinTicks
                        || cooldownMinTicks < 0 || cooldownMaxTicks < cooldownMinTicks) {
                    throw new IllegalArgumentException("Invalid randomized attack schedule profile");
                }
            }
        }

        public void start() {
            if (running) return;
            tickNumber = 0;
            initialDelayTicks = random.nextInt(
                    profile.initialDelayMinTicks(), profile.initialDelayMaxTicks() + 1);
            remainingAttackTicks = 0;
            remainingCooldownTicks = 0;
            long scheduledTime = owner.getOs().getSimulationTime() + intervalNs;
            scheduledEvent = new Event(scheduledTime, owner, this);
            owner.getOs().getEventManager().addEvent(scheduledEvent);
            running = true;
            owner.getLog().info(
                    "Scheduler started: interval={}ns initialDelayTicks={} attackTicks={}..{} cooldownTicks={}..{}",
                    intervalNs, initialDelayTicks, profile.attackDurationMinTicks(),
                    profile.attackDurationMaxTicks(), profile.cooldownMinTicks(),
                    profile.cooldownMaxTicks());
        }

        public void stop() {
            if (!running) return;
            try {
//                owner.getOs().getEventManager().removeEvent(scheduledEvent);
            } catch (Throwable t) {
                // removeEvent may not be present; fall through and rely on running flag
            }
            scheduledEvent = null;
            running = false;
            owner.getLog().info("Scheduler stopped");
        }

        public void handleEvent(Event event) {
            if (!running) return;
            long now = owner.getOs().getSimulationTime();
            boolean isAttack;
            if (attackStartTick >= 0) {
                isAttack = tickNumber >= attackStartTick && tickNumber <= attackEndTick;
            } else if (initialDelayTicks > 0) {
                initialDelayTicks--;
                isAttack = false;
            } else if (remainingAttackTicks > 0) {
                remainingAttackTicks--;
                isAttack = true;
                if (remainingAttackTicks == 0) {
                    remainingCooldownTicks = random.nextInt(
                            profile.cooldownMinTicks(), profile.cooldownMaxTicks() + 1);
                }
            } else if (remainingCooldownTicks > 0) {
                remainingCooldownTicks--;
                isAttack = false;
            } else {
                isAttack = true;
                remainingAttackTicks = random.nextInt(
                        profile.attackDurationMinTicks(), profile.attackDurationMaxTicks() + 1) - 1;
                if (remainingAttackTicks == 0) {
                    remainingCooldownTicks = random.nextInt(
                            profile.cooldownMinTicks(), profile.cooldownMaxTicks() + 1);
                }
            }

            // Debug logging to diagnose unexpected attack frequency
            owner.getLog().debug("Scheduler tick: now={} owner={} tick={} isAttack={}",
                    now, owner.getOs().getId(), tickNumber, isAttack);

            tickHandler.accept(isAttack);

            tickNumber++;

            // schedule next at the exact interval
            scheduledEvent = new Event(now + intervalNs, owner, this);
            owner.getOs().getEventManager().addEvent(scheduledEvent);
        }
    }
}
