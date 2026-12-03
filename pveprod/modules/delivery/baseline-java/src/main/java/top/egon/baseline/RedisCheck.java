package top.egon.baseline;

import java.io.File;
import java.sql.SQLException;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import io.lettuce.core.RedisCommandExecutionException;
import io.lettuce.core.RedisURI;
import io.lettuce.core.SetArgs;
import io.lettuce.core.SslOptions;
import io.lettuce.core.SslVerifyMode;
import io.lettuce.core.cluster.ClusterClientOptions;
import io.lettuce.core.cluster.ClusterTopologyRefreshOptions;
import io.lettuce.core.cluster.RedisClusterClient;
import io.lettuce.core.cluster.SlotHash;
import io.lettuce.core.cluster.api.StatefulRedisClusterConnection;

import org.springframework.stereotype.Component;

@Component
final class RedisCheck implements AutoCloseable {
    private static final long TTL_SECONDS = 60;
    private final Postgres postgres;
    private final RedisClusterClient client;
    private StatefulRedisClusterConnection<String, String> connection;

    RedisCheck(Postgres postgres) {
        this.postgres = postgres;
        var seed = RedisURI.Builder.redis(RequiredEnv.get("REDIS_HOST"), 6379)
                .withSsl(true)
                .withVerifyPeer(SslVerifyMode.FULL)
                .withAuthentication(RequiredEnv.get("REDIS_USER"), RequiredEnv.get("REDIS_PASSWORD"))
                .withTimeout(Duration.ofSeconds(3))
                .build();
        client = RedisClusterClient.create(seed);
        client.setOptions(ClusterClientOptions.builder()
                .sslOptions(SslOptions.builder().jdkSslProvider()
                        .trustManager(new File(RequiredEnv.CA_CERT)).build())
                .topologyRefreshOptions(ClusterTopologyRefreshOptions.builder()
                        .enablePeriodicRefresh(Duration.ofSeconds(30))
                        .enableAllAdaptiveRefreshTriggers()
                        .build())
                .build());
    }

    private synchronized StatefulRedisClusterConnection<String, String> connection() {
        if (connection == null || !connection.isOpen()) {
            connection = client.connect();
        }
        return connection;
    }

    void verifyPing() {
        if (!"PONG".equals(connection().sync().ping())) {
            throw new IllegalStateException("Redis did not acknowledge PING");
        }
    }

    Map<String, Object> verifyCache() throws SQLException {
        var commands = connection().sync();
        var id = UUID.randomUUID();
        var first = "cache:baseline:{" + id + "-0}";
        int firstSlot = SlotHash.getSlot(first);
        var firstOwner = client.getPartitions().getPartitionBySlot(firstSlot);
        if (firstOwner == null) {
            throw new IllegalStateException("Redis cluster has no primary for the first slot");
        }

        String second = "";
        int secondSlot = -1;
        for (int attempt = 1; attempt <= 32; attempt++) {
            var candidate = "cache:baseline:{" + id + "-" + attempt + "}";
            int slot = SlotHash.getSlot(candidate);
            var partition = client.getPartitions().getPartitionBySlot(slot);
            if (partition != null && !firstOwner.getNodeId().equals(partition.getNodeId())) {
                second = candidate;
                secondSlot = slot;
                break;
            }
        }
        if (secondSlot == -1) {
            throw new IllegalStateException("Redis cluster did not expose two different primary shards");
        }

        var sourceValue = "baseline-" + id;
        postgres.insertCacheSource(id, sourceValue);
        try {
            commands.set(first, sourceValue, SetArgs.Builder.ex(TTL_SECONDS));
            commands.set(second, sourceValue, SetArgs.Builder.ex(TTL_SECONDS));
            if (!List.of(sourceValue, sourceValue).equals(commands.mget(first, second).stream()
                    .map(value -> value.getValue()).toList())) {
                throw new IllegalStateException("Cross-shard reads did not match the writes");
            }

            long firstTtl = commands.ttl(first);
            long secondTtl = commands.ttl(second);
            if (firstTtl <= 0 || firstTtl > TTL_SECONDS || secondTtl <= 0 || secondTtl > TTL_SECONDS) {
                throw new IllegalStateException("Redis cache TTL outside expected range");
            }
            if (commands.del(first) != 1 || commands.get(first) != null) {
                throw new IllegalStateException("Targeted cache eviction was not observed");
            }
            var refilled = postgres.cacheSource(id);
            commands.set(first, refilled, SetArgs.Builder.ex(TTL_SECONDS));
            if (!sourceValue.equals(commands.get(first))) {
                throw new IllegalStateException("Refilled cache did not match PostgreSQL");
            }
            try {
                commands.get("outside-baseline:" + id);
                throw new IllegalStateException("ACL allowed a key outside authorized prefixes");
            } catch (RedisCommandExecutionException error) {
                if (!error.getMessage().startsWith("NOPERM ")) {
                    throw error;
                }
            }
            return Map.of("status", "pass", "slots", List.of(firstSlot, secondSlot),
                    "ttlSeconds", List.of(firstTtl, secondTtl), "crossShardReadWrite", true,
                    "targetedEviction", true, "refilledFromPostgres", true, "aclDenied", true,
                    "tlsPeerVerified", true);
        } finally {
            try {
                commands.del(first, second);
            } finally {
                postgres.deleteProbe(id);
            }
        }
    }

    @Override
    public synchronized void close() {
        if (connection != null) {
            connection.close();
        }
        client.shutdown();
    }
}
