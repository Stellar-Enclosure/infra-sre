# Baseline Java

A Spring Boot 4.2.0 and JDK 25 sample for the PVE Stage 11 delivery exercise. The CI builds and tests the application against the Nexus Maven group, then packages the executable JAR into the locked Temurin JRE image. The same digest runs the application workload and the Flyway PreSync Job.

## Checks

Use the corresponding Baseline TLS hostname and the trusted internal CA. The checks operate on generated sample IDs.

| Request | Result on success |
| --- | --- |
| `GET /api/version` | Release version, build commit, `podName` (`pod` is kept as an alias), and the public `banner` |
| `POST /api/checks/postgres` | Committed write, HNSW nearest-neighbor lookup, matching replica read, write and read TLS versions |
| `POST /api/checks/redis` | Two primary shards, observed TTLs, targeted eviction, refill from PostgreSQL and ACL denial |
| `POST /api/checks/rabbitmq` | Publisher confirms, mandatory return, two manual acknowledgments after commit, one business effect and the rejected poison event ID |

The RabbitMQ check uses the Stage 10 main queue and the publisher and consumer identities. From the pveprod source root, run `bash drills/verify-dlq <test|prod> <poisonEventId> <java-image@sha256>` on admin with the registered kubeconfig. The one-shot Job receives a temporary Secret for the separately scoped replay identity, matches the returned poison event ID and checks the broker's `x-death` metadata. The consumer requeues a foreign event and pauses, so this exercise needs its reserved application vhosts and queues free of unrelated test traffic.

## Deployment

Set `banner` in `root/baseline-gitops` under `values/test/java.json` or `values/prod/java.json`. The Helm workload passes it as `BASELINE_BANNER`, Spring resolves `baseline.banner` in `application.yml`, and `/api/version` returns the result. The application defaults to `Baseline Java` when the variable is absent.

The GitOps values select the Stage 10 instances and a Harbor digest for `baseline-test` or `baseline-prod`. The test environment uses a Deployment with one Service. Production uses a Rollout with stable and canary Services on port 8080. The Rollout updates the weights on the application HTTPRoute, pauses at 10% and 50%, and retains the stable replicas during both pauses. Actuator uses Pod port 8081. Each API replica can use up to four writer and two reader connections. At two replicas, the test surge allows 12 writer and six reader connections, and the production Rollout allows 16 writer and eight reader connections during overlap. The Flyway job can use up to two additional connections.

The migration Job uses the stage-specific `app_migrate` credential and sets the SQL role to `app_owner`. The runtime uses the separate `app_runtime` credential and performs no startup DDL. V1 adds sample tables and a vector index. It preserves the Stage 10 objects. For test fault injection, `migration.fail: true` adds a transactional SQL migration that deliberately fails. The Chart rejects this setting for production. Reverting an image and Chart keeps the existing schema and message format.

The source drill is managed in [drills/verify-dlq](../../../drills/verify-dlq); its replay authorization and temporary Secret/Job cleanup gates remain intact.
