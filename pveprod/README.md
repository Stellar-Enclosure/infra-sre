# Proxmox VE 9.2 平台源码与运维入口

[项目入口](../README.md) · [Day-2 运维](RUNBOOK.md) · [升级 SOP](UPGRADE.md) · [运维门面](ops/README.md) · [生产技术基线](SELECTIONS.md)

这条路线在一台 Proxmox VE 9.2 上准备 15 台 Rocky Linux 10 虚拟机，并按架构依赖逐步建立集群外基础服务、Kubernetes、网络入口、外部存储、交付、可观测和恢复能力。虚拟化部分采用 PVE/KVM、VirtIO 和 Cloud-Init。第 07 步交付十台节点、cephadm Ceph、Kubernetes/Cilium、CSI 持久卷和 MetalLB 业务 VIP，第 08 步交付 Gateway API 与集群外 NFS/SMB/CephFS/S3 服务。Ceph 已明确采用 cephadm。DevOps 已确定为 GitLab CE + GitLab CI + Harbor + Nexus + Argo CD。网络采用已确认方案 B，Cilium kube-proxy replacement 与 Cilium Gateway API 负责 Service 和七层入口，MetalLB L2 管理业务 VIP，kube-vip 管 API VIP。观测采用 Prometheus/Grafana/Alertmanager、Loki 和 Grafana Alloy。[生产技术基线](SELECTIONS.md)

