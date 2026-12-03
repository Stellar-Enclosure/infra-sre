# PVE 测试环境 Redis ID authority 恢复

目标集群 `kube-system` UID：`d0273516-a649-4372-8292-01e7b69f9b79`。本记录只涉及此次用户中心发布所需的三个测试发号池，基础设施资料保存在本地受控目录，不推送公网 GitHub。

## 故障与证据

Redis 于 `2026-11-29 13:38:20.817 UTC` 切主，原主 `redis-test-leader-1` 从 epoch 37 降为副本，新主 `redis-test-follower-2` 为 epoch 39。三个池的永久 cursor 仍标记旧 authority，因此 ID 提供者按设计拒绝继续分配。

天枢已有启动绑定的配置续读可以返回 304，但剑身新 Pod 首次创建启动绑定时需要分配 ID。天枢捕获发号异常后返回 503，DDC 客户端遂保持 `REFUSING_TRAFFIC`。已按调用线程及三个源 Pod IP 对照真实日志确认该链路。单独重启剑身或仅更换 Java 镜像不能解决此故障。

恢复前独立核对了：

- 原主以 replication ID `8ded3817fea810c3d5cfb929e7c6461670a74bbf` 请求从 `5940544` 部分同步，新主在相同位置接受并发送零字节；最后共同已应用字节为 `5940543`。两精确 Redis Pod 的 UID 未变，日志连续，没有切换后的完整重同步。
- 两节点保留的 AOF `.9` / `.12` 在封存 EOF `5046173` / `5044742` 均为完整 RESP 边界。逐池重算共同写入流，未发现封存点后的该池写入、未知命令或按槽水位回退。
- 每个池的全部 1024 个永久槽在两节点上逐字节相同。旧节点实际为副本，新节点实际持有相应 hash slot；运行 ID、epoch、TTL 和游标均受精确校验。

## 已执行的变更

| 池 | Redis slot | 保留的 cursor 位置 | 恢复前最大槽水位 |
| --- | ---: | ---: | ---: |
| `test:jianshen` | 10668 | 139 | 1795959798065 |
| `test:tianshu` | 6062 | 175 | 1795959783341 |
| `test:yuheng` | 7118 | 56 | 1795959783342 |

先停止对应池的全部已识别发号实例，保留正常终止流程，核对原 Node UID、Ready 状态、完整控制器集合、HPA 零副本禁用状态及 Argo 无在途同步。未使用强制删除或关闭发号租约保护。

剑身先独立恢复。天枢和玉衡随后联合隔离：天枢五个 Deployment、玉衡三个 Deployment，合计 12 个运行 Pod；四个 HPA 的原始配置始终保留。两池均完成冻结快照后才分别执行 CAS。Lua 仅更新 cursor 的 authority 标记，不修改 cursor 位置、任一槽值或其永久 TTL。

三个 CAS 均有 `REBOUND` 和主副双端 `both_nodes_verified` 回执，逐池确认全部 1024 个槽保持原样。天枢和玉衡均完成双端读回后才恢复发行实例。

协调器第一次遇到 Kubernetes HPA `currentReplicas=0` 的 `omitempty` 返回格式时，在任何 CAS 之前停止。修订后的单行兼容保留了显式 `desiredReplicas=0`、`ScalingDisabled` 以及所有其它冻结检查。后续控制面复原又遇到空 `annotations` 被 API 省略；此时两 CAS 和全部原副本均已复原，仅补完 Argo A 的原策略，没有重试或反向执行 marker CAS。

## 恢复验收

原 Deployment 副本数、HPA 配置及 Wave A/B 的原 Argo 自动同步策略均已恢复，`skip-reconcile` 已移除。控制面复原与业务就绪分别记录。

恢复后，天枢日志按剑身三个 Pod 的源 IP 分别确认首次 `GET /internal/v1/config/snapshot` 返回 200：`15:18:20.412126Z`、`15:18:23.371916Z`、`15:18:23.371927Z`，随后有 304。剑身于 `15:18:28 UTC` 达到 3/3 Ready，`15:18:44 UTC` 再次确认 3/3 Available；其后 HPA 正常扩至 4。天枢配置服务 2/2、玉衡 Admin 2/2 均恢复，天枢发布器、观察器和玉衡发布器也均恢复就绪。

完整原始证据仅保存在管理机的私有发布目录：`/home/ops/.local/state/stellar/iam-user-center-v5-release-20261129/` 下的 `id-authority-recovery/`、`tianshu-id-recovery/`、`yuheng-id-recovery/` 与 `dependent-id-recovery/`。目录权限 0700，证据文件 0600。后续恢复必须重新取得对应池的历史与冻结证据，不得直接重跑本次 CAS 或仅凭时钟推算上界。
