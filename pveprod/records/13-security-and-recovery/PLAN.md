# 第 13 阶段执行计划（安全治理、Velero & 模拟异机灾备、维护演练与总交接）

[阶段规范](../../modules/security-dr/README.md) · [上一步记录](../12-observability/2026-11-26-12-observability.md) · [部署总览](../../README.md)

本计划为 **PVE 生产路线收官阶段（Stage 13）** 的详细执行方案，按当前单机 PVE 资源条件务实收敛，聚焦 **5 项高价值生产能力**：
1. **集群安全治理**：K8s 原生 CEL 准入护栏（`ValidatingAdmissionPolicy`）、RBAC 最小权限审计、真实内网 TLS 证书无感轮换演练；
2. **模拟异机加密定时备份（指向 Ceph RGW）**：每日定时加密备份全平台救命材料（etcd、PG/MQ 恢复包、GitLab/Harbor/DNS/CA/PVE 配置、Helm/Argo CD 台账），**先新后删（保留最新 1 日、自动删除前一日）**，预留外部 S3 一键切换参数；
3. **Velero 集群级应用备份（指向 Ceph RGW）**：部署 Velero（仅调度 `infra/worker`），每日定时备份 K8s 资源并自动清理前一日备份，完成一次真实隔离恢复验收；
4. **无感滚动维护与升级 SOP**：对 `worker01` 执行 `cordon -> drain -> 重启 -> uncordon` 全程观测 `baseline-prod` 零 5xx；校验 etcd 快照可恢复性与单控制面维护；
5. **总交接与运维总手册**：沉淀《ProdPVE92 Day-2 运维总手册》、总容量与 SSD SMART 跟踪基线，并交付 `baseline` 一键优雅退场脚本（留待真实业务接棒后执行）。

所有操作统一在 `admin`（`172.22.92.15`，`ops` 用户，kubeconfig `/home/ops/.kube/pveprod-07-04.conf`）执行。

---

## 1. 范围边界与硬性红线

### 1.1 明确不做（按当前硬件条件收敛）
- **跳过单机不需要的重型扩展**：不部署多集群、Knative/Serverless、KubeVirt/GPU/vLLM。
- **保留 `baseline-test` / `baseline-prod`**：本阶段拿 `baseline-prod` 作为维护/演练的活体全链路探针，**不立即删除**，仅交付可随时执行的干净退场脚本。
- **严守第 10 步控制权边界**：不让 Argo CD 接管 `root/platform-data` 或 PG/Redis/RabbitMQ；演练不破坏现网业务数据与 PVC。

### 1.2 安全与数据红线
- **先新后删原则（极重要）**：每日滚动备份（外部归档脚本与 Velero）必须确保 **今日新备份创建成功并通过完整性校验后，才删除前一日旧备份**，杜绝备份失败时把唯一一份旧备份删掉导致裸奔。
- **真实故障域声明**：本阶段受单机资源限制，使用 Ceph RGW 独立 bucket 模拟异机备份，须在交付记录中明确登记“与运行集群同 PVE/SSD 故障域”，并将 S3 `endpoint`/`bucket`/`credentials` 抽象为独立受控配置，后续扩出外部机器/公有云 S3 时可零代码切换。
- **环境与凭据红线**：Mac 仅作管理端，严禁启 Docker/kind；严禁关闭 SELinux、firewalld、TLS 校验或 PSA；所有新增镜像/Chart 均同步至内网 Harbor 并锁 `@sha256`；备份加密口令、RGW 凭据仅存 `admin:/home/ops/.cnpl-secrets/`（`0600`）与受控 Secret，严禁入 Git 或日志。
- **节点隔离红线**：Velero 及备份任务 Pod 全部调度在 `infra01–02` / `worker01–02`，**严禁调度到 `storage01–03`**。

---

## 2. RGW 模拟异机存储与保留策略规划

复核当前 Ceph 状态（总裸容量 `540 GiB`，共享 `MAX AVAIL` ~`166.6 GiB`），在 `storage02` RGW（`https://s3.svc.internal.egon.top`）新建两个严格隔离的 bucket 与最小权限 S3 账号（均校验访问其他既有 bucket 返回 `403`）：

| Bucket | 用途 | 配额 | 定时与保留策略 |
| --- | --- | --- | --- |
| `cnpl-13-dr-backup` | 平台核心灾备加密归档（etcd 快照、PG/MQ 恢复材料、GitLab/Harbor/DNS/CA/PVE 配置、Helm & Argo CD 台账） | `10 GiB` | 每日定时（`admin` systemd timer，如凌晨 `02:30`）；**新快照校验通过后自动删除前一日旧快照**（始终保留最新 1 份，加密采用受控密钥） |
| `cnpl-13-velero` | Velero K8s 集群/命名空间备份存储库（BackupStorageLocation） | `8 GiB` | 每日定时 `Schedule`（如凌晨 `03:00`），配合受控 TTL + 清理检查确保**新备份 `Completed` 后自动删除前一日旧备份** |

