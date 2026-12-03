# ProdPVE92 Day-2 生产运维总手册

> 顶层 Day-2 入口已提升；下文环境与容量数字沿用原阶段验收快照，执行前须重新读回。日常门面、运行节点与安全门禁见 [ops/README.md](ops/README.md)，升级入口见 [UPGRADE.md](UPGRADE.md)。本次提升仅离线验证。

管理从 L2TP/IPsec VPN（`10.77.21.0/24`）进入，SSH 使用 `ProdPVE92` 或 `ops@172.22.92.15`。从 `admin` 使用 `/home/ops/.kube/pveprod-07-04.conf` 连 API VIP `172.22.92.100:6443`，内网 DNS 为 `172.22.92.11`，业务 Gateway VIP 为 `172.22.92.201`。Mac 的 PostgreSQL 本地隧道入口为 `python3 ops/pg-tunnel.py`（保留 `up/down/status --identity`，底层仍委托 `modules/storage-data/pg-tunnel`），test、platform、app 分别使用回环端口 15432/15433、25432/25433、35432/35433（读写/只读）。[VPN 与 SSH](modules/host-network/README.md) · [PG 隧道](records/10-storage-and-data/2026-11-26-10-local-access.md)

## 源码目录迁移与 PG 隧道交接

源码实现现位于 `modules/`，已安装 service/timer 的名称与目标目录保持原值。若 Mac 有通过旧 `10-storage-and-data/pg-tunnel` 启动的 supervisor，**先在原 checkout、原绝对路径运行原 pg-tunnel down，再同步或删除旧源码**，确认进程与六个回环端口已退出后，用 `python3 ops/pg-tunnel.py up` 重建。新 status 可识别旧进程；新 up/down 遇到旧身份或锁占用而身份不明时拒绝，不自动杀旧 PID、不重复开隧道。若已经同步删除旧文件，应从备份恢复该同一路径的原入口，或由 owner 核对精确 PID/instance 后处理。

DR 的新制品包需要双格式读取器、收集器与安装清单同窗更新。原 service 和 libexec 目标不变；不要把新版模块归档交给旧读取器。详情见 [第三步报告](docs/step3-report.md)。

## 入口速查

| 用途 | 入口 |
| --- | --- |
| 公网域名上受控入口 | `pve.egon.top`、`rancher.egon.top`、`gitlab.egon.top`、`harbor.egon.top`、`nexus.egon.top`、`ceph.egon.top` |
| 集群与交付管理 | `dashboard.k8s.internal.egon.top`、`hubble.k8s.internal.egon.top`、`console.k8s.internal.egon.top`、`argocd.k8s.internal.egon.top` |
| 观测 | `grafana.k8s.internal.egon.top`、`prometheus.k8s.internal.egon.top`、`alertmanager.k8s.internal.egon.top`、`ingest.k8s.internal.egon.top`（受控采集） |
| 内网基础服务 | `gitlab.svc.internal.egon.top`、`harbor.k8s.internal.egon.top`、`nexus.svc.internal.egon.top`、`s3.svc.internal.egon.top` |
| 数据管理与活体探针 | `rabbit-test.k8s.internal.egon.top`、`rabbit-prod.k8s.internal.egon.top`、`redis.k8s.internal.egon.top`、`baseline-test.k8s.internal.egon.top`、`baseline-prod.k8s.internal.egon.top` |

## 凭据索引

