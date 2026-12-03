# PVE 生产技术基线与选型记录

功能域与冷启动导航见 [modules](modules/README.md)、[bootstrap](bootstrap/README.md)；本次只重排源码，选型、线上项目/对象名和安装目标保持原契约。

[部署总览](README.md)

本文件记录已经确认的生产组合。对应步骤使用本次 PVE 的实际版本、地址和容量生成配置，组件负责人和数据路径按下表交接。

## 已确认的生产组合

| 层次 | 已选组件 | 职责 |
| --- | --- | --- |
| 虚拟化与主机管理 | PVE 9.2、Rocky Linux 10、Cloud-Init、Ansible | PVE Web/qm 管 VM 与虚拟硬件，Ansible 管客体配置和分批维护，实际配置及操作记录进入 Git。 |
| 运维入口 | L2TP/IPsec、独立 admin、内部 DNS/PKI | 管理通路、域名与信任，阿里云证书用于已登记 HTTPS 端点。 |
| Kubernetes | kubeadm、stacked etcd、containerd、kube-vip | 集群生命周期、Pod 运行时、API 自举和高可用入口。 |
| 组件安装 | Helm、项目维护的 Chart、Harbor OCI | 07-04 准备管理端和物料，后续优先使用 Helm，按组件登记升级与 GitOps 归属。 |
| Kubernetes 面板 | Headlamp、Rancher | 07-04 安装，Headlamp 用于日常查看，Rancher 同集群单副本用于管理与 Helm/Fleet 学习。 |
| 网络方案 B | Cilium Overlay + kube-proxy replacement、Cilium Gateway API/Envoy、MetalLB L2、Hubble | Pod/Service 网络、七层入口、业务 VIP 宣告与网络可见性。 |
| 存储与文件服务 | cephadm Ceph、Ceph CSI、CephFS/MDS、NFS-Ganesha、Samba、RGW | 第 07 步交付 Ceph 与 Kubernetes 卷，第 08 步交付集群外 NFS/SMB/CephFS/S3 服务。 |
| DevOps | GitLab CE、GitLab CI、Harbor、Nexus、Argo CD | 代码、CI 编排、镜像、软件依赖和 GitOps 发布。Runner/BuildKit 承担构建执行。 |
| 业务运行 | Spring Boot 4 / JDK 25 和 Vite / TypeScript / React Baseline，PostgreSQL 18 + pgvector/CloudNativePG、Redis Cluster/OT redis-operator、RabbitMQ/Cluster Operator | 第 10 步交付数据、缓存与消息，第 11 步用 Baseline 验收完整请求和发布链路。 |
| 指标/看板/告警 | 完整 Prometheus、Grafana、Alertmanager（Telegram） | 指标存储查询、规则评估、统一展示、Telegram 告警通知及 Argo Rollouts 自动金丝雀指标门禁。 |
| 日志/链路/采集 | Loki、Tempo、Grafana Alloy、Metrics Server、NPD | Loki 存日志、Tempo 存链路（接 Ceph RGW），Alloy 统一采集集群内外指标/日志/OTLP 链路；Metrics Server + NPD 支撑 HPA 与分层自愈。 |

## 网络组合

**方案 B 已确认，配置与验收按一套完整组合执行。**

| 功能 | 唯一负责人 | 配置与验收依据 |
| --- | --- | --- |
| Pod 网络 | Cilium Overlay | Pod CIDR `10.244.0.0/16`，每节点 `/24`，验证 MTU、跨节点与主机转发。 |
| Service 转发 | Cilium replacement | 新建 kubeadm 跳过 `addon/kube-proxy`，Cilium 设置 `kubeProxyReplacement=true`，使用可直达的 API 地址。 |
| 七层入口 | Cilium Gateway API 及其 Envoy | 按服务独立 hostname 路由，多健康副本默认 `ROUND_ROBIN`，启用 Gateway API 并验证 HTTP/TLS/gRPC、应用路径和真实请求。 |
| 业务 VIP | MetalLB L2 | 管理 `172.22.92.201–210`。只创建其地址池，核对 Gateway 的 LoadBalancer Service 归属、ARP 宣告和切换。 |
| API VIP | kube-vip | 独立自举 `172.22.92.100:6443`，域名 `api.k8s.internal.egon.top`。 |
| 网络策略与可见性 | Cilium/Hubble | 正反向策略测试、网络流定位、角色资源与访问隔离。 |

