package top.egon.baseline;

import io.micrometer.tracing.Span;
import io.micrometer.tracing.Tracer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

@Component
final class ObservabilityProbe {
    private static final Logger LOG = LoggerFactory.getLogger(ObservabilityProbe.class);

    private final Tracer tracer;
    private final Postgres postgres;
    private final RedisCheck redis;
    private final RabbitCheck rabbit;

    ObservabilityProbe(Tracer tracer, Postgres postgres, RedisCheck redis, RabbitCheck rabbit) {
        this.tracer = tracer;
        this.postgres = postgres;
        this.redis = redis;
        this.rabbit = rabbit;
    }

    String verify() throws ProbeFailure {
        Span request = tracer.currentSpan();
        if (request == null) {
            throw new ProbeFailure("http");
        }
        call(request, "postgresql.replica.read", "db.system.name", "postgresql", postgres::verifyReplicaRead);
        call(request, "redis.ping", "db.system.name", "redis", redis::verifyPing);
        call(request, "rabbitmq.queue.inspect", "messaging.system", "rabbitmq", rabbit::verifyQueueExists);
        LOG.info("Stage 12 dependency trace probe complete");
        return request.context().traceId();
    }

    private void call(Span request, String name, String systemKey, String system, Check action) throws ProbeFailure {
        Span span = tracer.spanBuilder().setParent(request.context()).name(name).kind(Span.Kind.CLIENT)
                .tag(systemKey, system).start();
        try (var scope = tracer.withSpan(span)) {
            try {
                action.run();
                LOG.info("Stage 12 probe {} succeeded", name);
            } catch (Exception error) {
                span.tag("error.type", error.getClass().getSimpleName());
                span.error(new IllegalStateException("Dependency probe failed"));
                LOG.warn("Stage 12 probe {} failed ({})", name, error.getClass().getSimpleName());
                throw new ProbeFailure(system);
            }
        } finally {
            span.end();
        }
    }

    @FunctionalInterface
    private interface Check {
        void run() throws Exception;
    }

    static final class ProbeFailure extends Exception {
        ProbeFailure(String dependency) {
            super(dependency);
        }
    }
}
