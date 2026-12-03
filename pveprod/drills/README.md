# 独立演练与学习区

这里的工具有实际基础设施副作用，不能作为离线验收、只读诊断或整段自动执行入口。迁移只改仓库源码位置，原身份、设备、容量、namespace、版本与回退门禁保留。每次使用前由 owner 单独授权、核实适用条件与恢复通道；本次没有执行任何演练。

| 入口 | 位置与影响 | 保留门禁 / 依赖 |
| --- | --- | --- |
| [rancher-fleet-learning](rancher-fleet-learning/README.md) | admin 的独立 Rancher/Fleet/Helm 学习资源，写限定 namespace | 原 project/user/owner/RBAC/仓库 commit；共享探测从 kubernetes/control-plane/checks 导入。内层 07-04/chart 是独立学习仓库的 Fleet paths 契约，未重命名。 |
| [storage-vm-outage](storage-vm-outage) | 管理 Mac→admin/PVE，实际关闭 storage01 或 storage03 后恢复 | 60–120 秒、排除唯一 RGW 所在 storage02、Ceph/节点门禁、锁与恢复 trap；保留历史 **size=120G** 硬断言，不能为适配已扩容现场而静默放宽。 |
| [check-s3-independence](check-s3-independence) | admin，临时删除初始试验 Gateway 并核验 S3 独立性 | 精确 namespace/Route/listener/身份，恢复 timer 与 trap；通过 modules/gateway/gateway.yaml 和 modules/storage-data/rgw-s3.py 读取原输入。不是现态生产网关的通用测试。 |
| [release-drill](release-drill) | admin，受控 baseline 故障发布/revert；会提交并推送受保护发布 | 精确 v4/v5/v6/v7、40 位 SHA、cluster UID、Rollout、AnalysisTemplate 与 source diff 门禁。本次不执行，也不由 make test 触发。 |
| [verify-dlq](verify-dlq) | admin，创建临时 replay Secret/Job 并检查真实队列 | test/prod、event UUID、固定 Harbor digest、cluster UID、受控 replay 身份；隔离 vhost/queue 需无无关消息，清理 trap 保留。 |

仍在模块内的可写验收/演练入口有明确依赖，未强行抽离：

- [API failover](../modules/kubernetes/control-plane/checks/api-failover.py) 被 [run-07-04](../modules/kubernetes/control-plane/run-07-04) 调用。
- [CSI acceptance](../modules/storage-data/csi/acceptance.py) 被 storage/run-07-05 使用；[MetalLB acceptance](../modules/kubernetes/metallb/acceptance.py) 同时供 run-07-06 和 Gateway 导入。
- [fault-window](../modules/observability/notification/fault-window) 被 [check-watchdog](../modules/observability/notification/check-watchdog) 和 [check-loki-isolation](../modules/observability/notification/check-loki-isolation.py) 调用，保持同目录。
- Runner smoke、数据恢复、worker01 维护、Velero 创建备份等仍在所属域，本目录不提供绕过其授权的包装。

历史过程记录在 [records](../records/README.md)，模块/原文件对照见 [迁移映射](../docs/step3-file-map.json)。这里只迁独立的十个原文件；共享配置和运行代码没有复制第二份。