请求路径为 `客户端/PVE → MetalLB 宣告的业务 VIP → Cilium Service 数据面 → Cilium Envoy → Service/Pod`。内网 Web 按服务在 `k8s.internal.egon.top` 下登记子域名。Rancher 的 `rancher.egon.top` 由 PVE Nginx 转发，各入口的域名、路径、授权和等权轮询由步骤 09 规定。公网流量经受控转发，控制面与数据库等原生协议端点由各自阶段管理。[独立子域名与路由](modules/gateway/README.md#独立子域名与路由)

版本冻结时核对 Cilium 对 Kubernetes、内核、Gateway API CRD 和路由能力的支持。kube-vip 承担 API 自举，MetalLB 承担业务地址分配与二层宣告。[Cilium replacement](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/) · [Cilium Gateway API](https://docs.cilium.io/en/stable/network/servicemesh/gateway-api/gateway-api/) · [MetalLB L2](https://metallb.io/concepts/layer2/) · [kube-vip](https://kube-vip.io/docs/installation/static/)

## 存储与数据

- cephadm 是 Ceph 后端管理入口，独立 Ceph CSI 提供 Kubernetes 卷消费。第 07 步交付 StorageClass/PVC，第 08 步交付集群外文件/对象服务的权限、配额、读写及恢复。
- Ceph 主机运行时按兼容性评估采用 Podman，kubelet 使用 containerd。CSI 优先验证 Ceph-CSI Operator 的 Helm 安装，按所选发行版的成熟度、支持矩阵和完整 PVC 验收确定唯一入口，保留驱动和 sidecar 的升级责任，详见 [07-05](modules/kubernetes/README.md#07-05-ceph-csi-与持久卷)。
- RBD 提供块卷；CephFS/MDS 本轮启用，分别供应 Kubernetes RWX 和独立的外部共享子卷。NFSv4 由 cephadm 管理的 NFS-Ganesha 提供，SMB3 由 Ansible/systemd 管理的 Samba 提供，受管 Linux 可用受限 CephX 直连 CephFS。
- cephadm 管理 RGW，向外部应用和 Loki 提供 S3/HTTPS，分离身份、bucket、配额和生命周期。对象接口与文件共享分别管理数据；同目录跨协议写入需验证身份与锁语义。
- 文件服务直接使用 storage01/02/03 固定地址，内部域名在服务启用时登记。外部经 VPN 接入，服务启动和流量路径独立于 Kubernetes。首期 NFS、SMB、RGW 各一个网关实例，按单网关故障恢复交付，详见[第 08 步](modules/gateway/bootstrap.md#082-交付集群外文件与对象服务)。
- 第 10 步每类服务只装一套 Operator，按环境/业务扩展实例：PostgreSQL 18 + pgvector 由 CloudNativePG 管理（`pg-test`、`pg-platform`、`pg-app`，各 1 主 2 从），Redis Cluster 由 OT redis-operator 管理（`redis-test`、`redis-prod`，各 3 主 3 从，可重建缓存/会话），RabbitMQ 由 Cluster Operator 管理（`rabbitmq-test`、`rabbitmq-prod`，各 3 broker）。数据 Pod 只调度到 storage01–03，每个实例使用独立 Ceph RBD 卷；应用账号、schema 迁移、Redis ACL 和消息拓扑有独立的变更责任。其他依赖由实际应用清单确定。
- 当前所有 VM 共享单 PVE 和单 SSD，独立 OSD 虚拟盘的容量、实际故障域和异机备份进入交付记录。

cephadm 和 CSI 分别管理后端与消费端，版本矩阵覆盖主机运行时、Kubernetes 与 CSI 发行版。[cephadm](https://docs.ceph.com/en/tentacle/cephadm/install/) · [Ceph CSI](https://github.com/ceph/ceph-csi)

## 交付与资源管理

**Kubernetes 组件优先使用 Helm。** 项目维护的 Chart、完整 values、镜像与 OCI 供应由 [07-04](modules/kubernetes/README.md#helm-工具物料与升级)准备，各后续步骤明确安装、升级及恢复方式。Cilium、Headlamp、Rancher、CSI、MetalLB、cert-manager、Runner 与 Argo CD 自身由 admin 维护安装入口，业务 Chart 和应用环境声明由 Argo CD 同步。上游提供版本化 YAML 的组件按官方入口部署，并登记例外。

**GitLab CE + GitLab CI + Harbor + Nexus + Argo CD** 已确认。代码和 MR 在 GitLab，Runner 调用 BuildKit 构建镜像，Harbor 保存 OCI 制品，Nexus 提供约定格式的软件依赖和制品，Argo CD 读取 GitOps 仓库同步应用。

GitLab CE 按步骤 06 关闭内置 Prometheus、Alertmanager 与 Container Registry，Puma 以两个 worker 起步。GitLab exporter 向本机 Alloy 提供指标，第 12 步集中存储、展示和告警。

VM 创建、扩容和维护通过 PVE Web/qm 执行，先核对目标与当前状态，将实际配置和变更结果留档。Ansible 维护主机基线，Argo CD 是业务 Kubernetes 声明的同步入口。多环境按应用和命名空间登记，Git revert 驱动发布回退。[步骤 11](modules/delivery/README.md)

第 11 步部署 Baseline Java 和 SPA。Nexus 提供 Maven/npm 依赖，Harbor 保存镜像和 OCI Chart，Cilium Gateway 按每个环境的独立内网 hostname 分流页面与同源 `/api`。Argo CD 的管理入口为 `https://argocd.k8s.internal.egon.top/`，限定管理 VPN 与 admin 来源。第 10 步数据服务由 admin 和 Operator 维护，第 11 步按已交付的接入合同使用这些服务。数据库迁移与消息语义纳入发布兼容检查，数据恢复遵循第 10 步流程。[应用清单](modules/delivery/APPLICATION-ONBOARDING.md)

## 面板与学习范围

Headlamp 和 Rancher 都纳入 07-04。Headlamp 提供节点、工作负载、事件、日志与 CR 查看，按用户身份遵循 Kubernetes RBAC。Rancher 部署在现有 kubeadm 集群的 infra 角色，单副本学习，登记派生控制器的资源与权限。练习使用 `rancher-learn` 项目及专用 namespace，覆盖用户、项目、Helm 应用与 Fleet，生产对象按既定管理来源变更。

07-04 先使用 PVE 内部 HTTPS 反代与 NodePort 完成登录及 Rancher 回连，08–09 接入 Cilium Gateway。Headlamp 使用 `https://dashboard.k8s.internal.egon.top/`，Hubble UI 使用 `https://hubble.k8s.internal.egon.top/`，通过 VPN 进入管理 VIP。Rancher 使用 `https://rancher.egon.top`，由 PVE Nginx 经固定 Gateway VIP 转发。admin kubeconfig 承担集群恢复入口，Rancher 的状态备份、升级和恢复纳入第 13 步。[07-04 面板步骤](modules/kubernetes/README.md#首次面板访问) · [第 09 步入口迁移](modules/gateway/README.md#headlamprancher-与-hubble-管理入口)

## 可观测性与自愈

**Grafana LGTM（Loki + Grafana + Tempo）+ 完整 Prometheus/Alertmanager（Telegram）+ Grafana Alloy** 已确认（单集群由完整 Prometheus 承担 Metrics 与规则引擎并开启 Exemplars，未来跨集群长期存储时可平滑扩展 Mimir）。

| 数据 | 采集与传送 | 存储、查询和处理 |
| --- | --- | --- |
| 主机/应用/集群指标 | Alloy 按目标归属抓取 exporter，使用 remote write 发送 | 完整 Prometheus 存储（开启 Exemplar）和执行规则，Alertmanager 推送 Telegram，Grafana 展示 |
| 宿主机与服务日志 | 集群外 6 台主机（PVE/admin/dns/harbor/gitlab/nexus）统一用本机 Alloy systemd 采集 journal/文件 | Loki（接 Ceph RGW）保存日志，Grafana 查询 |
| Kubernetes 容器日志 | 10 节点 Alloy DaemonSet 采集本节点容器与存储网关主机日志 | Loki 保存日志，Grafana 按环境、服务、版本与 `trace_id` 关联 |
| 分布式链路（Trace） | 业务应用 OTLP 发送至集群级 Alloy | Tempo（接 Ceph RGW）保存链路并生成 span metrics，支持 Metrics ↔ Traces ↔ Logs 三跳关联 |
| 网络流量 | Hubble 提供 Cilium 流与策略诊断，所需指标交给 Alloy | 统一指标链和网络诊断入口 |
| 分层自愈 | Metrics Server + HPA + Argo Rollouts `AnalysisTemplate` + Argo CD `selfHeal` + NPD + 受控白名单 Webhook + `admin` 外部 Watchdog | 覆盖发布熔断回滚、弹性扩缩、漂移修复、低风险节点自愈与故障域外心跳；严禁自动破坏第 10 步有状态数据 |

同一指标 target 和日志来源配置一个采集所有者。Alloy 的缓冲、读取位置及 remote-write WAL 按本地持久路径和容量管理，Prometheus/Loki/Tempo 中断与恢复纳入验收；Web 入口统一采用独立内网子域名（`grafana`/`prometheus`/`alertmanager.k8s.internal.egon.top`）。[Grafana Alloy](https://grafana.com/docs/alloy/latest/introduction/) · [步骤 12](modules/observability/README.md) · [执行计划](records/12-observability/PLAN.md)

## 安全弹性与扩展

RBAC、PSA、主机安全、密钥轮换和独立备份随基础部署落实。自定义准入、运行时检测、事件扩缩、服务网格和高级计算按业务需要确认能力范围。

第二集群确有需求时，通过既定 PVE Web/qm、Ansible 和 kubeadm 流程建设，独立登记节点/Pod/Service 地址、API 入口和资源预算。Argo CD 按命名空间和集群授权接入，跨集群网络另按实际要求验收。

## 实施和容量交接

1. 第 01–07 步完成主机、VM、管理入口、基础服务和 Linux/CRI。
2. 第 07 步按方案 B 完成十节点、cephadm Ceph、Helm、Kubernetes/Cilium、Headlamp/Rancher、CSI 持久卷与 MetalLB，第 08 步完成最小网关、面板迁移准备与集群外 NFS/SMB/CephFS/S3 验证。
3. 第 09 步交付业务域名/TLS/策略，第 10 步交付 PostgreSQL-pgvector、Redis Cluster、RabbitMQ 和实际追加的数据依赖。
4. 第 11 步完成 GitLab CI 到 Argo CD 的 Java/SPA 发布链和业务验收，第 12 步部署已确认观测栈，第 13 步完成安全与恢复交接。

首批 VM 翻倍扩容 10 台 Kubernetes 节点后合计 88 vCPU、186 GiB 内存、488 GiB 系统盘。第 10 步将三块 OSD 虚拟盘原位扩至每块 120 GiB，合计 360 GiB。十台 Kubernetes 节点为 68 vCPU / 152 GiB（宿主机实配 125.51 GiB，按实际工作集控制超分水位）。统一核算 OS、Ceph、Headlamp、Rancher 及其派生组件、构建缓存、仓库、Prometheus/Loki 数据及 Alloy 本地状态的实际占用，按目标保留期和恢复余量交付。[VM 台账](inventory/vms.yaml)
