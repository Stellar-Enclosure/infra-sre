package top.egon.baseline;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.Map;
import java.util.UUID;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;

import org.springframework.stereotype.Component;

@Component
final class Postgres implements AutoCloseable {
    private final HikariDataSource writer = pool("baseline-write", "PG_RW_HOST", 4, false);
    private final HikariDataSource reader = pool("baseline-read", "PG_RO_HOST", 2, true);

    static String jdbcUrl(String host) {
        return jdbcUrl(host, false, 60);
    }

    void verifyReplicaRead() throws SQLException {
        try (var connection = reader.getConnection()) {
            checkSession(connection, true);
        }
    }

    private static String jdbcUrl(String host, boolean readOnly, int socketTimeout) {
        var target = readOnly ? "secondary" : "primary";
        return "jdbc:postgresql://" + host + ":5432/app?sslmode=verify-full&sslrootcert="
                + RequiredEnv.CA_CERT + "&connectTimeout=3&socketTimeout=" + socketTimeout
                + "&targetServerType=" + target + "&ApplicationName=baseline-java";
    }

    private static HikariDataSource pool(String name, String host, int limit, boolean readOnly) {
        var config = new HikariConfig();
        config.setPoolName(name);
        config.setJdbcUrl(jdbcUrl(RequiredEnv.get(host), readOnly, 8));
        config.setUsername(RequiredEnv.get("PG_USER"));
        config.setPassword(RequiredEnv.get("PG_PASSWORD"));
        config.setMaximumPoolSize(limit);
        config.setMinimumIdle(0);
        config.setConnectionTimeout(2500);
        config.setValidationTimeout(1500);
        config.setInitializationFailTimeout(-1);
        config.setReadOnly(readOnly);
        return new HikariDataSource(config);
    }

    Map<String, Object> verifyTransaction() throws SQLException, InterruptedException {
        var id = UUID.randomUUID();
        var embedding = "[" + (id.getMostSignificantBits() & 65535)
                + "," + ((id.getMostSignificantBits() >>> 16) & 65535)
                + "," + (id.getLeastSignificantBits() & 65535) + "]";
        String writeTls;
        try {
            try (var connection = writer.getConnection()) {
                connection.setAutoCommit(false);
                try {
                    writeTls = checkSession(connection, false);
                    insertProbe(connection, id, "postgres-transaction", embedding);
                    checkVector(connection, id, embedding);
                    connection.commit();
                } catch (SQLException | RuntimeException e) {
                    connection.rollback();
                    throw e;
                }
            }
            var readTls = awaitReplica(id, "postgres-transaction");
            return Map.of("status", "pass", "transactionCommitted", true, "vectorHnsw", true,
                    "replicaRead", true, "writerTls", writeTls, "readerTls", readTls, "eventId", id);
        } finally {
            deleteProbe(id);
        }
    }

    String awaitReplica(UUID id, String expectedValue) throws SQLException, InterruptedException {
        var end = System.nanoTime() + 5_000_000_000L;
        do {
            try (var connection = reader.getConnection()) {
                String tls = checkSession(connection, true);
                try (var statement = connection.prepareStatement("SELECT value FROM app_data.baseline_probe WHERE id = ?")) {
                    statement.setObject(1, id);
                    try (var result = statement.executeQuery()) {
                        if (result.next() && expectedValue.equals(result.getString(1))) {
                            return tls;
                        }
                    }
                }
            }
            Thread.sleep(100);
        } while (System.nanoTime() < end);
        throw new IllegalStateException("Replica did not expose the committed row within 5 seconds");
    }

    private static String checkSession(Connection connection, boolean replica) throws SQLException {
        try (var statement = connection.createStatement();
             var result = statement.executeQuery("""
                     SELECT pg_is_in_recovery(), current_user, ssl, version,
                            has_schema_privilege(current_user, 'app_data', 'CREATE')
                       FROM pg_stat_ssl WHERE pid = pg_backend_pid()
                     """)) {
            if (!result.next() || result.getBoolean(1) != replica || !"app_runtime".equals(result.getString(2))
                    || !result.getBoolean(3) || result.getBoolean(5)) {
                throw new IllegalStateException("PostgreSQL writer/replica, TLS or role check failed");
            }
            return result.getString(4);
        }
    }

    private static void checkVector(Connection connection, UUID id, String embedding) throws SQLException {
        try (var statement = connection.createStatement()) {
            // Force the index for this small synthetic fixture so the check proves HNSW is usable.
            statement.execute("SET LOCAL enable_seqscan = off");
        }
        var sql = "SELECT id FROM app_data.baseline_probe ORDER BY embedding OPERATOR(public.<->) ?::public.vector LIMIT 1";
        try (var statement = connection.prepareStatement("EXPLAIN (COSTS OFF) " + sql)) {
            statement.setString(1, embedding);
            boolean indexed = false;
            try (var plan = statement.executeQuery()) {
                while (plan.next()) {
                    indexed |= plan.getString(1).contains("Index Scan using baseline_probe_hnsw");
                }
            }
            if (!indexed) {
                throw new IllegalStateException("The vector query did not use baseline_probe_hnsw");
            }
        }
        try (var statement = connection.prepareStatement(sql)) {
            statement.setString(1, embedding);
            try (var result = statement.executeQuery()) {
                if (!result.next() || !id.equals(result.getObject(1, UUID.class))) {
                    throw new IllegalStateException("Vector nearest-neighbor result differs from the inserted vector");
                }
            }
        }
    }