---

## 3. 分波次执行计划（Multi-Agent 并行编排）

### Wave 1：前置准备、RGW 模拟异机桶与物料冻结（3 路并行）

- **1A. 物料冻结与 Harbor 同步（`artifacts/`）**：
  - 同步 **Velero** Helm Chart、Velero 控制器镜像、`velero-plugin-for-aws`（S3/RGW 兼容插件）及所需 CLI 工具至 Harbor `stage13-recovery` 并锁 `@sha256`；
  - 核对 `admin` 上加密归档/S3 客户端工具（如 `restic` / `rclone` / `awscli` 或 Python `boto3` + `openssl`/`age`），确保全部走签名/校验受控源。
- **1B. RGW 桶与权限隔离**：
  - 在 `storage02` RGW 创建 `cnpl-13-dr-backup`（`10 GiB`）与 `cnpl-13-velero`（`8 GiB`）及各自独立最小权限账号；
  - 凭据以 `0600` 存入 `admin:/home/ops/.cnpl-secrets/stage13-rgw/`；实测严格内部 CA 读写成功、跨桶与访问既有 6 个桶全部返回 `403`。
- **1C. 安全基线体检与 RBAC 审计**：
  - 检查 `kubeadm certs check-expiration`（三台控制平面证书有效期）；
  - 导出全集群 `ClusterRoleBinding` / 关键 `RoleBinding` 审计基线，确认无多余 `cluster-admin` 与匿名高危权限。

---

### Wave 2：安全准入护栏、Velero 与每日模拟异机灾备落地（3 路并行）

- **2A. K8s 原生 CEL 准入护栏与 TLS 轮换演练（`security/`）**：
  - 在集群部署原生 **`ValidatingAdmissionPolicy` + `ValidatingAdmissionPolicyBinding`**，作用于业务命名空间（如 `baseline-test`、`baseline-prod` 及带业务标签的新命名空间），焊死 3 条安全护栏：
    1. 镜像必须来自 `harbor.k8s.internal.egon.top/` 且必须带 `@sha256:` 摘要（拒绝公网镜像与 `:latest`）；
    2. 禁止 `privileged: true`、`hostNetwork: true`、`hostPID: true` 与 `hostPath` 卷；
    3. 所有业务容器必须配置 `resources.requests.cpu` 与 `resources.requests.memory`。
  - **正负向验收**：用 `kubectl apply --dry-run=server` 分别验证违规 Pod 被精准拒绝、合规 Demo Pod 正常通过。
  - **真实证书无感轮换演练**：对一个内网业务/管理子域名叶证书执行真实重新签发与 Secret 更新，验证连续 HTTPS 请求零中断且第 12 步 TLS 到期监控正确刷新新到期日/序列号。

- **2B. Velero 部署与每日滚动备份（`velero/`）**：
  - 创建 `velero` 命名空间（配额、PSA、默认拒绝 NetworkPolicy + 精确放行 `kube-apiserver` 与 `storage02:443` RGW）；
  - 用 Harbor 锁定 Chart/镜像部署 Velero（仅调度 `infra`/`worker`，挂载内部根 CA，`s3ForcePathStyle: true`，连接 `cnpl-13-velero`）；
  - 配置每日 `Schedule`（覆盖业务与平台声明命名空间，如 `baseline-prod`、`baseline-test`、`argocd`、`observability` 等关键配置资源）并配置每日滚动清理机制：**新备份 `Completed` 后自动删除前一日备份**；
  - 接入第 12 步 Prometheus 指标抓取（Velero `/metrics`）与 Telegram 告警（备份失败或超过 26 小时无成功备份报警）；
  - **真实演练**：
    1. 手工触发两次连续备份，验证“先新后删”仅保留最新 1 份且 RGW 桶内旧对象已实际清理；
    2. 执行一次真实 **隔离命名空间恢复**（将 `baseline-prod` 的备份资源映射恢复到临时隔离命名空间 `velero-restore-verify`，核对 Deployment/Rollout/ConfigMap/Service/HPA 完整还原，验收完干净清理临时命名空间）。

