package org.example;

import java.io.BufferedWriter;
import java.io.FileWriter;
import java.io.IOException;
import java.nio.file.Path;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

public final class AttackLogger {

    private static final AttackLogger INSTANCE = new AttackLogger();

    private BufferedWriter writer;
    private BufferedWriter sentMessageWriter;
    private final Set<String> activeAttacks = Collections.synchronizedSet(new LinkedHashSet<>());
    private final Map<String, String> maliciousMessages = new ConcurrentHashMap<>();

//    private AttackLogger() {
//        try {
//            writer = new BufferedWriter(new FileWriter(CSV_PATH));
//            writer.write("simTimeNs,activeAttacks\n");
//            writer.flush();
//        } catch (IOException e) {
//            throw new RuntimeException("Could not open attack log CSV at " + CSV_PATH, e);
//        }
//    }

    public synchronized void init(Path outputDirectory) {
        if (writer != null) return; // already initialized, e.g. by another unit's onStartup
        Path csvPath = outputDirectory.resolve("attack_labels.csv").normalize();
        Path sentMessagePath = outputDirectory.resolve("attack_messages.csv").normalize();
        if (!csvPath.startsWith(outputDirectory) || !sentMessagePath.startsWith(outputDirectory)) {
            throw new IllegalArgumentException("Attack CSV path must remain inside " + outputDirectory);
        }
        try {
            writer = new BufferedWriter(new FileWriter(csvPath.toFile()));
            writer.write("simTimeNs,activeAttacks\n");
            sentMessageWriter = new BufferedWriter(new FileWriter(sentMessagePath.toFile()));
            sentMessageWriter.write("message_id,send_sim_time_ns,attack_type,attack_status\n");
            logTransition(0);
        } catch (IOException e) {
            throw new RuntimeException("Could not open attack log CSV at " + csvPath, e);
        }
    }

    public static AttackLogger getInstance() {
        return INSTANCE;
    }

    public void markMessageMalicious(String messageId, String attackType) {
        maliciousMessages.put(messageId, attackType);
    }

    public String getMessageAttack(String messageId) {
        return maliciousMessages.get(messageId);
    }

    public void startAttack(String attackType, long simTimeNs) {
        if (activeAttacks.add(attackType)) {
            logTransition(simTimeNs);
        }
    }

    public void stopAttack(String attackType, long simTimeNs) {
        if (activeAttacks.remove(attackType)) {
            logTransition(simTimeNs);
        }
    }

    public synchronized void logAttackMessageSent(String messageId, long simTimeNs, String attackType) {
        if (sentMessageWriter == null) {
            throw new IllegalStateException("AttackLogger must be initialized before logging sent messages");
        }
        try {
            sentMessageWriter.write(messageId + "," + simTimeNs + "," + attackType + ",SEND_API_RETURNED\n");
            sentMessageWriter.flush();
        } catch (IOException e) {
            throw new RuntimeException("Failed writing sent attack message row", e);
        }
    }

    public synchronized void tick(long simTimeNs) {
        writeRow(simTimeNs);
    }

    public synchronized void logTransition(long simTimeNs) {
        writeRow(simTimeNs);
    }

    private void writeRow(long simTimeNs) {
        String label = activeAttacks.isEmpty() ? "BENIGN" : String.join("|", activeAttacks);
        try {
            writer.write(simTimeNs + "," + label + "\n");
            writer.flush();
        } catch (IOException e) {
            throw new RuntimeException("Failed writing attack log row", e);
        }
    }

    public synchronized void close() {
        try {
            if (writer != null) writer.close();
            if (sentMessageWriter != null) sentMessageWriter.close();
        } catch (IOException ignored) { }
    }
}