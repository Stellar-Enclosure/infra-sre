# 第 13 步灾备监控

admin 的系统单元将最近成功时间、尝试时间、耗时、体积与失败状态写入 Stage 12 Alloy 的 textfile 采集路径。集群 Alloy 抓取 Velero 与校验清理服务的指标，最近已验证的备份时间保存在 Velero 命名空间内的受控 ConfigMap。监控规则依据已验证时间计算 26 小时阈值。 [主机灾备](../dr-backup/) · [Velero](../velero/)

两条备份链通过恢复验收后，在 admin 执行 `./install-rules preview`，检查 Stage 12 当前规则与已部署 Helm 值一致，并使用原部署的 `promtool` 校验候选。执行 `./install-rules apply` 写入锁定的 Prometheus Chart release。升级成功并收敛后执行 `./verify`，确认所有四条规则健康和当前两条备份链指标满足阈值。Critical 告警走 Stage 12 Alertmanager 的 `telegram-critical`，沿用受控 Secret 与既有网络策略。 [Stage 12 Alertmanager](../../observability/prometheus/README.md)

恢复 Stage 12 Helm release 后，重新应用本规则组。回退本次规则安装时参考 `install-rules` 打印的原 Helm revision，再复核 Stage 12 入口与规则。

本入口与 Stage 12 的 `render-values.py` 共用 `modules/observability/prometheus/assemble-rules.py`。无论从哪个入口更新，Stage 12 与 Stage 13 均从仓库源文件重新装配。Stage 13 `install-rules` 保持其他现网 Helm 值，仅替换完整规则集，并核对 Helm 与 ConfigMap 当前规则一致。

四条备份规则保留原名字与 26 小时时效门槛，增加 2 分钟持续确认和恢复缓冲。`Failed` 的 `reason=last-run-failed` 表示明确失败，`reason=metrics-unavailable` 表示关键指标缺失。`Stale` 仅在有最近验证时间且真实超过 26 小时时触发。先核对 `reason`、采集端点与备份日志，再决定备份恢复动作。