- **2C. 平台全量每日加密备份（模拟异机 → Ceph RGW，`dr-backup/`）**：
  - 在 `admin` 编写并托管 `cnpl-stage13-dr-backup.service` + `.timer`（每日定时执行），端到端加密打包并上传至 `cnpl-13-dr-backup`，支持通过替换单一配置文件无缝切到外部物理 S3：
    1. **etcd 一致性快照**（`etcdctl snapshot save` + `etcdutl snapshot status` 校验）；
    2. **PostgreSQL 生产备份元数据/逻辑或 Barman 状态索引** + **RabbitMQ definitions 加密导出版**；
    3. **集群外基础服务核心备份**：GitLab 配置/仓库备份包、Harbor 关键配置与数据库导出、DNS Zone 文件、内部 CA 根证书与受控加密私钥包、PVE `/etc/pve` VM 配置清单；
    4. **K8s 平台台账**：全部 Helm release 历史（含 values 与 revision 记录）、Argo CD Application 声明与阶段制品锁清单。
  - **每日滚动删除与监控联动**：脚本确认今日加密归档上传成功且 SHA-256 校验通过后，自动删除 RGW 中前一日对象；将最近一次成功时间戳、耗时、大小写入本机 Alloy 指标文件（接入 Prometheus & Telegram 告警，超 26 小时未成功或失败立即报警）。
  - **真实恢复校验**：从 `cnpl-13-dr-backup` 下载今日加密包到隔离目录解密验签，验证 etcd 快照 `etcdutl snapshot status` 完整有效、RabbitMQ definitions 与 GitLab/CA/Helm 清单可读完整，然后清理临时解压目录；连续跑两次演练验证仅保留最新 1 日对象。

---

### Wave 3：无感节点维护、控制面韧性验证与升级 SOP（主 Agent 串行严控）

1. **Worker 节点标准滚动维护演练（模拟内核/K8s 补丁升级）**：
   - 在持续向 `https://baseline-prod.k8s.internal.egon.top/api/version` 发送连续探测的同时，对 `worker01` 执行标准操作：`kubectl cordon worker01` → `kubectl drain worker01 --ignore-daemonsets --delete-emptydir-data` → 重启 `worker01` VM → 待 Ready 后 `kubectl uncordon worker01`；
   - **门禁**：全程观测 **PDB 保护生效、零 HTTP 5xx**，重启恢复后 `baseline-prod` 及观测采集 100% 恢复健康，执行 `baseline-prod` `/api/checks/{postgres,redis,rabbitmq}` 全绿。
2. **控制面韧性与升级 SOP 核验**：
   - 验证三台控制平面 `etcd` 成员健康、API VIP `172.22.92.100:6443` 健康与 etcd 快照校验通过；
   - 形成版本化 **《集群组件升级 SOP》**（覆盖 `kubeadm` 补丁/相邻次版本升级顺序、Cilium、Ceph CSI、CNPG、Argo CD/Rollouts、观测栈的兼容检查与回退检查点）。

---

### Wave 4：Day-2 运维总手册、`baseline` 退场脚本与最终总交接

1. **交付 `baseline` 一键优雅退场脚本（`pveprod/13-security-and-recovery/retire-baseline`）**：
   - 支持 `--dry-run` 预览（本轮只做 dry-run 校验，**不实际删除 `baseline`**）；
   - 脚本严格按安全退场顺序编排：摘除 Stage 12 的 TLS 探针/规则/自愈白名单引用 → 删除 Argo CD 7 个 Demo Application/Project → 清理命名空间/Gateway 路由/内网 DNS → 保留 GitLab 源码仓归档只读（绝不碰第 10 步数据服务本身）。
2. **沉淀《ProdPVE92 Day-2 生产运维总手册》（`pveprod/13-security-and-recovery/RUNBOOK.md`）**：
   - 一页速查：全站 14+ 个内网/公网入口域名表、受控凭据路径索引（零明文）、SSH/VPN/PG 隧道入口；
   - 高频应急 SOP：单节点维护、Ceph OSD/nearfull 处置、PG 异机/本地 PITR、Velero 单命名空间恢复、灰度异常秒级回退、整机重建恢复顺序；
   - 硬件健康与容量总账：重点标出 `ProdPVE92` 单盘 SSD SMART（`reallocated_sectors` 监控）与外部 S3 迁移切换步骤。
3. **精简验收归档（`pveprod/13-security-and-recovery/records/`）**：
   - 核对全平台最终健康态（15 台 VM、10 节点 Ready、Ceph `HEALTH_OK`、第 10 步快照一致、Argo CD/Rollouts/LGTM/Telegram/Velero/每日灾备全绿），更新 [pveprod/README.md](../../README.md) 交付状态，完成全路线收官交接。
