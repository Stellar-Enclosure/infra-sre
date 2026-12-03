package top.egon.baseline;

import java.util.Map;
import java.util.concurrent.Semaphore;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.info.BuildProperties;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
final class CheckController {
    private static final Logger LOG = LoggerFactory.getLogger(CheckController.class);
    private final Semaphore checkPermit = new Semaphore(1);
    private final BuildProperties build;
    private final String banner;
    private final Postgres postgres;
    private final RedisCheck redis;
    private final RabbitCheck rabbit;

    CheckController(BuildProperties build, @Value("${baseline.banner}") String banner,
                    Postgres postgres, RedisCheck redis, RabbitCheck rabbit) {
        this.build = build;
        this.banner = banner;
        this.postgres = postgres;
        this.redis = redis;
        this.rabbit = rabbit;
    }

    @GetMapping("/api/version")
    Map<String, String> version() {
        var release = System.getenv().getOrDefault("BASELINE_VERSION", "");
        var podName = System.getenv().getOrDefault("POD_NAME", "unknown");
        return Map.of("version", release.isBlank() ? build.getVersion() : release,
                "commit", System.getenv().getOrDefault("BASELINE_COMMIT", "unknown"),
                "podName", podName, "pod", podName, "banner", banner);
    }

    @PostMapping("/api/checks/postgres")
    ResponseEntity<Map<String, Object>> postgres(
            @RequestHeader(name = "Sec-Fetch-Site", defaultValue = "same-origin") String site) {
        return run("postgres", site, postgres::verifyTransaction);
    }

    @PostMapping("/api/checks/redis")
    ResponseEntity<Map<String, Object>> redis(
            @RequestHeader(name = "Sec-Fetch-Site", defaultValue = "same-origin") String site) {
        return run("redis", site, redis::verifyCache);
    }

    @PostMapping("/api/checks/rabbitmq")
    ResponseEntity<Map<String, Object>> rabbit(
            @RequestHeader(name = "Sec-Fetch-Site", defaultValue = "same-origin") String site) {
        return run("rabbitmq", site, rabbit::verifyMessaging);
    }

    private ResponseEntity<Map<String, Object>> run(String check, String site, Check action) {
        if (!site.equals("same-origin")) {
            return failure(HttpStatus.FORBIDDEN, check, "Browser requests must use the Baseline origin");
        }
        if (!checkPermit.tryAcquire()) {
            return failure(HttpStatus.TOO_MANY_REQUESTS, check, "A check is already running on this replica");
        }
        try {
            return ResponseEntity.ok(action.run());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return failure(HttpStatus.SERVICE_UNAVAILABLE, check, "Check was interrupted");
        } catch (Exception e) {
            LOG.warn("Baseline {} check failed ({})", check, e.getClass().getSimpleName());
            return failure(HttpStatus.SERVICE_UNAVAILABLE, check, "Check failed. See the Baseline service log.");
        } finally {
            checkPermit.release();
        }
    }

    private static ResponseEntity<Map<String, Object>> failure(HttpStatus status, String check, String message) {
        return ResponseEntity.status(status).body(Map.of("status", "fail", "check", check, "message", message));
    }

    @FunctionalInterface
    private interface Check {
        Map<String, Object> run() throws Exception;
    }
}
