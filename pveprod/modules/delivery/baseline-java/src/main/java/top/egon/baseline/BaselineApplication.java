package top.egon.baseline;

import java.util.List;
import java.util.UUID;

import org.flywaydb.core.Flyway;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication
@EnableScheduling
public class BaselineApplication {

    public static void main(String[] args) throws Exception {
        if (args.length == 1 && args[0].equals("--migrate")) {
            migrate();
            return;
        }
        if (args.length == 2 && args[0].equals("--verify-dlq")) {
            RabbitCheck.verifyDeadLetter(UUID.fromString(args[1]));
            return;
        }
        SpringApplication.run(BaselineApplication.class, args);
    }

    private static void migrate() {
        var locations = Boolean.parseBoolean(System.getenv("BASELINE_FAIL_MIGRATION"))
                ? List.of("classpath:db/migration", "classpath:db/failure")
                : List.of("classpath:db/migration");
        Flyway.configure()
                .dataSource(Postgres.jdbcUrl(RequiredEnv.get("PG_RW_HOST")),
                        RequiredEnv.get("PG_USER"), RequiredEnv.get("PG_PASSWORD"))
                .initSql("SET ROLE app_owner; SET lock_timeout TO '10s'; SET statement_timeout TO '45s'")
                .defaultSchema("app_data")
                .createSchemas(false)
                .table("baseline_flyway_history")
                // app_data already hosts Stage 10 tables. Version 0 keeps V1 pending on first run.
                .baselineVersion("0")
                .baselineOnMigrate(true)
                .cleanDisabled(true)
                .connectRetries(2)
                .locations(locations.toArray(String[]::new))
                .load().migrate();
    }
}
