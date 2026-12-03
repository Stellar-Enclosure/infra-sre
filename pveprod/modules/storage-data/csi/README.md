# 07-05 Ceph CSI 与持久卷

[返回第 07 步](../../kubernetes/README.md#07-05-ceph-csi-与持久卷) · [ProdPVE92 实机验收记录](../../../records/07-node-baseline/2026-11-25-07-05-ceph-csi.md)

本批将 07-03 的外部 Ceph 接给 ProdPVE92 的 `pveprod-07-04` 集群。API 仍走 `api.k8s.internal.egon.top:6443`，目标为登记的十台 VM。入口会核对 API、集群 UID、十台节点、Ceph FSID、三 MON/OSD、`k8s-rbd` 池、`cnpl-cephfs` MDS 与 `/volumes/csi` 子卷组。

## 本批组件

| 组件 | 版本或配置 |
| --- | --- |
| Ceph CSI Operator 与 drivers Chart | `1.1.0`，只启用 RBD 和 CephFS |
| Ceph CSI 驱动 | `v3.18.2`，上游矩阵包含 Kubernetes 1.35 |
| Kubernetes 快照 | `v8.6.0` 的普通 VolumeSnapshot CRD、controller 和 CSI sidecar |
| 镜像 | Harbor `bootstrap/pveprod-0705` 供应已核验的 Linux/amd64 摘要，探针沿用 07-04 已有镜像 |
| 节点挂载 | RBD 内核 `rbd` 和 CephFS 内核客户端。CephFS 使用 `ms_mode=secure` 连接 MON v2 端口。节点保持 SELinux Enforcing，使用独立 AES256K CephX 身份 |

上游 Operator Helm 入口标记为 experimental。本批已检查固定 Chart 包、渲染与现场 API dry-run，完整 PVC 验收是接入后的交付门槛。若目标上 Helm 路径失败，保留错误和现场资源，按同一版本的官方 YAML 评估回退入口和资源归属。[Ceph CSI 版本矩阵](https://github.com/ceph/ceph-csi) · [Operator 安装方式](https://ceph.github.io/ceph-csi-operator/installation/) · [Snapshotter v8.6.0](https://github.com/kubernetes-csi/external-snapshotter/releases/tag/v8.6.0)

CSI controller 放在两台 infra VM 上，使用节点地址访问已允许的 Ceph 端口。Node Plugin 注册在十台节点。`ceph-rbd` 与 `ceph-cephfs` 各有独立的节点和控制器 Secret。RBD 都限制在 `k8s-rbd` 池。CephFS 节点通过 MDS 挂载 `/volumes/csi`，只读 CSI 元数据池，并通过限定到 `csi` 子卷组的 MGR 命令查询路径和登记挂载身份。控制器额外具备上游要求的快照和供应权限。CephFS 的数据池权限以文件系统为界，组级目录约束由 MDS 强制。控制器凭据须仅由 CSI 使用。[Ceph CSI 权限说明](https://github.com/ceph/ceph-csi/blob/v3.18.2/docs/capabilities.md) · [CephFS 路径授权](https://docs.ceph.com/en/tentacle/cephfs/client-auth/)

| StorageClass | 访问模式 | 绑定方式 | 回收 | 快照类 |
| --- | --- | --- | --- | --- |
| `ceph-rbd` | `ReadWriteOnce`，ext4 | `WaitForFirstConsumer` | `Retain` | `ceph-rbd`，`Retain` |
| `ceph-cephfs` | `ReadWriteMany` | `Immediate` | `Retain` | `ceph-cephfs`，`Retain` |

两种类均支持扩容。PVC 显式填写 `storageClassName`，快照显式填写 `volumeSnapshotClassName`。Operator 模式下 Class 的 `clusterID` 引用 `prodpve92-ceph` ClientProfile，真实 Ceph FSID 在前检中独立校验。[Operator 配置说明](https://ceph.github.io/ceph-csi-operator/quick-start/)

在 SELinux Enforcing 下，共享同一 CephFS 卷的同一应用 Pod 使用一致的 `spec.securityContext.seLinuxOptions.level` 和文件访问身份。验收为两端指定同一个 MCS 级别，并核对进程标签和互读结果。[Kubernetes Pod 安全上下文](https://v1-35.docs.kubernetes.io/docs/tasks/configure-pod-container/security-context/)

## 执行入口

从 repo 根目录将 `pveprod/modules/storage-data/csi/` 与 `pveprod/modules/kubernetes/control-plane/helm/common.py` 按相对路径同步到 admin 管理副本。入口复用 04 的 Ansible Python 环境、07-04 的 kubeconfig 和 Harbor Chart robot，以及 07-03 的私有 Ceph 管理配置。按顺序执行。

```bash
stage=pveprod/modules/storage-data/csi
"$stage/run-07-05" plan
"$stage/run-07-05" publish
"$stage/run-07-05" install
"$stage/run-07-05" verify
"$stage/run-07-05" accept
```

- `render` 可在 Mac 验证上游文件 SHA-256、Helm lint 和安装/升级渲染。用 `--helm` 指定现有 Helm 4 路径。`plan` 在 admin 加做实机前检、Harbor 镜像摘要校验和现场 API dry-run。新安装时，只有 CRD 持久化后 API 才能校验自定义资源实例。
- `publish` 复用 Harbor `charts` 项目和现有专用 robot，发布两个已验证的 Chart 包。读回的包必须匹配上游 SHA-256。节点从 Harbor 拉取已登记的镜像摘要。
- `install` 从 Harbor 读取这两个包，安装快照控制器、Operator、两个 Driver，再创建 StorageClass 和 VolumeSnapshotClass。CephX 密钥从 Ceph 直接写入 Kubernetes Secret。工作目录中的渲染输出包含资源配置与 Secret 引用。
- `verify` 核对两个 Driver 的控制器、DaemonSet、全部节点 CSI 注册、快照控制器、类参数和四个受限 CephX 身份的权限配置。
- `accept` 创建带唯一批次标识的测试 namespace 与临时 `Delete` 类。它在 storage01/02 验收两种卷的动态供应和在线扩容，跨节点重建 RBD Pod 并核对 SHA-256，验证 CephFS 两节点并发写读，最后把两种快照分别恢复到新 PVC、检查恢复内容并等待卷和快照回收。证据写入 admin 的 `~/.local/state/cnpl/pveprod-07-05/`，含 PV 标识、恢复卷标识、哈希、挂载点容量和回收结果。

## 现场前检记录

2026-11-25 已验证 ProdPVE92 的十台 Kubernetes 1.35.10 节点全部 Ready，十台均可连接三台 MON 的 TCP 3300，且已安装 RBD、CephFS 内核模块。Ceph `HEALTH_OK`，三 OSD 均 `up/in`，81 PG 全部 `active+clean`。两个 Helm Chart 的包摘要、lint、安装和升级渲染通过，生成的 CephConnection、ClientProfile、Driver、OperatorConfig 和 VolumeSnapshotClass 与上游 CRD schema 匹配。admin 实测 Harbor 镜像摘要校验与 Kubernetes API dry-run 通过。实际 CSI 注册、挂载、扩容和恢复由 `install`、`verify`、`accept` 验收。

## 恢复与升级

恢复镜像时按 `release-set.json` 的标签和摘要，从 `quay.io/cephcsi/ceph-csi-operator`、`quay.io/cephcsi/cephcsi` 及 `registry.k8s.io/sig-storage` 下对应的 controller 或 `csi-*` sidecar 取 Linux/amd64 manifest。用 Harbor 的专用 publisher 保留原始 digest 导入 `bootstrap/pveprod-0705`，再用 `preflight` 校验已登记的引用。镜像可以从能提供同一 digest 的镜像站下载。

如果 `install` 在中途退出，从输出确认停在哪一层，检查 `ceph-csi-operator-system`、`kube-system/snapshot-controller` 和两个 Helm release。相同物料与身份可以重跑。Helm release 执行失败时按其历史 revision 恢复。首次安装产生的快照 CRD、配套资源和 CephX 身份可供原版本重跑；撤回前检查现有 PVC、PV、VolumeAttachment 和快照引用。只有没有引用时才移除 Driver 与凭据。快照 CRD 由集群共享，CRD 的移除会影响所有同类型对象。

验收失败时先保留该批次的 `objects.json` 和 `checks.json`。脚本尝试清理该批次的测试资源。若 CSI 清理仍阻塞，按批次 namespace 与临时类确认资源归属，先卸载 Pod，再删除恢复 PVC、快照及源 PVC，确认 PV 和 VolumeSnapshotContent 都消失后再移除临时类。

升级时保存两个 Helm release 的 revision、values 和 manifest，单独审查 CSI 与快照 CRD schema 变更。更新候选锁定文件并重新 `plan` 和 `publish`。以同一 namespace 和 release 名做显式 Helm upgrade，再执行 `verify` 与 `accept`。已用卷的 `clusterID`、driver 名或 CephFS 子卷组涉及既有卷句柄，应先走上游迁移流程。[CSI Operator 迁移说明](https://ceph.github.io/ceph-csi-operator/migration/)
