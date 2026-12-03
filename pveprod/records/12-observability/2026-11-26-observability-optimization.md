# 2026-11-26 生产可观测性优化

时间采用 AST。变更目标为 `pveprod-07-04`，操作前已通过 kube-system UID 核验目标。代码由 cloud-native-platform-lab 的提交构建，按提交归档部署至 admin，并同步到 Stellar-Enclosure 的 `infra-sre/pveprod` 工作副本。

## 发布与回滚

| 模块 | Git | 现网发布 | 回滚点 |
| --- | --- | --- | --- |
| 1. 采集与规则 | `7a10d83` | Prometheus 9 → 10。Alloy cluster、node textfile 和 Redis observer 按现有入口更新。 | Prometheus revision 9。Alloy cluster revision 9、Redis observer revision 1，以及基线 Git `d8a0c97` 的采集器。 |
| 2. 通知与自愈 | `feda10a` | Prometheus 10 → 11。Self-Heal deployment 2 → 3。 | Prometheus revision 10。先恢复授信版本的 Self-Heal 代码 ConfigMap，再回退 deployment；保留当前事件状态作审计。 |
| 3. Grafana | `4ad985a` | Grafana 2 → 3。Loki 和 Tempo 均保留 revision 2。 | Grafana revision 2 和发布前大盘 ConfigMap 快照。 |

admin 的 `/home/ops/.cnpl-observability-change-20261126/rollback/` 保存各基线。Grafana ConfigMap 快照 SHA-256 为 `15510c5d5a86db48c2c8c5a29ea4b6a1a6f6b57e42b395671b6b3394e82db45b`。Alloy 原配置、控制配置和 Deployment 快照单独留存。字段所有权恢复仅处理 Stage 13 遗留的 `config.alloy` 和 `config-sha256`，先核对原摘要、UID、resourceVersion 和其他字段。

## CNPG 授权证据

按 `pg-test → pg-app → pg-platform` 执行，每套核实主库和两台备库的数据库 ACL、新鲜采集指标以及原 SQL 探针后才进入下一套。

| 集群 | 主库 | 执行时间 | 核对 |
| --- | --- | --- | --- |
| `pg-test` | `pg-test-1` | 22:32:29 | 主备 3/3 |
| `pg-app` | `pg-app-1` | 22:33:48 | 主备 3/3 |
| `pg-platform` | `pg-platform-2` | 22:35:17 | 主备 3/3 |

唯一新增 ACL 为 `cnpg_metrics_exporter=c/app_owner`。既有应用角色的数据库 ACL、采集角色属性及表和 Schema 权限前后逐项一致。三套均有两台 streaming 备库，原 SQL 探针在复验时均为 1。三套 CR 的 UID 和 generation 在授权前后相同。九个原生 exporter 的 `cnpg_last_error` 和 `cnpg_collector_last_collection_error` 均为 0。相应回滚是按相同身份和目标在受控窗口逐套执行 `REVOKE CONNECT ON DATABASE app FROM cnpg_metrics_exporter`。原始 ACL 见 admin 证据目录的三组 `*-connect-before.json` 及 `*-connect-after.json`。

## 测试与现网验收