    private static void insertProbe(Connection connection, UUID id, String value, String embedding)
            throws SQLException {
        try (var statement = connection.prepareStatement(
                "INSERT INTO app_data.baseline_probe (id, value, embedding) VALUES (?, ?, ?::public.vector)")) {
            statement.setObject(1, id);
            statement.setString(2, value);
            statement.setString(3, embedding);
            statement.executeUpdate();
        }
    }

    void insertCacheSource(UUID id, String value) throws SQLException {
        try (var connection = writer.getConnection()) {
            insertProbe(connection, id, value, "[0,0,0]");
        }
    }

    String cacheSource(UUID id) throws SQLException {
        try (var connection = writer.getConnection();
             var statement = connection.prepareStatement("SELECT value FROM app_data.baseline_probe WHERE id = ?")) {
            statement.setObject(1, id);
            try (var result = statement.executeQuery()) {
                if (!result.next()) {
                    throw new IllegalStateException("Missing synthetic cache source");
                }
                return result.getString(1);
            }
        }
    }

    void deleteProbe(UUID id) throws SQLException {
        try (var connection = writer.getConnection();
             var statement = connection.prepareStatement("DELETE FROM app_data.baseline_probe WHERE id = ?")) {
            statement.setObject(1, id);
            statement.executeUpdate();
        }
    }

    void handleDelivery(UUID id) throws SQLException {
        try (var connection = writer.getConnection()) {
            connection.setAutoCommit(false);
            try (var inbox = connection.prepareStatement("""
                         INSERT INTO app_data.baseline_event_inbox (id, deliveries) VALUES (?, 1)
                         ON CONFLICT (id) DO UPDATE SET deliveries = baseline_event_inbox.deliveries + 1
                         RETURNING deliveries
                         """);
                 var effect = connection.prepareStatement("INSERT INTO app_data.baseline_event_effect (id) VALUES (?)")) {
                inbox.setObject(1, id);
                try (var result = inbox.executeQuery()) {
                    if (!result.next()) {
                        throw new SQLException("Missing inbox delivery count");
                    }
                    if (result.getInt(1) == 1) {
                        effect.setObject(1, id);
                        effect.executeUpdate();
                    }
                }
                connection.commit();
            } catch (SQLException | RuntimeException e) {
                connection.rollback();
                throw e;
            }
        }
    }

    void recordReject(UUID id) throws SQLException {
        try (var connection = writer.getConnection();
             var statement = connection.prepareStatement(
                     "INSERT INTO app_data.baseline_event_reject (id) VALUES (?) ON CONFLICT DO NOTHING")) {
            statement.setObject(1, id);
            statement.executeUpdate();
        }
    }

    void recordAck(UUID id) throws SQLException {
        try (var connection = writer.getConnection();
             var statement = connection.prepareStatement(
                     "UPDATE app_data.baseline_event_inbox SET acknowledged = acknowledged + 1 WHERE id = ?")) {
            statement.setObject(1, id);
            statement.executeUpdate();
        }
    }

    record DeliveryEvidence(int deliveries, int acknowledged, int effects, boolean rejected) {
        boolean complete() {
            return deliveries >= 2 && acknowledged >= 2 && effects == 1 && rejected;
        }
    }

    DeliveryEvidence deliveryEvidence(UUID id, UUID poisonId) throws SQLException {
        try (var connection = writer.getConnection();
             var statement = connection.prepareStatement("""
                       SELECT COALESCE(inbox.deliveries, 0), COALESCE(inbox.acknowledged, 0),
                              (SELECT count(*) FROM app_data.baseline_event_effect WHERE id = ?),
                              EXISTS (SELECT 1 FROM app_data.baseline_event_reject WHERE id = ?)
                         FROM (VALUES (?::uuid)) AS probe(id)
                         LEFT JOIN app_data.baseline_event_inbox AS inbox ON inbox.id = probe.id
                       """)) {
            statement.setObject(1, id);
            statement.setObject(2, poisonId);
            statement.setObject(3, id);
            try (var result = statement.executeQuery()) {
                if (!result.next()) {
                    throw new SQLException("Missing messaging evidence");
                }
                return new DeliveryEvidence(result.getInt(1), result.getInt(2), result.getInt(3), result.getBoolean(4));
            }
        }
    }

    boolean ready() throws SQLException {
        try (var connection = writer.getConnection(); var statement = connection.createStatement();
             var result = statement.executeQuery("SELECT to_regclass('app_data.baseline_probe') IS NOT NULL")) {
            return result.next() && result.getBoolean(1);
        }
    }

    @Override
    public void close() {
        reader.close();
        writer.close();
    }
}
