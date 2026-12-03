# 受控自愈与诊断回执

执行器只接受已鉴权的 Alertmanager Webhook，动作仍限定为 Demo 命名空间的终态 Evicted Pod 清理、四台 infra/worker 根分区的登记清理，以及两个数据命名空间的 DLQ 只读诊断。磁盘告警必须明确携带 `mountpoint=/`，其他挂载点继续告警并交人工判断。清理保持既有 UID/resourceVersion 前置条件、RBAC、准入和节点白名单。

## 去重与恢复

`stage12-self-heal-state` 保存每个动作/目标的冷却、失败计数、活动事件和最后成功发出的回执指纹。旧版 `failures/next` 状态兼容。活动事件以稳定对象标签及 `startsAt` 区分，收到匹配的恢复消息后结束该事件。延迟到达的旧恢复消息无法结束新事件。执行器重建后从同一 ConfigMap 继续去重。

DLQ 诊断只读取 120 秒内的新鲜 Prometheus 样本，以 namespace/vhost/queue 的 ready+unacked 数量组成稳定指纹。相同事件和相同结果再次到达时，仅写审计。内容变化、首次失败和失败后的成功会产生回执。触发队列从新鲜清单消失时记录失败，停止使用历史样本。诊断不读取消息或执行 ACK。

实际 Pod 清理以已删除的 Pod UID 列表作为结果指纹，删除零个 Pod只记审计。节点清理在事件内执行同一结果后抑制重复回执。动作继续使用 600 秒执行冷却，连续失败三次熔断，匹配的事件恢复后清除该目标的冷却和失败状态。回执发送失败保留未发送状态，在后续获准尝试时重发。执行器审计会记录 `detail` 和 `notification=changed/unchanged`。

回执带 `env`、`component=self-heal`、`action`、`result`，成功级别为 `info`，失败为 `warning`，处置内容放入 `description`。测试环境走测试静默分支，生产信息和失败回执走 `telegram-self-heal-receipt`，回执到期静默。原始告警的生产恢复通知由原始接收者处理。

## 验证与发布

- `python3 -B test-webhook.py` 验证跨周期持久去重、状态重载、内容变化、发送失败重试、旧恢复隔离、重新触发、熔断和根分区白名单。
- `../prometheus/check-notifications.py --amtool <锁定工具路径> --alertmanager <锁定工具路径>` 在 loopback 隔离进程中验证路由、抑制正反例和 Telegram 渲染，临时凭据和临时数据目录随验证结束清理。
- `./stage check` 做服务端预检，`./stage apply` 发布代码并等待执行器就绪。Alertmanager 同时使用 `send_resolved=true` 和无截断的逐对象 Webhook 分组。
- `./check-executor` 创建受控、未调度的终态 Pod，验证真实清理和冷却，以及权限、准入和非白名单拒绝。验收节点熔断 fixture 按 resourceVersion 和原值前置条件清理。

回退使用发布前保存的 Alertmanager Helm revision 和执行器代码/声明。状态新增字段可被原执行器忽略，回退保持状态 ConfigMap 的持久记录。发布和回退均重新检查 Watchdog、生产通知以及 Stage 13 备份规则。
