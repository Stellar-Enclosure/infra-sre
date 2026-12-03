package top.egon.baseline;

import java.sql.SQLException;

import org.springframework.boot.health.contributor.Health;
import org.springframework.boot.health.contributor.HealthIndicator;
import org.springframework.stereotype.Component;

@Component("baselineDependencies")
final class BaselineDependencies implements HealthIndicator {
    private final Postgres postgres;
    private final RabbitCheck rabbit;

    BaselineDependencies(Postgres postgres, RabbitCheck rabbit) {
        this.postgres = postgres;
        this.rabbit = rabbit;
    }

    @Override
    public Health health() {
        try {
            return rabbit.ready() && postgres.ready() ? Health.up().build() : Health.down().build();
        } catch (SQLException error) {
            return Health.down().build();
        }
    }
}
