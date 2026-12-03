package top.egon.baseline;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.security.cert.CertificateFactory;
import java.sql.SQLException;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;

import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;

import com.rabbitmq.client.AMQP;
import com.rabbitmq.client.Channel;
import com.rabbitmq.client.Connection;
import com.rabbitmq.client.ConnectionFactory;
import com.rabbitmq.client.Delivery;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
final class RabbitCheck implements AutoCloseable {
    private static final Logger LOG = LoggerFactory.getLogger(RabbitCheck.class);
    private static final String EXCHANGE = "platform.events";
    private static final String QUEUE = "platform.events.main";
    private static final String DEAD_QUEUE = "platform.events.dlq";
    private static final String ROUTING_KEY = "event.accepted";
    private static final String TYPE = "baseline-check-v1";
    private static final byte[] VALID_BODY = "baseline-event-v1".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] INVALID_BODY = "baseline-invalid-v1".getBytes(StandardCharsets.US_ASCII);

    private final Postgres postgres;
    private final ConnectionFactory publisher;
    private final ConnectionFactory consumer;
    private volatile Connection consumerConnection;
    private volatile Channel consumerChannel;
    private volatile String consumerTag;
    private volatile boolean foreignDelivery;
    private volatile boolean closed;

    RabbitCheck(Postgres postgres) throws GeneralSecurityException, IOException {
        this.postgres = postgres;
        var tls = sslContext();
        this.publisher = factory(tls, "RABBIT_PUBLISHER");
        this.consumer = factory(tls, "RABBIT_CONSUMER");
    }

    private static ConnectionFactory factory(SSLContext tls, String role) {
        var factory = new ConnectionFactory();
        factory.setHost(RequiredEnv.get("RABBIT_HOST"));
        factory.setPort(5671);
        factory.setVirtualHost(RequiredEnv.get("RABBIT_VHOST"));
        factory.setUsername(RequiredEnv.get(role + "_USER"));
        factory.setPassword(RequiredEnv.get(role + "_PASSWORD"));
        factory.setConnectionTimeout(3000);
        factory.setHandshakeTimeout(5000);
        factory.setChannelRpcTimeout(5000);
        factory.setRequestedHeartbeat(10);
        factory.setAutomaticRecoveryEnabled(false);
        factory.useSslProtocol(tls);
        factory.enableHostnameVerification();
        return factory;
    }

    private static SSLContext sslContext() throws GeneralSecurityException, IOException {
        var trust = KeyStore.getInstance(KeyStore.getDefaultType());
        trust.load(null, null);
        try (var input = Files.newInputStream(Path.of(RequiredEnv.CA_CERT))) {
            var root = CertificateFactory.getInstance("X.509").generateCertificate(input);
            trust.setCertificateEntry("cnpl-root", root);
        }
        var managers = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        managers.init(trust);
        var context = SSLContext.getInstance("TLS");
        context.init(null, managers.getTrustManagers(), null);
        return context;
    }

    @Scheduled(fixedDelay = 3000)
    synchronized void ensureConsumption() {
        if (closed || foreignDelivery || ready()) {
            return;
        }
        stopConnection();
        try {
            consumerConnection = consumer.newConnection("baseline-consumer");
            consumerChannel = consumerConnection.createChannel();
            var channel = consumerChannel;
            channel.basicQos(1);
            consumerTag = channel.basicConsume(QUEUE, false,
                    (tag, delivery) -> consume(channel, tag, delivery),
                    tag -> {
                        consumerTag = null;
                        LOG.warn("Baseline consumer was cancelled by the broker");
                    });
            LOG.info("Baseline AMQPS manual-ack consumer ready");
        } catch (IOException | TimeoutException e) {
            stopConnection();
            LOG.warn("Baseline AMQPS consumer start failed ({})", e.getClass().getSimpleName());
        }
    }

    boolean ready() {
        var channel = consumerChannel;
        return !closed && !foreignDelivery && consumerTag != null && channel != null && channel.isOpen();
    }

    void verifyQueueExists() throws IOException, TimeoutException {
        var connection = consumerConnection;
        if (!ready() || connection == null || !connection.isOpen()) {
            throw new IOException("RabbitMQ consumer connection unavailable");
        }
        try (var channel = connection.createChannel()) {
            channel.queueDeclarePassive(QUEUE);
        }
    }

    private void consume(Channel channel, String tag, Delivery delivery) throws IOException {
        var deliveryTag = delivery.getEnvelope().getDeliveryTag();
        var props = delivery.getProperties();
        var id = parseEventId(props.getType(), props.getMessageId());
        if (id == null) {
            foreignDelivery = true;
            channel.basicCancel(tag);
            channel.basicNack(deliveryTag, false, true);
            LOG.error("A non-Baseline delivery was preserved; Baseline consumption is paused");
            return;
        }
        if (!Arrays.equals(VALID_BODY, delivery.getBody())) {
            channel.basicReject(deliveryTag, false);
            try {
                postgres.recordReject(id);
            } catch (SQLException error) {
                LOG.warn("Baseline poison evidence persistence failed (SQLSTATE {})", error.getSQLState());
            }
            return;
        }
        try {
            postgres.handleDelivery(id);
        } catch (SQLException e) {
            LOG.warn("Baseline event transaction failed (SQLSTATE {}); consumer will reconnect", e.getSQLState());
            // Closing the channel returns the unacknowledged event without a tight requeue loop.
            try {
                channel.abort();
            } catch (IOException abort) {
                e.addSuppressed(abort);
            }
            return;
        }
        channel.basicAck(deliveryTag, false);
        try {
            postgres.recordAck(id);
        } catch (SQLException error) {
            LOG.warn("Baseline ack evidence persistence failed (SQLSTATE {})", error.getSQLState());
        }
    }

    static UUID parseEventId(String type, String messageId) {
        if (!TYPE.equals(type) || messageId == null || messageId.length() != 36) {
            return null;
        }
        try {
            UUID id = UUID.fromString(messageId);
            return id.toString().equals(messageId) ? id : null;
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    Map<String, Object> verifyMessaging() throws IOException, TimeoutException, SQLException, InterruptedException {
        if (!ready()) {
            throw new IllegalStateException("AMQPS consumer is unavailable");
        }
        var event = UUID.randomUUID();
        var poison = UUID.randomUUID();
        var mandatory = UUID.randomUUID();
        try (var connection = publisher.newConnection("baseline-publisher");
             var channel = connection.createChannel()) {
            var returnId = new AtomicReference<String>();
            channel.addReturnListener(returned -> returnId.set(returned.getProperties().getMessageId()));
            channel.confirmSelect();
            publish(channel, ROUTING_KEY, event, VALID_BODY);
            publish(channel, ROUTING_KEY, event, VALID_BODY);
            publish(channel, ROUTING_KEY, poison, INVALID_BODY);
            channel.waitForConfirmsOrDie(5000);
            if (returnId.get() != null) {
                throw new IllegalStateException("A routable publish was returned");
            }

            publish(channel, "event.baseline-unbound", mandatory, VALID_BODY);
            channel.waitForConfirmsOrDie(5000);
            if (!mandatory.toString().equals(returnId.get())) {
                throw new IllegalStateException("Mandatory unroutable publish did not return");
            }
        }
        var deadline = System.nanoTime() + 10_000_000_000L;
        do {
            var evidence = postgres.deliveryEvidence(event, poison);
            if (evidence.complete()) {
                return Map.of("status", "pass", "publisherConfirms", true, "mandatoryReturn", true,
                        "deliveries", evidence.deliveries(), "acknowledgedAfterCommit", evidence.acknowledged(),
                        "effects", evidence.effects(), "idempotent", true, "poisonRejected", true,
                        "eventId", event, "poisonEventId", poison);
            }
            Thread.sleep(100);
        } while (System.nanoTime() < deadline);
        throw new IllegalStateException("Timed out waiting for ack, duplicate and poison rejection evidence");
    }

    private static void publish(Channel channel, String routingKey, UUID event, byte[] body) throws IOException {
        var properties = new AMQP.BasicProperties.Builder()
                .type(TYPE).contentType("application/octet-stream").messageId(event.toString()).deliveryMode(2).build();
        channel.basicPublish(EXCHANGE, routingKey, true, properties, body);
    }

    static void verifyDeadLetter(UUID expected) throws GeneralSecurityException, IOException, TimeoutException,
            InterruptedException {
        var replay = factory(sslContext(), "RABBIT_REPLAY");
        try (var connection = replay.newConnection("baseline-dlq-verification");
             var channel = connection.createChannel()) {
            var deadline = System.nanoTime() + 10_000_000_000L;
            int held = 0;
            do {
                var delivery = channel.basicGet(DEAD_QUEUE, false);
                if (delivery == null) {
                    Thread.sleep(100);
                    continue;
                }
                var properties = delivery.getProps();
                var event = parseEventId(properties.getType(), properties.getMessageId());
                if (event == null || ++held > 16) {
                    throw new IllegalStateException("DLQ verification stopped before acknowledging unrelated messages");
                }
                if (!expected.equals(event)) {
                    // Keep unmatched sample messages unacknowledged. Channel close returns them to the queue.
                    continue;
                }
                var headers = properties.getHeaders();
                if (headers == null || !(headers.get("x-death") instanceof List<?> deaths)
                        || deaths.stream().noneMatch(RabbitCheck::rejectedFromMain)) {
                    throw new IllegalStateException("Missing broker rejection metadata for the poison message");
                }
                channel.basicAck(delivery.getEnvelope().getDeliveryTag(), false);
                LOG.info("DLQ verified for Baseline event {} with x-death source {} and reason rejected", expected, QUEUE);
                return;
            } while (System.nanoTime() < deadline);
        }
        throw new IllegalStateException("Expected Baseline poison event was not found in the DLQ");
    }

    private static boolean rejectedFromMain(Object entry) {
        return entry instanceof Map<?, ?> death
                && QUEUE.equals(String.valueOf(death.get("queue")))
                && "rejected".equals(String.valueOf(death.get("reason")));
    }

    private void stopConnection() {
        var connection = consumerConnection;
        consumerTag = null;
        consumerChannel = null;
        consumerConnection = null;
        if (connection != null) {
            connection.abort(1000);
        }
    }

    @Override
    public synchronized void close() {
        closed = true;
        stopConnection();
    }
}
