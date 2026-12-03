# Baseline Java 三信号验证

Java 启动使用 Spring Boot 的 Micrometer Tracing/OpenTelemetry 与 Prometheus Registry。应用在隔离的 `8081` 管理端口暴露 OpenMetrics。集群 Alloy 抓取 HTTP 直方图和 exemplar，应用经 Alloy OTLP HTTP 将 Span 发送到 Tempo。Loki 收集容器 JSON 日志，`trace_id`、`span_id` 保留在日志正文内。

`/api/stage12/trace-probe` 仅在请求带 `X-CNPL-Stage12-Probe: trace-drill` 时执行，同一个 HTTP Span 下依次从 PostgreSQL 备库读取会话状态、向 Redis 发送 PING、对 RabbitMQ 队列执行 passive declare。每个操作都有独立客户端 Span 和同 ID 日志。该入口使用既有 TLS 客户端和身份，返回状态及 Trace ID。旧的三个业务检查入口继续负责原有功能演练。

在 `admin` 用受控 Grafana 凭据执行以下入口。检查追踪上下文传播、同一 ID 的 Exemplar、Tempo HTTP/PG/Redis/RabbitMQ 亲子关系、四条 Loki JSON 日志及 Grafana 的三种数据源互跳设置。

```bash
python3 check-correlation.py test prod
```

测试环境通过保护分支 `dev` 的第 31 号流水线自动同步 v4。Grafana 三个数据源回读到 Exemplar `4862b31f06c94269b51ef9c46739fb39`、HTTP Span 及三个客户端子 Span，同一 Trace ID 对应四条 Loki 日志。缺少探针头的请求返回 `404`。 [测试流水线](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/31)

生产环境通过保护分支 `master` 的第 32 号流水线复用同一提交、Chart 和镜像摘要。10% 金丝雀通过只读依赖检查，经过 50% 后晋级。稳定副本 2/2 Ready，Gateway 权重 100/0。生产 Exemplar 为 `7f871ce2b503495df41518e5c494c470`，实测 12.844ms，带 `rollout_hash=5cc9d98b64`。 [生产流水线](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/32)

Grafana Explore 界面实测点击 08:26:56 AST 的生产延迟 Exemplar，再点击 `Query with Tempo`。Tempo 展示同一 Trace ID 下的 HTTP `13.22ms`、PostgreSQL `3.52ms`、Redis `2.30ms`、RabbitMQ `4.15ms` 四个 Span。展开 HTTP Span 并点击 `Related logs` 后，Loki 自动按同一 `trace_id` 查询并展示四条匹配日志。日志详情也显示同一 ID 的 Tempo 返回链接。浏览器验收经临时 SSH 回环只读转发接入现网 Grafana，上游校验内部 CA 和域名，验收后关闭转发。

两次验收 JSON 位于 `admin:~/.local/state/cnpl/pveprod-12-demo/`。v4 提交 `bb3d02ff0fe27dc681c2e858bae789195bd9224e`，镜像摘要 `sha256:5060a7e15ce3de70d3a6627f9c9fc24d9657ba1b9173eb9ea0c89914adfce953`，Chart `0.1.12` 摘要 `sha256:961758c900f24c3c3ec0c7dfac99c4e1081b3b8aadbf0fff0d0416f0661ab9af`。

## 受控发布与扩容验收

- `/api/stage12/release-probe` 要求 `X-CNPL-Stage12-Probe: release-drill`。健康版本返回 `200`。故障版本使用 `stage12.releaseProbeFailure` 只让此探针返回 `503`。
- `rollout.analysis.enabled` 在生产 Rollout 的 `10%` 步骤后插入 `baseline-java-prometheus` 分析，以当前 canary 模板哈希作为参数。健康首次发布完成后由第 12 阶段协调者开启。
- `/api/stage12/load` 要求 `X-CNPL-Stage12-Probe: load-drill` 及 `stage12.loadProbeEnabled`。生产由 GitOps 开启，单 Pod 同时执行一次最多约 `40ms` 的 CPU 操作。探针过载返回 `429`。
- `bash drills/release-drill fault <v4 完整 SHA>` 使用保护分支 `master` 触发故障发布。`bash drills/release-drill repeat <v5 完整 SHA>` 在安全中止后以 v6 重发同一个受控故障。`bash drills/release-drill recover <故障版本完整 SHA>` 执行 `git revert`，用新的不可变版本触发健康恢复。本次从 v6 回退得到 v7。恢复版本的 10% 分析期间继续送入已登记的健康探针样本，再用 `promote-healthy <版本> <镜像摘要>` 完成验收。

发布故障演练命令从 pveprod 根目录执行，源码见 [drills/release-drill](../../../drills/release-drill)；本目录保留 check-correlation.py 和 promote-healthy，不隐式运行演练。