`admin:/home/ops/.cnpl-secrets/` 使用 `0700` 目录和 `0600` 文件。Stage 13 S3 运行身份位于 `stage13-rgw/cnpl-13-dr-backup.json`、`stage13-rgw/cnpl-13-velero.json`。加密及验签材料入口为 `stage13-dr-backup/`，S3 目标配置为其中的 `destination.json` 及上一级的 `stage13-velero-target.json`。制品只读机器人从 `stage13-harbor-robots.json` 读取。Stage 12 的 Telegram/Watchdog 与 Stage 10 的 RGW 恢复身份分别在 `stage12-watchdog/` 和 `rgw-10/`，工作负载凭据从各命名空间登记的受控 Secret 挂载。内部 CA 公共证书为 `admin:/home/ops/.cnpl-pki/root/ca.crt`。恢复时凭据从受控输入导入。 [加密、签名与 PVE 受限身份](modules/security-dr/dr-backup/README.md#凭据与目标迁移)

## 高频操作

| 事件 | 操作 |
| --- | --- |
| 单节点维护 | 确认第二节点副本以及 PDB 放行，再持续探测生产 Demo。逐台 `cordon → drain --ignore-daemonsets --delete-emptydir-data → reboot → Ready → uncordon`。验证原生采集及三项 Demo 数据检查。控制面一次处理一个成员，storage 一次只处理一个 OSD 所在 VM。 [升级 SOP](UPGRADE.md) |
| Ceph OSD / nearfull | 先看 `ceph -s`、`ceph health detail`、`ceph osd df tree`、`ceph df` 和宿主机 `lvs`。检查 up/in、PG 与最满 OSD。逼近 85% 时暂停额外容量承诺，为恢复卷和两代备份保留空间，再核对真实占用和扩容次序。 [容量验收](records/12-observability/2026-11-26-12-observability.md) |
| PostgreSQL PITR | 选定 UTC 恢复点和对应 Barman 基础备份/WAL；在独立命名空间与新 PVC 用只读身份恢复，验证行数、业务校验值与 HNSW。切换时先隔离旧写入者，再切服务和独立归档前缀。第 10 步原地隔离与外部 S3 使用同一恢复步骤和不同端点。 [PITR 证据](records/10-storage-and-data/2026-11-26-10-stateful-data.md) |
| Velero 单命名空间恢复 | 选取最近验证的备份，目标先建隔离边界，再按登记的资源 allowlist 和 `namespaceMapping` 恢复。核对 Rollout/Deployment、Service、ConfigMap、HPA 及依赖边界后再处理生产。 |
| 灰度异常 | 查询 `kubectl argo rollouts get rollout baseline-java -n baseline-prod`；必要时 `kubectl argo rollouts abort baseline-java -n baseline-prod`，确认路由稳定/金丝雀 100/0，探测版本和依赖并 Git revert。 [金丝雀记录](records/11-delivery-platform/2026-11-26-11-delivery-canary.md) |
| 整机重建 | 从独立介质取得已验归档和解密材料。依次恢复 PVE 网络/VM、DNS/CA 和 admin、Harbor/Nexus/GitLab、Ceph 与 Kubernetes 控制面、CSI/网关、数据 PITR、Argo 业务和观测、Velero。对照备份版本、RPO/RTO、身份与流量分别验收。 |

## 容量与 S3 切换

宿主机为单块 960 GB SSD。SMART 基线为健康通过，`Reallocated_Sector_Ct=1`，待映射、离线不可校正、CRC 原始计数均为 0。以原始值趋势为准，按周复核 `smartctl -H -A /dev/sda` 和 Grafana；重映射增加、出现待映射或不可校正扇区时安排备份读回及更换窗口。Ceph 为三个 180 GiB OSD，Stage 13 两桶上限 10/8 GiB，计入恢复预留后的每 OSD nearfull 余量约 5.08 GiB。

当前备份目的地是 Ceph RGW，**受单机资源限制与集群同 PVE/SSD 故障域**。外部 S3 切换时为两条备份链在独立故障域准备私有桶、凭据、CA 与网络许可。把最近验证的 Velero 备份完整前缀预复制到新桶，保留对象元数据并回读内容摘要。将各自受控配置的 endpoint、bucket、credentials、region 和 CA 一次更换，分别运行新备份、下载校验与隔离恢复。旧端点保留到新端点成功通过恢复演练，之后按归属清理。切换时检查两代对象共存空间，确认对象生命周期不会先删除唯一可恢复副本。 [admin 灾备](modules/security-dr/dr-backup/) · [Velero](modules/security-dr/velero/)

`python3 ops/retire-baseline.py --dry-run` 离线列出退场范围；显式 `--check` 才执行原脚本需要连接集群/SSH 的在线预检。业务接棒后，先将 Velero Schedule 与清理器的完整性检查范围切到接棒业务，完成一次新备份和隔离恢复。实退场时同步更新 Stage 11/12 Gateway、DNS、规则和探针的源配置，避免重放把入口加回。
