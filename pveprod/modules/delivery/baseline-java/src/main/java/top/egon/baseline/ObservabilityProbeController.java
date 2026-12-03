package top.egon.baseline;

import java.util.Map;
import java.util.concurrent.Semaphore;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
final class ObservabilityProbeController {
    private static final String HEADER = "X-CNPL-Stage12-Probe";
    private static final long LOAD_NANOS = 40_000_000L;

    private final ObservabilityProbe probe;
    private final boolean releaseProbeFailure;
    private final boolean loadProbeEnabled;
    private final Semaphore tracePermit = new Semaphore(1);
    private final Semaphore loadPermit = new Semaphore(1);

    ObservabilityProbeController(ObservabilityProbe probe,
            @Value("${baseline.stage12.release-probe-failure}") boolean releaseProbeFailure,
            @Value("${baseline.stage12.load-probe-enabled}") boolean loadProbeEnabled) {
        this.probe = probe;
        this.releaseProbeFailure = releaseProbeFailure;
        this.loadProbeEnabled = loadProbeEnabled;
    }

    @GetMapping("/api/stage12/trace-probe")
    ResponseEntity<Map<String, String>> trace(@RequestHeader(name = HEADER, defaultValue = "") String purpose) {
        if (!"trace-drill".equals(purpose)) {
            return ResponseEntity.notFound().build();
        }
        if (!tracePermit.tryAcquire()) {
            return ResponseEntity.status(HttpStatus.TOO_MANY_REQUESTS).build();
        }
        try {
            return ResponseEntity.ok(Map.of("status", "pass", "trace_id", probe.verify()));
        } catch (ObservabilityProbe.ProbeFailure failure) {
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(Map.of("status", "fail", "dependency", failure.getMessage()));
        } finally {
            tracePermit.release();
        }
    }

    @GetMapping("/api/stage12/release-probe")
    ResponseEntity<Void> release(@RequestHeader(name = HEADER, defaultValue = "") String purpose) {
        if (!"release-drill".equals(purpose)) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.status(releaseProbeFailure ? HttpStatus.SERVICE_UNAVAILABLE : HttpStatus.OK).build();
    }

    @GetMapping("/api/stage12/load")
    ResponseEntity<Void> load(@RequestHeader(name = HEADER, defaultValue = "") String purpose) {
        if (!loadProbeEnabled || !"load-drill".equals(purpose)) {
            return ResponseEntity.notFound().build();
        }
        if (!loadPermit.tryAcquire()) {
            return ResponseEntity.status(HttpStatus.TOO_MANY_REQUESTS).build();
        }
        try {
            long started = System.nanoTime();
            while (System.nanoTime() - started < LOAD_NANOS) {
                Thread.onSpinWait();
            }
            return ResponseEntity.ok().build();
        } finally {
            loadPermit.release();
        }
    }
}
