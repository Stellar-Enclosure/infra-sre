# ProdPVE92 集群组件升级 SOP

源码按功能域存放，重建顺序见 [bootstrap](bootstrap/README.md)，本次源码切换与 DR/PG 交接见 [第三步报告](docs/step3-report.md)。节点安装目标及线上对象名保持原值。

> 顶层 Day-2 入口已提升；下文环境与容量数字沿用原阶段验收快照，执行前须重新读回。日常门面、运行节点与安全门禁见 [ops/README.md](ops/README.md)，总手册见 [RUNBOOK.md](RUNBOOK.md)。本次提升仅离线验证。

适用基线为 Kubernetes `1.35.10`、Cilium `1.20.5`、Ceph `20.2.5`、Ceph CSI Operator 和 Drivers Chart `1.1.0`、CloudNativePG `1.30.2` 和 Barman 插件 `0.16.0`、Argo CD `3.6.3`、Argo Rollouts `1.10.2`。每次变更以 `helm list -A`、节点版本、集群内 CRD 版本和 Harbor 锁的现场回读为准。

## 升级前

1. 选定目标补丁或相邻次版本，核对 kubeadm 版本偏差与各组件支持矩阵。若当前 CNI、CSI 或 Operator 无法同时支持新旧 Kubernetes，先升至两侧均支持的过渡版本。保留目标与回退两套 Harbor 摘要、Chart、RPM 及对应配置。检查 API 废弃、CRD storageVersion、Webhook 和 CRD 转换兼容性。
2. 核对三个 etcd 成员健康、API VIP `/readyz`、10 台节点 Ready、Ceph 三个 MON 和三个 OSD 就绪、全部 PG `active+clean`。记录 PVC/PV、数据 CR 和 Argo 控制权快照。确认最近加密归档能完成远端读回与快照校验，记录业务备份和 WAL 起止点，留足 RBD 和 PVE thin pool 空间。
3. 记录当前 Helm release revision 和 `helm get values` 存放位置。暂停并发发布，确认两套 baseline 健康、生产稳定流量 100% 且每个 PDB 允许一次驱逐。站外持续探测 `baseline-prod/api/version`。变更开始和结束都记录目标、时间、版本、摘要与验证结果。

## 顺序和回退检查点

| 顺序 | 操作 | 放行和回退 |
| --- | --- | --- |
| 1. Kubernetes | 在第一台控制面先更新 kubeadm，运行 `kubeadm upgrade plan`，确认目标后运行 `kubeadm upgrade apply v目标版本`。其余两台逐一运行 `kubeadm upgrade node`。每台按项目既有流程维护 kubelet 和 kubectl，确认 kube-vip 和 stacked etcd 后再处理下一台。 | 每台验证三个 etcd 端点、API VIP、控制面容器。中断先用相同目标重跑可重复步骤，或恢复 kubeadm 生成的该节点静态清单备份。发生 quorum 丢失时停止滚动并转 etcd 灾难恢复。 |
| 2. Kubernetes 节点 | 控制面收敛后按单台推进 infra 和 worker，逐台 cordon、标准 drain、`kubeadm upgrade node`、更新 kubelet、恢复 Ready、uncordon。storage 另开窗口，任何时刻只动一台。 | 每台复验 PDB、Pod 网络、DNS、数据挂载与业务依赖。保留节点的前一套 RPM 和配置，按版本偏差约束回退 kubelet。 |
| 3. Cilium 与 Gateway | 按 Cilium 支持的相邻发行版升级。先核对 CRD、Agent/Operator 版本兼容，应用受控 Chart 与配置，按既有节点角色滚动。 | `cilium status --wait`，验证 Gateway Programmed、MetalLB VIP、Hubble 和跨节点网络策略。配置回退从登记的 Helm revision 发起，再验证 CRD schema 兼容。 |
| 4. Ceph CSI | 确认 Ceph 服务端、Kubernetes、内核及 CSI sidecar 兼容，按 Operator → 驱动声明 → CSI controller/node 路径升级。 | 在隔离命名空间实际新建、挂载、读写和扩容 RBD/CephFS 卷。出现异常先停止变更，通过原 release revision 恢复 Operator 和驱动；保持数据卷和 StorageClass 控制权。 |
| 5. CNPG / Barman | 核对 Operator、插件、PostgreSQL 与归档格式。按第 10 步字段管理者升级 Operator 和插件，再逐组升级实例。PG 大版本走单独迁移与切换。 | 核对每组主从、归档推进和隔离 PITR，再进入下一组。按已验证的 CRD 兼容范围回退控制器。发生数据格式变更，从独立备份或保留旧集群恢复。 |
| 6. Argo CD / Rollouts | 阅读相邻版本升级说明，按 Argo CD → Rollouts → Gateway 插件顺序升级；先观察 Demo 测试，再放行生产同步。 | 核对项目边界和七个 Demo 应用同步，真实校验 10% 金丝雀与中止。回退匹配的 Chart 和插件摘要，再归还 Git 上的期望版本。 |
| 7. 观测与备份 | 核对 LGTM 协议、保留格式和 Alertmanager 模板，逐个升级后端及 Alloy，再恢复探针、告警和备份控制器。 | 回读指标、日志和 trace，送达并恢复 Telegram 测试告警，确认现有备份可读，新一代完整校验后才清理前一代。遇到不兼容存储升级，切回兼容部署及独立验证副本。 |

etcd 灾难恢复需先停写并保护剩余成员数据。在隔离环境用匹配版本 `etcdutl snapshot status` 校验归档，再用 `etcdutl snapshot restore` 按成员身份建立新数据目录并处理 revision bump 和 compaction 标记，验 API 与控制器一致性后再切换。单台补丁维护使用逐台恢复与核对流程。Argo CD 应用范围始终以第 11 步登记为准，第 10 步数据由原有 Operator 和 GitLab 声明维护。

[kubeadm 官方升级指南](https://kubernetes.io/docs/tasks/administer-cluster/kubeadm/kubeadm-upgrade/) · [版本偏差](https://kubernetes.io/releases/version-skew-policy/) · [Cilium 官方 Helm 指南](https://docs.cilium.io/en/stable/installation/k8s-install-helm/) · [Ceph CSI 兼容矩阵](https://github.com/ceph/ceph-csi) · [Barman 插件恢复](https://cloudnative-pg.io/plugin-barman-cloud/docs/usage/) · [Argo CD 升级指南](https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/overview/) · [etcd 灾难恢复](https://etcd.io/docs/v3.6/op-guide/recovery/)