- 固定现网版本 Prometheus 3.16.0、Alertmanager/amtool 0.35.1。64 条规则通过 `promtool check rules`，12 个 `promtool test rules` 场景通过。Stage 12 渲染和 Stage 13 preview 使用同一规则装配器。Chart lint、`check-render.py`、镜像锁定和相关服务器端预检通过。
- `amtool check-config` 通过。离线验证 10 个路由、4 个模板和 20 个隔离 Alertmanager 抑制正反例。现网分别核对测试 DLQ、生产 DLQ 和 Watchdog 的路由。执行器 9 个测试通过。采集侧 11 个回归用例通过。
- Grafana `verify-backends.py` 确认三个数据源和七套大盘。`check-dashboards.py --match-source` 在实际数据上展开 600 条查询，0 失败。14 条有有效空表条件，33 条有低流量证明。两个环境在活跃告警表用 `env` 区分。现网金丝雀 `AnalysisTemplate.spec` 与发布前快照一致。
- 两个 Telegram 验收通知由真实 Prometheus 规则触发和恢复，接收者实测成功 2 次、失败 0 次。专用规则已经恢复为默认 inactive 表达式。现网 10/10 节点进入根分区容量规则，RabbitMQ 两套 StatefulSet 均以各自业务命名空间返回 3 Ready。
- 生产 Warning 用独立告警名和分组发送正常触发和恢复。触发请求约 22:42:53，10 分钟组窗口后恢复请求计数由 2 增至 3，失败仍为 0。其间的另一条 Warning 来自持续的生产 DLQ。测试 DLQ 路由为 `self-heal,discard`，生产为 `self-heal,telegram-warning`，心跳为 `watchdog`。
- `baseline-test` 的 gated Evicted 验收 Pod 在 33 秒内出现于原始 KSM 指标，41 秒内出现于规范化记录，45 秒进入 pending，347 秒进入 firing，368 秒由执行器删除。Stage 13 准入拒绝了缺少资源 requests 的首个验收清单，修补脚本见 `2fb5850`，准入策略原样生效。
- `demo-otel/check-correlation.py test prod` 通过。测试 trace `8a05e630d9c3c2ca45d624314cefc07c`，生产 trace `d046194c36e4cc7372013413c643d85c`。两边在 Grafana 的 Prometheus 代理读到 Exemplar，按同 ID 在 Tempo 回读 4 个 Span，并从 Loki 找到同 ID 的 4 条日志。

## 35 分钟连续观察

22:45:33 至 23:20:43，共 2110.1 秒、72 次采样。首条生产诊断回执已在计数基线中。

| 项目 | 观察结果 |
| --- | --- |
| Telegram 自愈回执 | 请求计数 1 → 1，失败 0。prod 与 test 的 DLQ 审计各有 2 次 `unchanged`。 |
| Webhook 与 Watchdog | 自愈 Webhook 实际请求增加 6 次，0 失败。Watchdog 成功请求增加 18 次，0 失败。采样时距上次心跳最长 106.426 秒，低于 180 秒超时门槛。 |
| PostgreSQL | 全程 9/9 scrape 正常，两种采集错误均为 0。 |
| RabbitMQ 与节点根分区 | 两组副本保持 3 Ready，DLQ 维持 1 / 3，10/10 根分区持续进入磁盘规则，水位最高约 50.4%。 |
| Stage 13 | 四条规则在所有采样中均为 healthy / inactive。 |

观察日志和执行器计数存于 admin 证据目录的 `observe-2110.jsonl` 与 `duplicate-executor-events.json`。

23:25:10 单独验收处置失败。等待既有冷却结束后，用不存在的验收队列走真实 Alertmanager → 执行器 → Alertmanager → Telegram 链路。执行器从 Prometheus 新鲜指标确认触发队列不存在，发出 1 条失败回执。Telegram 接收者实际请求由 1 增至 2，发送失败为 0。此条验收在观察窗口结束后执行。合成告警已解除，真实队列仍为 1 / 3。

## DLQ 处理边界

发布前的测试和生产队列深度分别为 1、3。

| 条目 | 已有证据 | ACK 资格 |
| --- | --- | --- |
| 测试最早 1 条 | 08:13:45 首批样本已存在。 | 事件 ID 和 headers 未确认。 |
| 生产最早 1 条 | 08:14 首批样本已存在。 | 事件 ID 和 headers 未确认。 |
| 生产后新增 2 条 | 深度在 11:17:45 和 11:44:30 增加。拒收与确认计数、Baseline 检查请求同向吻合，后一次是 Stage 13 worker01 复验。 | 来源有日志支持。待补齐逐条事件 ID 和 headers 后单独审批。 |

本次只读取指标、管理接口元数据和既有日志。逐条消息内容需要 broker 投递操作才能查看，当前没有可提交执行的 ACK 清单。
