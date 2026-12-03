# 07 十节点、Ceph、Kubernetes 与持久卷

[整体工作](../../README.md) · [上一步](../vm-foundation/provisioning.md) · [下一步](../gateway/bootstrap.md) · [角色组合与控制权](../vm-foundation/provisioning.md#4-按能力组合角色)

本步骤从十台 Kubernetes 节点建机开始，依次交付节点基线与 containerd、cephadm 外部 Ceph、Kubernetes/Cilium、Headlamp 与 Rancher、Ceph CSI 持久卷和 MetalLB L2 业务 VIP。07-04 同时准备 Helm 管理工具，Headlamp 用于日常查看，Rancher 用于集群管理学习。Ceph 先单独建成并验收，再建集群，最后在两边都健康时接入 CSI。Gateway API 与集群外 NFS/SMB/CephFS/S3 服务由[第 08 步](../gateway/bootstrap.md)交付。

系统配置由 admin 的 Ansible 统一维护：`k8s_node` 管节点基线，`ceph_host`/`ceph_cluster` 管 Ceph，`k8s_cluster` 编排 kubeadm，`ceph_csi` 在两边就绪后接入。每个子步骤交付脚本和检查结果，正式执行由管理者运行整组入口，结果写入 `records/`。[依赖顺序](../../bootstrap/README.md) · [资源容量](../../SELECTIONS.md#实施和容量交接)

| 子步骤 | 工作 | 完成后可交接 | 状态 |
| --- | --- | --- | --- |
| [07-01](#07-01-十台节点建机与-base) | 克隆十台节点，storage 加 OSD 空盘并调整内存，跑 `base` | 十台身份唯一、已接入内网能力的 VM | **已完成** · [执行记录](../../records/07-node-baseline/2026-11-25-07-01-k8s-vms.md) |
| [07-02](#07-02-节点基线与-containerd) | OS 与资源基线、containerd、CRI 自测 | 十节点 RuntimeReady | **已完成** · [执行记录](../../records/07-node-baseline/2026-11-25-07-02-k8s-node-cri.md) |
| [07-03](#07-03-cephadm-外部-ceph-集群) | cephadm 建 Ceph，RBD 池与 CephFS/MDS | `HEALTH_OK`、受限客户端读写 | **已完成** · [执行记录](../../records/07-node-baseline/2026-11-25-07-03-cephadm.md) |
| [07-04](#07-04-kubernetes-与-cilium) | Helm、kube-vip、kubeadm 三控制平面 + 七 Worker、Cilium/Hubble、Headlamp、Rancher | 十节点、网络、HA 和内部入口已验证，待 VPN 浏览器与学习验收 | 已部署到 ProdPVE92 |
| [07-05](#07-05-ceph-csi-与持久卷) | Ceph CSI、RBD/CephFS StorageClass、快照 | PVC 动态供应、扩容、重建保持、RWX | 已部署并通过自动验收 · [执行记录](../../records/07-node-baseline/2026-11-25-07-05-ceph-csi.md) |
| [07-06](#07-06-metallb-l2-业务-vip) | MetalLB 地址池 `172.22.92.201–210` 与 L2 宣告 | LoadBalancer VIP 连通、宣告节点切换与回收 | 已部署并通过自动验收 · [执行记录](../../records/07-node-baseline/2026-11-25-07-06-metallb.md) |

## 前置与地址

- [05–06 合并阶段](../vm-foundation/provisioning.md)的五台基础服务 VM、内网 DNS、NTP、CA、Nexus、Harbor、GitLab 与备份恢复演练已验收。
- 克隆第一批 VM 前，确认 05–06 已完成[制品源交接](../vm-foundation/provisioning.md#制品源交接)。在 admin 运行 `ansible-playbook playbooks/verify-artifact-sources.yml --limit foundation_hosts`，验证基础服务节点实际读取 Harbor 镜像层及 Nexus 制品。PVE 克隆脚本也会先校验两个私服的内部 HTTPS 入口。
- 节点网络为 `172.22.92.0/24`，Pod 为 `10.244.0.0/16`、每节点 `/24`，Service 为 `192.168.20.0/24`，服务域为 `cluster.local`。
- API VIP 为 `172.22.92.100`，名称为 `api.k8s.internal.egon.top`，由 kube-vip 在控制平面 host network 中自举。业务池 `172.22.92.201–210` 由 MetalLB L2 唯一分配并宣告。
- 登记 Kubernetes、Helm、Cilium、kube-vip、Headlamp、Rancher、MetalLB、Ceph/Podman、Ceph CSI 的兼容版本和镜像摘要。Chart 与镜像由 Harbor 供应，软件包经 Nexus 供应，执行要求见本节的 [Helm 工具、物料与升级](#helm-工具物料与升级)。

## 07-01 十台节点建机与 base

沿用 [05 第 3 节的单台建机标准步骤](../vm-foundation/provisioning.md#3-单台-vm-建机与基础检查标准步骤)，按批克隆 `cp01–03`、`infra01–02`、`storage01–03`、`worker01–02`（VMID `1001–1010`）。

1. **节点与 storage 规格定版（含 07-03 后十台 K8s 节点规格翻倍）。** 初始克隆时三台 storage 为 `4 vCPU / 12 GiB`、其余七台为 `2C/4G`–`4C/8G`；随后按宿主机余量将十台 K8s VM（`1001–1010`）统一翻倍至 `68 vCPU / 152 GiB` 内存（storage 为 `8 vCPU / 24 GiB`），系统盘 `32 GiB`（`scsi0`），另附加 `80 GiB` 独立空白虚拟盘作为 OSD（`scsi1`，`discard=on,iothread=1,ssd=1`）。15 台 VM 合计 `88 vCPU / 186 GiB` 内存、`488 GiB` 系统盘 + `240 GiB` OSD 盘（共 `728 GiB`，低于 `local-lvm` 约 `757.79 GiB` 可用容量），已写入 [VM 台账](../../inventory/vms.yaml)。第 10 步将存储盘原位扩至每台 120 GiB，台账和新建规格已同步。
2. **OSD 盘只挂载不初始化。** 不分区、不建文件系统、不写入 `/etc/fstab`，由 [check-raw-osd-disk.py](../../ansible/scripts/check-raw-osd-disk.py) 核验空盘并记录 `scsi1`、序列号和 `/dev/disk/by-id` 稳定标识。
3. **分批克隆与采集指纹。** 在 `ProdPVE92` 使用 [provision-k8s-vms.sh](../../ansible/scripts/provision-k8s-vms.sh) 先做 `--action preflight --batch all` 检查，再按 `cp`、`infra`、`storage`、`worker` 分批执行 `--action clone`（或 `--batch all`）；脚本会自动等待 SSH 端口就绪并采集 ED25519 公钥写入 `/root/cnpl-pve9/k8s-known_hosts.batch`，供核对后导入 `admin` `/home/ops/.ssh/known_hosts`。
4. **应用 `base` 与只读复验。** 从 `admin` 运行 `playbooks/base.yml --limit k8s_nodes -e @/home/ops/.cnpl-root-pw.json`（临时口令哈希文件用后即删），一次应用 `base`、`dns_client`、`ntp_client`、`trust_client`、`repo_client`、`registry_client` 与 `host_firewall`；随后执行 `base.yml` 幂等重跑、控制台 `root` 登录检查、`qm reboot` 分批重启复验，以及 [verify-07-01.yml](../../ansible/playbooks/verify-07-01.yml) 制品源、15 节点唯一性、内网 DNS 与 storage 原始空盘核验。
5. **宿主机余量与收口。** 15 台 VM 齐开后在 `ProdPVE92` 执行 `provision-k8s-vms.sh --action post-verify --batch all`（记录 `free -h`、`pvesm status` 和 `lvs`）和 `--action mark-done --batch all` 清理 `remaining-vms.txt`。

**验收：** 十台 hostname、IP、MAC/UUID、`machine-id`、主机指纹逐台唯一；Cloud-Init `done`、SELinux `Enforcing`；storage 的 `80 GiB` OSD 盘为原始空设备；[verify-07-01.yml](../../ansible/playbooks/verify-07-01.yml) 零变更通过。

## 07-02 节点基线与 containerd

1. 只读复核 Rocky 版本、CPU、内存、网卡、磁盘和私网路由，确认无已有集群状态或持久数据。
2. 复用 `base` 的 ops、sudo、SSH 和 SELinux 基线；`k8s_node` 声明节点通信、Overlay、仓库及管理所需端口，由 `host_firewall` 合并。变更时保留第二条管理连接和回退路径。
3. 关闭 swap，配置 cgroup、内核模块、转发和必要 sysctl，按角色记录 OS、kubelet 与存储守护进程的资源预留。storage 节点为后续 MON/MGR/OSD/MDS 单独留预算。
4. 安装锁定版本的 containerd、runc、crictl、kubeadm、kubelet、kubectl；配置 systemd cgroup、sandbox 镜像、Harbor 镜像端点与内部 CA 信任。
5. 用固定摘要镜像执行 host-network sandbox 和真实容器运行检查，保存退出码、日志和 AVC 结果。
6. 重跑幂等检查，分批重启后复核登录、时间、源、挂载和 CRI。

storage 节点必须先完成本步骤再进入 07-03：containerd 与 cephadm 使用的 Podman 共存，两者的进程、数据目录和资源预算要先分清。

**验收：** 十节点 RuntimeReady，CRI 自测通过且无未处理 AVC；swap、内核参数、防火墙重启后持续生效；OSD 盘未被使用。

## 07-03 cephadm 外部 Ceph 集群

1. **主机准备（`ceph_host`）。** 在三台 storage 安装与 Ceph 版本匹配的 Podman、lvm2 和 cephadm。防火墙仍由 `host_firewall` 维护：预先放行 MON（`3300`、`6789`）、MGR/OSD/MDS（`6800–7300`）所需来源，cephadm 命令使用 `--skip-firewalld`，并在 bootstrap、每次 daemon 部署和升级后检查规则差异。[cephadm 安装前置](https://docs.ceph.com/en/tentacle/cephadm/install/) · [cephadm 命令与防火墙选项](https://docs.ceph.com/en/tentacle/man/8/cephadm/)
2. **Bootstrap。** 在 storage01 执行 `cephadm bootstrap`，使用 `--skip-monitoring-stack`（监控接入第 12 步），镜像来自 Harbor。纳入 storage02/03，三台各部署 MON 和 MGR（MGR 一主一备即可）。保存 FSID、MON 端点与管理凭据引用。
3. **OSD。** 按 07-01 登记的稳定设备标识显式声明 OSD，不使用 `--all-available-devices`。三副本，CRUSH 故障域为 host，并按 storage 内存调低 `osd_memory_target`。
4. **池与文件系统。** 建立 Kubernetes 专用 RBD 池，以及 CephFS 文件系统；storage01、storage02 各一个 MDS，验收一 active、一 standby。为 Kubernetes CSI 预建专属 subvolume group。
5. **验证。** `ceph -s` 为 `HEALTH_OK`，记录 daemon/设备实际位置和池容量；用受限 CephX 身份从 admin 完成 RBD 与 CephFS 读写，验证越权拒绝。逐台重启 storage 后集群自动恢复。

当前三台 storage 共享同一 PVE 和同一 SSD，三副本只覆盖 VM/OSD 级故障，整机或 SSD 故障依赖异机备份，投产可用性按这一事实评审。[Ceph 硬件预算](https://docs.ceph.com/en/tentacle/start/hardware-recommendations/)

**验收：** FSID、daemon/设备映射、池状态、容量和故障域已记录；MDS active/standby 切换通过；受限客户端读写和拒绝通过。

## 07-04 Kubernetes 与 Cilium

使用 [07-04 执行说明](control-plane/README.md)中的分段入口。脚本覆盖物料、自举、网络与 HA 检查、面板安装和内部入口。已执行 ProdPVE92 部署，实际端口、验证结果与待验项见[部署记录](../../records/07-node-baseline/2026-11-25-07-04-kubernetes.md)。部署前的检查见[交付检查记录](../../records/07-node-baseline/2026-11-25-07-04-delivery.md)。

### Helm 工具、物料与升级

1. admin 作为原生 Helm release 的执行端，安装官方发布的 Helm CLI，校验包摘要及可用签名，记录 CLI 版本与 Kubernetes 兼容性。复用 07-02 已安装的 kubectl，检查它与本次 API Server 的版本匹配。Mac 可执行渲染与检查，运行验收在本轮 VM 集群完成。操作前核对 context、API 地址、集群 UID 和 namespace。
2. 每次安装或显式升级选取兼容的稳定版本，记录 Chart 版本、appVersion、包摘要、镜像 Digest、values 提交和结果。普通幂等重跑使用已验收物料，升级入口负责候选版本的检查、执行与复验。
3. 上游 Chart 下载校验后以 OCI 制品保存到现有 Harbor 的专用 Chart 项目。创建该项目及发布/只读 robot 身份，验证 `helm push`、`helm pull`、内部 CA 和依赖供应。逐项处理 Chart 模板中的原始镜像地址及依赖仓库，确保部署时能从登记物料链取得所有镜像。[Helm OCI 仓库](https://helm.sh/docs/topics/registries/)
4. 对应阶段的实施目录保存非敏感 values、版本/来源清单、CR 声明和操作入口。每个 release 登记 name、namespace、唯一执行者、Chart 来源、资源清单、CRD 策略和备份位置。完整 values 覆盖网络、存储、调度、资源与 Secret 引用，升级时比较现用配置和候选默认值。
5. Secret 通过现有受控流程注入，values 优先引用已有 Secret。必须经 Helm 传入口令时使用仓库外 `0600` 临时文件，并保护 Helm release 存储及备份。渲染输出可能包含 Secret，保存在受限目录，验收记录只保留脱敏结果。
6. 自建 Chart 执行 `helm lint`，所有 Chart 用 `helm template` 检查模板结果，API 条件具备后再校验服务端准入。分批交付 CRD、控制器与实例 CR，等待 Established、webhook Ready 和控制器就绪后提交 CR。`crds/`、templates 和 hooks 的升级行为各有区别，按所选 Chart 登记实际 CRD 生命周期。[Helm CRD 管理](https://helm.sh/docs/chart_best_practices/custom_resource_definitions/)
7. 原生 release 使用 `helm upgrade --install`，显式传入 release、namespace、版本或已校验本地包、完整 values、等待和超时参数。执行后检查 `helm status`、`helm history` 和阶段实际业务结果。失败先保存事件、Job 日志和差异，再按组件流程恢复，普通可逆资源可恢复上一成功 revision，CRD、数据及 Rancher 状态按第 13 步处理。CLI 等待与失败回退选项按实际 `helm upgrade --help` 校验。[Helm 升级](https://helm.sh/docs/helm/helm_upgrade/)

Cilium、CSI、MetalLB、Headlamp、Rancher 的安装入口由 admin 维护，Rancher 派生 system charts 由 Rancher 管理。PVE/VM、kubeadm、kube-vip 静态 Pod 及 cephadm 沿用对应的主机管理流程。第 10 步补充数据控制器的安装，第 11 步交付业务 Chart 与 Argo CD 应用发布，第 12 步按 Chart 部署观测栈。每一步登记实际写入者及恢复入口。

### 管理工具与集群自举

1. 按上节准备 Helm、kubectl、Chart、镜像、完整 values 和升级入口。核对 Rancher 对本次 Kubernetes 版本的支持矩阵及 Helm/Chart 兼容性，把两套面板及 Rancher 派生控制器的 requests、limits、滚动升级余量计入 infra01/02 的实际 Allocatable。
2. 准备 kubeadm 配置，显式设置 `podSubnet=10.244.0.0/16`、`serviceSubnet=192.168.20.0/24`、controller-manager 每节点 IPv4 CIDR 掩码 `/24`，并配置 kubelet 资源预留和 API SAN（含 `172.22.92.100` 与 `api.k8s.internal.egon.top`）。在 cp01 用 kube-vip 静态 Pod 建立 API VIP，按所选版本处理引导身份（`super-admin.conf`），再执行 `kubeadm init`，采用 stacked etcd 并跳过 `addon/kube-proxy`。
3. 加入 cp02、cp03，各自部署 kube-vip，再加入 infra、storage、worker 七台 Worker。CNI 安装前记录节点暂时 NotReady 的预期状态，storage 节点打污点并限制可调度负载。admin 保存受控 kubeconfig，登记 context 与集群 UID。
4. 用上游 Cilium Chart 安装 `cilium` release，namespace 为 `kube-system`。values 设置 `kubeProxyReplacement=true`、`ipam.mode=kubernetes`，消费 kube-controller-manager 分配的 Node PodCIDR，`k8sServiceHost`/`k8sServicePort` 指向可直达的 API 端点。按 Overlay 路线设置隧道与 MTU，启用 Hubble Relay/UI。核对实际 Pod 地址、内核、socket-LB、BPF 挂载和客体网卡，等待 Cilium 网络、节点 Ready 及 Hubble 组件依次收敛。Gateway API 在第 08 步通过升级同一 release 启用，Cilium LB IPAM 地址池保持空配置。
5. 验证 ClusterIP、CoreDNS、跨节点 Pod 通信和主机到 Service 的路径，验证 API VIP 切换与 etcd 多数派，再安装面板并验收三个 NodePort。

[kube-proxy replacement](https://docs.cilium.io/en/stable/network/kubernetes/kubeproxy-free/) · [kube-vip 自举](https://kube-vip.io/docs/installation/static/)

### 首次面板访问

07-04 使用已有 PVE Nginx 作为内部 HTTPS 入口，后端连接已验证的 NodePort。Headlamp 等 Web 使用 `console.k8s.internal.egon.top` 的首级路径，Rancher 使用 `rancher.egon.top` 根路径。两个名称的内部 DNS 首先指向 `172.22.92.1`，分别签发包含实际 hostname 的证书，VPN 客户端使用内网解析和可信 CA。Headlamp 使用 `/dashboard/`，Hubble UI 使用 `/hubble/`。第 08–09 步迁入 Cilium Gateway 后保留 Console 兼容入口，日常访问使用[第 09 步登记的独立子域名](../gateway/README.md#独立子域名与路由)。

- 补齐 VPN 到 `172.22.92.1:443` 的 PVE input 授权，以及到 DNS `172.22.92.11` 的 UDP/TCP 53 路由与 PVE forward，复核 DNS 主机现有 VPN 来源规则，沿用现有管理来源集合。分别从 VPN 客户端验证解析和 HTTPS，记录本批规则及回退配置。
- Helm 管理各组件的 ClusterIP Service，07-04 入口脚本为 Headlamp、Hubble UI、Rancher 单独管理 HTTP NodePort Service。API 分配的三个端口登记在 `ports.json`。PVE Nginx 代理到 infra 节点上的本地 Ready 后端。验证 Host、`X-Forwarded-Proto: https`、`X-Forwarded-Port: 443`、可信 `X-Forwarded-For`、WebSocket Upgrade 和长连接超时。内部虚拟主机的访问规则只覆盖已登记的来源。
- 在主机防火墙及 Cilium 数据面限制 NodePort 来源为该反代路径。从 VPN、PVE、非管理节点和公网分别验证成功与拒绝，按实测源地址设置策略，尤其核验 eBPF NodePort 路径。
- Rancher Pod 通过内网 DNS 与 PVE 入口验证 `https://rancher.egon.top` 的 CA 和 `/ping`。Fleet local 控制器通过集群内 `rancher-internal` Service 导入，Rancher 的聚合 API 使用独立端口。浏览器验证认证后的 WebSocket。Headlamp 经私网 HTTPS 登录，使用只读 Kubernetes 权限。
- Hubble UI values 设置 `hubble.ui.baseUrl=/hubble/`，外层代理保留前缀，UI 内置 Nginx 负责其内部 API 路径处理。`/hubble` 精确重定向到 `/hubble/`，通过该地址验收 Relay 与真实 Flow。所有面板的 TLS Secret/反代私钥按现有 PKI 流程管理，秘密引用记入交接。[Hubble UI 子路径模板](https://github.com/cilium/cilium/blob/v1.20.4/install/kubernetes/cilium/templates/hubble-ui/_nginx.tpl)

### 安装 Headlamp

1. 使用 Headlamp 上游 Chart 创建 `headlamp` release 和同名 namespace，调度到 infra 角色，单副本起步，设置资源请求和限制。values 设置 `config.baseURL=/dashboard`，访问 `https://console.k8s.internal.egon.top/dashboard/`，反代保留路径前缀，Chart 自带 Ingress 保持关闭。核对所选版本的回调及静态资源路径。[Headlamp Chart 配置](https://github.com/kubernetes-sigs/headlamp/blob/main/charts/headlamp/values.yaml)
2. 创建独立登录身份，首期按节点、工作负载、事件、日志与后续 CR 查看需要授予只读 RBAC。短期 ServiceAccount Token 经受控渠道签发，记录续期入口。values 设置 `clusterRoleBinding.create=false`，渲染检查 Pod ServiceAccount 的绑定，再按功能单独授予最小权限。日常写操作使用另外登记的受限身份。
3. 浏览器验证子路径登录、静态资源、深层刷新、十节点与 Pod 列表、日志和事件，并验证过期 Token、未授权资源和越权写入的拒绝。CPU/内存即时指标在 Metrics API 已交付时验收，尚缺该 API 时在记录中列明。扩为多副本时按第 09 步配置轮询并验收会话跨副本访问。

[Headlamp Helm 安装](https://headlamp.dev/docs/latest/installation/in-cluster/) · [Headlamp 身份与权限](https://headlamp.dev/docs/latest/installation/security/)

### 安装 Rancher 并完成学习

1. 在当前 kubeadm 集群的 `cattle-system` namespace 使用 Rancher stable Chart 安装 `rancher` release，单副本、infra 调度，登记 Rancher/webhook/Fleet 等实际创建组件及总资源占用。本轮学习接受面板随该集群故障中断，恢复入口由 admin 的 kubeconfig 提供。实施时核对发布版支持矩阵并记录实际版本。
2. Helm values 设置 `hostname=rancher.egon.top`，初始化时将 Rancher 的 `server-url` 设置并核验为 `https://rancher.egon.top`，证书 SAN 包含 `rancher.egon.top`。其余 values 设置 `replicas=1`、`ingress.enabled=false`、`tls=external`、`privateCA=true`、`agentTLSMode=strict`、`service.type=ClusterIP` 和 `networkExposure.type=none`。临时 NodePort 由 07-04 入口声明管理。在 `cattle-system` 预置 `tls-ca` Secret 的 `cacerts.pem`，与反代证书的 CA 链一致。该外部 TLS 路线由现有 PKI 签发证书，渲染时核对证书资源及依赖。[Rancher Chart 配置](https://ranchermanager.docs.rancher.com/getting-started/installation-and-upgrade/installation-references/helm-chart-options)
3. 按上游私有仓库流程准备 server、agent、webhook、Fleet 和安装任务镜像，镜像从 Harbor 取得。检查 Chart 自动安装的 system charts 及其联网需求，记录受控出口或本地物料来源。管理员初始口令沿用总览的受控输入，通过权限为 `0600` 的临时 values 注入并保护 Helm release Secret，登录后登记管理账号及轮换流程。
4. 确认 Rancher 自动识别宿主 `local` 集群，再建立 `rancher-learn` 项目和专用学习 namespace、配额、学习用户与角色。完成资源查看、受限账号登录、在学习 namespace 安装/升级/回退一个无状态 Helm 应用及权限拒绝验证。Fleet 练习使用独立仓库和目录，在 `fleet-local` 创建 GitRepo，`targetNamespace` 指向预建学习 namespace，配置专用部署 ServiceAccount 与目标 RBAC 并验证越界拒绝。每个练习对象登记唯一写入者。宿主集群由 kubeadm/Ansible 维护，业务发布由第 11 步的 Argo CD 负责。[注册集群能力](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/kubernetes-clusters-in-rancher-setup/register-existing-clusters) · [Fleet GitRepo 与部署身份](https://fleet.rancher.io/how-tos-for-users/gitrepo-add)
5. 验证浏览器登录、local 集群状态、agent/webhook 健康、WebSocket 和 Pod 内 HTTPS 回连。备份 Rancher 配置与集群状态后按第 13 步演练恢复，学习应用的清理范围按 release/namespace/UID 登记。[Rancher 安装与私有仓库](https://ranchermanager.docs.rancher.com/getting-started/installation-and-upgrade/other-installation-methods/air-gapped-helm-cli-install)

### 验收与升级交接

十节点 Ready，标签、污点、资源预留和 Node Allocatable 与登记一致，`cilium status`、Service/DNS/跨节点路径和 API VIP 切换通过。Headlamp、Rancher、Hubble UI 均有浏览器操作记录，两套管理面板的 TLS、身份、拒绝路径和实际资源占用已核验。记录 release/namespace、Chart 版本与摘要、values 提交、回退 revision、CRD 归属及 Rancher 派生组件。

原生 Helm release 的安装与显式升级由 admin 执行，先保存历史 values 和 manifests，再核对变更、升级和业务检查。控制器 CRD、Rancher 状态及持久数据按组件升级流程恢复。第 11 步的应用部署边界见[应用接入现有数据服务](../delivery/README.md#应用接入现有数据服务)。

## 07-05 Ceph CSI 与持久卷

实际配置、前检与验收入口见 [07-05 执行说明](../storage-data/csi/README.md)。

1. 使用一套独立上游 Ceph CSI 驱动，按[CSI 选型](../../SELECTIONS.md#存储与数据)核对稳定版本。优先评估 Ceph-CSI Operator 的 Helm 安装，先验证兼容矩阵、CRD、驱动配置与下面的完整 PVC 验收。上游目前标注 Operator Helm 安装为 experimental，旧的分驱动 Chart 在 Ceph-CSI v3.18 中已弃用。实施时若所选发行版的 Chart 仍未满足验收，使用该版官方 YAML 并登记例外及升级方式。[Operator 安装状态](https://ceph.github.io/ceph-csi-operator/installation/) · [Ceph CSI 发布说明](https://github.com/ceph/ceph-csi/releases)
2. 配置实际 MON 列表、`clusterID` 与受限 CephX Secret，RBD 与 CephFS 分别授权，CephFS 绑定 07-03 预建的 Kubernetes 专属子卷组。分别验证 provisioner 与节点挂载身份的实际权限。外部共享目录不交给 CSI 的动态删除流程。
3. 建立 RBD（RWO）与 CephFS（RWX）StorageClass，设定扩容和回收策略，安装 snapshot-controller 与 VolumeSnapshotClass。
4. 验证 PVC 创建、挂载、文件校验、在线扩容、Pod 跨节点重建、CephFS 多 Pod RWX、受控删除；用有状态验收应用完成“写入 → 重建 → 重读”和快照恢复，记录原卷、恢复卷和校验值。

[Ceph CSI](https://github.com/ceph/ceph-csi) · [CSI Operator](https://ceph.github.io/ceph-csi-operator/)

**验收：** 两种 StorageClass 动态供应、扩容、重建保持、RWX 与快照恢复均通过。

## 07-06 MetalLB L2 业务 VIP

使用 [07-06 执行说明](metallb/README.md)中的分段入口。实测 VIP、切换耗时和回收结果见[执行记录](../../records/07-node-baseline/2026-11-25-07-06-metallb.md)。

1. 用 MetalLB 上游 Chart 安装 `metallb` release，namespace 为 `metallb-system`。按所选 Chart 关闭 FRR/FRR-K8s 等本轮 L2 路线用不到的组件，核对渲染后的 DaemonSet 与权限。CRD 和 webhook 就绪后配置 `IPAddressPool` `172.22.92.201–210` 与 `L2Advertisement`，宣告节点限定为 infra01/02。Cilium LB IPAM 保持未配置地址池。[MetalLB Helm 安装](https://metallb.io/installation/)
2. 用最小 HTTP 应用和 `type: LoadBalancer` Service 验证：获得池内地址，从 admin 可达（VPN 客户端访问业务池由第 09 步按授权开放）。
3. 通过暂停当前 speaker，自动验收 VIP 漂移至另一台 infra 并恢复访问。删除 Service 后验收地址回收与再次分配。整台宣告 VM 停机的演练在维护窗口完成。

**验收：** VIP 只由 MetalLB 分配，宣告与漂移正常，地址池不与 API VIP 和节点地址冲突。

## 交接给第 08 步

| 交接项 | 应有证据 |
| --- | --- |
| 节点 | 十台身份唯一、资源和盘位映射、containerd 版本与 CRI 自测、重启复验。 |
| Ceph | FSID、daemon/设备映射、池与 CephFS 状态、MDS 切换、受限客户端读写。 |
| Kubernetes | 十节点 Ready、etcd 多数派、API VIP 切换、Cilium 与 Hubble 状态。 |
| Helm 与面板 | Helm/kubectl 版本、Chart 与 values 清单、Headlamp/Rancher 登录和权限验证、学习 namespace、Rancher 回连及容量记录。 |
| 面板入口迁移 | `console.k8s.internal.egon.top` 首级路径表、证书、Rancher 入口、PVE 反代、NodePort 和允许来源，交给第 08–09 步迁移至 Gateway 并撤销临时入口。 |
| 持久卷 | RBD/CephFS 动态供应、扩容、重建保持、RWX 与快照恢复。 |
| 业务 VIP | MetalLB 地址池、L2 宣告和漂移记录。 |
| 恢复材料 | etcd 快照、PKI、Ceph 配置与密钥引用的异机副本。 |
| 能力边界 | VM、OSD 和物理宿主机故障结果分别登记，单宿主机共同故障域写入交付。 |
