package top.egon.baseline;

import java.util.UUID;

import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

class RabbitCheckTest {
    @Test
    void recognizesOnlyCanonicalBaselineEvents() {
        UUID id = UUID.randomUUID();
        assertThat(RabbitCheck.parseEventId("baseline-check-v1", id.toString())).isEqualTo(id);
        assertThat(RabbitCheck.parseEventId("other-app", id.toString())).isNull();
        assertThat(RabbitCheck.parseEventId("baseline-check-v1", null)).isNull();
        assertThat(RabbitCheck.parseEventId("baseline-check-v1", "0".repeat(36))).isNull();
    }

    @Test
    void verificationRequiresBothAcksAndExactlyOneBusinessEffect() {
        assertThat(new Postgres.DeliveryEvidence(2, 1, 1, true).complete()).isFalse();
        assertThat(new Postgres.DeliveryEvidence(2, 2, 2, true).complete()).isFalse();
        assertThat(new Postgres.DeliveryEvidence(2, 2, 1, false).complete()).isFalse();
        assertThat(new Postgres.DeliveryEvidence(2, 2, 1, true).complete()).isTrue();
    }
}
