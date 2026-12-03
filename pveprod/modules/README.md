# 现态功能模块

| 域 | 内容 |
| --- | --- |
| [host-network](host-network/README.md) | 宿主机契约、私网、出网、VPN、Nginx |
| [vm-foundation](vm-foundation/README.md) | 模板、admin、自举与基础服务 |
| [kubernetes](kubernetes/README.md) | 节点/控制面、共享 Helm、MetalLB |
| [gateway](gateway/README.md) | Cilium Gateway、管理面板与 DNS/VPN 发布 |
| [storage-data](storage-data/README.md) | CSI、RGW 与数据控制权、PG 隧道 |
| [delivery](delivery/README.md) | GitOps、Argo、Runner、CI、baseline 与物料 |
| [observability](observability/README.md) | 观测、采集、告警、自愈与容量 |
| [security-dr](security-dr/README.md) | 准入、安全审计代码、备份恢复与维护 |

本目录存现态声明、安装器和运行源码。编号与历史单位/对象名仅保留兼容契约，不作为目录分域。冷启动依赖见 [bootstrap](../bootstrap/README.md)，历史证据在 [records](../records/README.md)，独立演练在 [drills](../drills/README.md)。