07-04 同步安装 Helm、Headlamp 和用于学习的 Rancher，后续 Kubernetes 组件优先使用项目维护的 Helm Chart。Headlamp 提供日常资源查看，Rancher 在现有集群内以单副本开展项目、权限及 Helm/Fleet 学习。面板先经 PVE 内部 HTTPS 反代访问，08–09 迁入 Cilium Gateway，11 交接业务 Chart 与 GitOps 管理。[面板与学习范围](SELECTIONS.md#面板与学习范围)

第 09 步按服务登记独立子域名。Headlamp 和 Hubble 分别通过 `dashboard.k8s.internal.egon.top` 和 `hubble.k8s.internal.egon.top` 接入 Cilium Gateway，管理客户端经 VPN 访问。Rancher 使用 `https://rancher.egon.top`，公网从 PVE Nginx 接入，再转发到 Cilium Gateway。[独立子域名与路由](modules/gateway/README.md#独立子域名与路由)

## 现态目录与维护入口

源码按功能域组织，01→13 仅保留为冷启动依赖顺序和历史记录分类。现有节点上的单位名、安装路径、Harbor 项目、桶和 Kubernetes 对象名称不因源码迁移改变。

| 入口 | 职责 |
| --- | --- |
| [modules/](modules/README.md) | 8 个功能域的现态配置、成组安装器和常驻源码。 |
| [ops/](ops/README.md)、[lib/](lib/README.md) | Day-2 门面与公共库；委托目标均采用 modules。帮助/离线计划不读取凭据或连接基础设施。 |
| [bootstrap/](bootstrap/README.md) | 整机冷启动/重建的 Stage 01→13 顺序、前置依赖、Ansible 与历史索引。 |
| [drills/](drills/README.md) | 经引用核查后独立的学习/故障/DLQ/发布演练；有真实副作用，不由 make test 执行。 |
| [records/](records/README.md) | 阶段历史 records、过程计划和审计 before/after；不含生产运行脚本。 |
| [ansible/ansible.cfg](ansible/ansible.cfg)、[ci/](ci/)、[inventory/](inventory/) | 保持原位。Ansible 仅修复仓库源引用，roles/inventory 相对配置不变。 |
| [RUNBOOK](RUNBOOK.md)、[UPGRADE](UPGRADE.md)、[SELECTIONS](SELECTIONS.md) | 日常操作、升级回退和技术契约；版本/容量沿用历史快照，操作前重新核验。 |
| [Makefile](Makefile)、[tests/](tests/) | 默认 make 只显示帮助；lint/test/check-links 全部离线，无线上变更默认目标。 |
| [第三步报告](docs/step3-report.md)、[完整映射](docs/step3-file-map.json) | 文件守恒、耦合修复与验收；[第二步报告](docs/step2-report.md)和[迁移分析](docs/step3-migration-preview.md)保留历史上下文。 |

旧 01–13 源码目录已迁空；第二步的两个手册跳转桩已退役，引用改为顶层手册。已有旧源码路径启动的 PG tunnel 必须在同步前通过原 checkout 执行 down；具体交接见 [ops](ops/README.md)。

## 本机与本轮交付

以下为原建站交付快照，本次源码迁移没有重新采集宿主机或集群。

本机 `ProdPVE92` 实测为双路 Intel Xeon Platinum 8259CL，共 48 物理核、96 逻辑 CPU，配 128 GB DDR4 和单块 960 GB SSD。五个集群外角色 `admin`、`dns`、`harbor`、`gitlab`、`nexus`，以及三个控制平面、两个基础设施、三个存储角色和两个工作节点共计 **88 vCPU、186 GiB 内存、488 GiB 系统盘 + 540 GiB Ceph OSD 盘**（含主动内存超分约定，宿主机实配 125.51 GiB）。Ceph OSD 从建机时的 360 GiB 在步骤 12 扩至 540 GiB，模板和业务数据开销另计。VM 私网为 `172.22.92.0/24`，步骤 02 交付 L2TP/IPsec 和 `pve.egon.top` TLS 入口。三控制平面和三个存储角色在同一 PVE 上共享同一物理故障域。 [宿主机台账](inventory/host.yaml) · [VM 建机规划](inventory/vms.yaml) · [扩盘证据](records/12-observability/2026-11-26-12-observability.md)

**步骤 01–13 已交付。** 2026-11-26 的收官复验确认 15 台登记 VM 运行、10 节点 Ready、Ceph `HEALTH_OK`、两套 baseline 正常及第 10 步数据控制权和卷身份一致。第 13 步交付 CEL 与 TLS 轮换、每日 Velero 与 admin 加密备份、隔离恢复、节点维护和 Day-2 手册。模拟异机目标使用现有 Ceph RGW，受单机资源限制与集群同 PVE/SSD 故障域。 [01–13 交付状态与实测](records/13-security-and-recovery/2026-11-26-13-security-and-recovery.md) · [Day-2 运维总手册](RUNBOOK.md)

## 域名清单

| 域名 | 阿里云 DNS 主机记录 | 目标 IPv4 | 用途 |
| --- | --- | --- | --- |
| `egon.top` | `@`，A | `125.94.244.47` | PVE 宿主机 SSH，TCP 22。Nginx 根域 HTTPS，TCP 443，当前返回 204 |
| `pve.egon.top` | `pve`，A | `125.94.244.47` | PVE 面板，Nginx 在 TCP 443 终止 TLS，代理到本机 PVE 8006 |
| `dashboard.k8s.internal.egon.top` | — | `172.22.92.201` | Headlamp，根路径跳转到 `/dashboard/` |
| `hubble.k8s.internal.egon.top` | — | `172.22.92.201` | Hubble，根路径跳转到 `/hubble/` |
| `console.k8s.internal.egon.top` | — | `172.22.92.201` | 内网兼容路径 `/dashboard/` 和 `/hubble/` |
| `rancher.egon.top` | 公网指向 PVE `125.94.244.47` | PVE 私网 `172.22.92.1` | 公网和内网均由 PVE Nginx 转发到 Gateway `172.22.92.201:443` |

DNS 由管理者在阿里云配置。其他域名按服务启用时登记。面板证书放在 `pveprod/tls/pve/`，根域证书放在 `pveprod/tls/egontop/`。安装与验收见[步骤 02](modules/host-network/README.md#5-部署-nginx-与面板证书)。

## 初始管理员口令

本路线中的 PVE `root@pam`、新建 Rocky VM 的 `root`，以及后续服务的内置 `root` / `admin` 账号统一使用管理 Mac 上 `pveprod/.env` 的 `PASSWORD` 原值作为初始口令。各阶段在账号创建时从受控输入设置并验证登录，只在台账和自动化中记录凭据引用。该文件仅在管理端存放，权限为 `0600`，由 Git 忽略。VM 的 `ops` SSH 公钥、部署密钥、API Token 和业务凭据按各阶段的原有方式管理。

## 实施顺序

步骤 01–06 完成基础设施准备。步骤 07 交付节点、Ceph、Kubernetes、持久卷和业务 VIP，步骤 08 交付 Gateway API 和集群外文件/对象服务，步骤 09 配置业务入口，步骤 10 部署数据服务，步骤 11–13 完成交付、观测与恢复。

| 步骤 | 工作 | 完成后可交接 |
| --- | --- | --- |
| [01 宿主机与容量](modules/host-network/host.md) | PVE ISO、KVM、上联、SSD、VM 存储 | 实测主机和容量台账 |
| [02 私网、VPN 与 TLS](modules/host-network/README.md) | VM 网桥和 NAT、L2TP/IPsec、SSH 域名、Nginx 面板 HTTPS | VM 网关和 DNS、已验收的 VPN 和 HTTPS 管理入口 |
| [03 Rocky 模板](modules/vm-foundation/rocky-template.md) | 校验 Rocky 10.3 镜像，导入 UEFI/NoCloud 模板 | 可完整克隆的关机模板 |
| [04 首台 admin](modules/vm-foundation/admin-bootstrap.md) | 验证 Cloud-Init 与管理路径，自举 Ansible，执行公共 `base` 与引导客户端配置，建立部署密钥 | 可执行公共初始化的控制端与已验收 admin |
| [05–06 基础服务与批量建机](modules/vm-foundation/provisioning.md) | 合并推进：逐台完成 DNS/NTP、内部 CA、GitLab、Nexus、Harbor 的建机、`base`、服务部署与备份恢复，再批量克隆十台 K8s 节点并一步接入全部内网能力 | 15 台可管理的 Rocky VM 及集群外信任、解析、时间、物料与备份恢复服务 |
| [06 服务配置规范](modules/vm-foundation/services.md) | 保留 05–06 合并阶段中 DNS/NTP、CA、Nexus、Harbor、GitLab CE 裁剪与备份恢复的详细技术规范 | 各服务配置依据与服务总验收标准 |
| [07 节点、Ceph 与 Kubernetes](modules/kubernetes/README.md) | 07-01 十节点建机、07-02 基线与 containerd、07-03 cephadm Ceph、07-04 Helm/kubeadm/Cilium/Headlamp/Rancher、07-05 Ceph CSI、07-06 MetalLB L2 | 十节点 Ready、面板登录与学习、Ceph 健康、PVC 动态供应与业务 VIP |
| [08 网关与外部文件服务](modules/gateway/bootstrap.md) | Helm 升级 Cilium 启用 Gateway API、面板路由准备、NFS-Ganesha、Samba、原生 CephFS、RGW 和备份 | 最小网关请求、面板迁移验证，以及集群外文件/对象读写与恢复 |
| [09 业务入口与策略](modules/gateway/README.md) | Cilium Gateway API、面板入口切换、业务路由、TLS 和网络策略 | 可信管理/业务入口、通信隔离和临时 NodePort 收口 |
| [10 有状态数据服务](modules/storage-data/README.md) | PostgreSQL 18 + pgvector/CloudNativePG（test、platform、app 三组 1 主 2 从）、Redis Cluster/OT redis-operator（test、prod 各 3 主 3 从）、RabbitMQ/Cluster Operator（test、prod 各 3 broker），全部运行在 storage 节点 | Java 可接入的数据/缓存/消息服务及恢复证据 |
| [11 DevOps 与业务上线](modules/delivery/README.md) | GitLab CE/CI、Harbor OCI Chart、Nexus、Argo CD，Java/SPA Chart 与环境 values | GitOps 管理交接、浏览器到 API/数据库/消息链路，以及版本发布和兼容回退 |
| [12 观测、容量与自愈](modules/observability/README.md) | Grafana LGTM（Loki/Grafana/Tempo）+ 完整 Prometheus/Alertmanager（Telegram）+ 集群内外统一 Alloy + Metrics Server/NPD 与 5 层自愈 | 全栈 Metrics/Logs/Traces 关联、Telegram 告警与自动金丝雀回滚/HPA 自愈证据 |
| [13 安全治理、维护与恢复](modules/security-dr/README.md) | 原生 CEL、内网 TLS 轮换、两条每日滚动备份、隔离恢复和单节点维护 | 每日备份定时已启用，先新后删实测通过，交付 Day-2、升级 SOP 和 baseline 退场预检 |

GitLab CE 的内置 Prometheus、Alertmanager 和 Registry 在 05–06 合并阶段部署 GitLab 服务时关闭，Puma 以两个 worker 起步，第 12 步集中采集指标。每个生产对象登记唯一控制者，已确认组件及其职责见[生产技术基线](SELECTIONS.md)。公共 `base`、服务端/客户端、Kubernetes 与 Ceph 采用可组合角色，详见 [05–06 角色组合](modules/vm-foundation/provisioning.md#4-按能力组合角色)。第 07 步在 05–06 的基础服务与恢复演练通过后进入，先建十台节点和 Ceph，再建 Kubernetes，两边就绪后接入 CSI。集群交付必须通过动态卷和重建读写验证。权限、时间、最低监控与独立备份从前置阶段开始，交付阶段使用最小真实指标验证回退，完整观测在步骤 12 扩展。

**Ceph 同时服务 Kubernetes 和集群外客户端。** RBD/CSI 提供块卷，CephFS/CSI 提供 RWX；NFS-Ganesha 和 Samba 分别向 Linux/Unix、Windows/macOS 提供文件共享，RGW 向外部应用与 Loki 提供 S3。文件网关直接运行在 storage VM，使用独立于 Kubernetes 的域名、VPN 路径和启动管理。第 07 步交付 RBD/CephFS 卷，第 08 步完成文件网关与 S3 的权限、配额及恢复验收，具体入口见[文件与对象服务](modules/gateway/bootstrap.md#082-交付集群外文件与对象服务)。

**第 11 步交付真实 Java 与 SPA 业务。** 第 10 步先准备 PostgreSQL（pgvector）、Redis Cluster、RabbitMQ 的实例、持久卷、应用身份、TLS 与备份；随后对接源码和构建、数据库迁移、后端、前端及同域 HTTPS 路由，验证事务、消息和回退。具体应用按[接入清单](modules/delivery/APPLICATION-ONBOARDING.md)登记仓库、版本、配置、容量与验收数据，其他依赖根据实际应用纳入。

单机阶段按实际余量安排常驻组件。第二 DNS、OpenWrt、独立备份目标和构建执行资源在有可用位置后接入；Ceph 按真实空盘、容量和故障域落地并验证，三个 storage VM 的起步内存需加入 MDS、文件网关及对象服务后重新核算。多集群与高级计算等待额外容量和兼容性验证。[资源与技术基线](SELECTIONS.md) · [存储与恢复入口](modules/gateway/bootstrap.md)

## 虚拟机部署台账

同一批次共用一个部署序号，按依赖顺序分批创建、启动与验收（详细规格见 [VM 规划台账](inventory/vms.yaml)）：

| 部署序号 | VMID | IP | Hostname | 硬件配置（vCPU / 内存 / 系统盘） | 服务器功能点 |
| --- | --- | --- | --- | --- | --- |
| 1 | 915 | `172.22.92.15` | `admin` | `2C / 4 GiB / 32 GiB` | SSH 跳板、Ansible / Helm / kubectl 管理端（步骤 04 首台引导） |
| 2 | 911 | `172.22.92.11` | `dns` | `2C / 2 GiB / 24 GiB` | 内网 DNS 与 NTP 基础服务 |
| 3 | 912 | `172.22.92.12` | `harbor` | `4C / 4 GiB / 32 GiB` | Harbor OCI 容器镜像仓库 |
| 3 | 913 | `172.22.92.13` | `gitlab` | `8C / 16 GiB / 48 GiB` | GitLab CE 代码托管与 GitLab CI 编排 |
| 3 | 914 | `172.22.92.14` | `nexus` | `4C / 8 GiB / 32 GiB` | Nexus RPM、Maven/npm 软件依赖与制品仓库 |
| 4 | 1001 | `172.22.92.101` | `cp01` | `4C / 8 GiB / 32 GiB` | K8s Master（控制平面与 stacked etcd，API VIP `.100`） |
| 4 | 1002 | `172.22.92.102` | `cp02` | `4C / 8 GiB / 32 GiB` | K8s Master（控制平面与 stacked etcd，API VIP `.100`） |
| 4 | 1003 | `172.22.92.103` | `cp03` | `4C / 8 GiB / 32 GiB` | K8s Master（控制平面与 stacked etcd，API VIP `.100`） |
| 5 | 1004 | `172.22.92.104` | `infra01` | `8C / 12 GiB / 32 GiB` | K8s Infra / 可兼任业务 Worker（优先承载 Cilium Gateway / MetalLB L2，余量可调度业务 Pod） |
| 5 | 1005 | `172.22.92.105` | `infra02` | `8C / 12 GiB / 32 GiB` | K8s Infra / 可兼任业务 Worker（优先承载 Cilium Gateway / MetalLB L2，余量可调度业务 Pod） |
| 6 | 1006 | `172.22.92.106` | `storage01` | `8C / 24 GiB / 32 GiB + 180 GiB OSD` | Ceph 存储与 NFS-Ganesha，第 10 步有状态数据 Pod（污点保护 2049 端口，仅容忍该污点的 PostgreSQL / Redis / RabbitMQ 实例可调度，无状态业务 Pod 不调度） |
| 6 | 1007 | `172.22.92.107` | `storage02` | `8C / 24 GiB / 32 GiB + 180 GiB OSD` | Ceph 存储与 RGW S3，第 10 步有状态数据 Pod（污点保护 443 端口，仅容忍该污点的 PostgreSQL / Redis / RabbitMQ 实例可调度，无状态业务 Pod 不调度） |
| 6 | 1008 | `172.22.92.108` | `storage03` | `8C / 24 GiB / 32 GiB + 180 GiB OSD` | Ceph 存储与 Samba，第 10 步有状态数据 Pod（污点保护 445 端口，仅容忍该污点的 PostgreSQL / Redis / RabbitMQ 实例可调度，无状态业务 Pod 不调度） |
| 7 | 1009 | `172.22.92.109` | `worker01` | `8C / 16 GiB / 32 GiB` | K8s Worker（主力业务负载：Java / SPA、CI 任务与 Operator） |
| 7 | 1010 | `172.22.92.110` | `worker02` | `8C / 16 GiB / 32 GiB` | K8s Worker（主力业务负载：Java / SPA、CI 任务与 Operator） |

> 15 台 VM 合计 **88 vCPU、186 GiB 内存（其中 K8s 10 台 68 vCPU / 152 GiB）、488 GiB 系统盘 + 540 GiB Ceph OSD 数据盘**，另有模板 `9000`。

整机冷启动按 [bootstrap 顺序](bootstrap/README.md)进入，日常操作从 [ops](ops/README.md)选择。每步留存目标宿主机、实际地址和版本、检查输出、失败原因及回退结果，交接只引用本轮实际证据。
