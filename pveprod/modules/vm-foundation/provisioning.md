# 05–06 合并实施：集群外基础服务与批量建机

[整体部署顺序](../../README.md) · [上一步，admin 引导](admin-bootstrap.md) · [服务配置规范（06）](services.md) · [下一步，十节点基线](../kubernetes/README.md)

本阶段将原“05 批量建机”与“06 集群外基础服务”合并为**同一阶段按服务单元一次闭环推进**：每台基础服务 VM 从建机、`base` 到自身服务部署、客户端试接入均在同一步连续完成，不再在 05 与 06 之间来回折返；待全部基础服务、CA 与备份恢复均验收通过后，再批量克隆十台 Kubernetes 节点并**一步到位**直接接入已验证的内网 DNS、NTP、CA 与软件源。全部建成后共有 15 台 Rocky VM，分配 54 vCPU、92 GiB 内存和 488 GiB 系统盘（共享同一 PVE 物理故障域）。[物理放置与身份核对](../../inventory/vms.yaml) · [容量与常驻组件](../../SELECTIONS.md#实施和容量交接) · [各基础服务配置规范](services.md)

**当前实施进度（单台独立记录见 `records/`）：**

| 单元 | 目标范围 | 当前状态 | 记录文档 |
| --- | --- | --- | --- |
| 00 预检 | 宿主机容量、`local-lvm`、`vmbr1`、14 个待建 VMID、`admin` 控制端 | **已完成** | [预检记录](../../records/05-vm-provisioning/2026-11-24-preflight.md) |
| 01 `dns` | VM `911` 建机、`base`、BIND9 内部 DNS、NTP 服务端与已就绪节点切流 | **已完成** | [VM 建机](../../records/05-vm-provisioning/2026-11-24-01-dns.md) · [DNS/NTP 服务](../../records/05-vm-provisioning/2026-11-25-01-dns-ntp-service.md) |
| 02 内部 CA | `pki_service`（离线根私钥 + 叶证书签发）与 `trust_client` 分发至 `admin`/`dns`/`gitlab` | **已完成** | [内部 CA 记录](../../records/05-vm-provisioning/2026-11-25-02-internal-ca.md) |
| 03 `gitlab` | VM `913` 建机、`base`、GitLab CE 19.5.8 部署、内部 TLS 与 PVE `gitlab.egon.top` 反代 | **已完成** | [VM 建机](../../records/05-vm-provisioning/2026-11-24-02-gitlab.md) · [GitLab 服务](../../records/05-vm-provisioning/2026-11-25-03-gitlab-service.md) |
| 04 `nexus` | VM `914` 建机 + `base`（直接接入内网 DNS/NTP/CA）+ 部署 DNF/RPM 与 Nexus 依赖仓库 + `repo_client` 接入 | **已完成** | [Nexus 部署与服务验收](../../records/05-vm-provisioning/2026-11-25-04-nexus.md) |
| 05 `harbor` | VM `912` 建机 + `base` + 部署 Harbor、项目权限与种子镜像 + `registry_client` 验收 | **已完成** | [Harbor 部署与服务验收](../../records/05-vm-provisioning/2026-11-25-05-harbor.md) |
| 06 备份与恢复 | DNS、CA、Nexus、Harbor、GitLab 异机/域外备份与隔离恢复演练（当前由 `ProdPVE92` 模拟目标） | **已完成** | [备份与恢复演练](../../records/05-vm-provisioning/2026-11-25-06-backup-restore.md) |
| 07 十台 K8s 节点 | 已移至[步骤 07-01](../kubernetes/README.md#07-01-十台节点建机与-base)，与节点基线、Ceph、Kubernetes 连续推进 | 移交 07 | — |

## 前置条件

- `admin`（VMID `915`）的 Cloud-Init、网络、软件源、Guest Agent 与重启已验收，[04 的 Ansible 控制端](admin-bootstrap.md)已交付。
- 部署公钥已核对并在 `ProdPVE92` 保存为 `/root/cnpl-pve9/deploy.pub`，`env.sh` 与 `/root/cnpl-pve9/remaining-vms.txt` 就绪。
- 核对 [VM 规划台账](../../inventory/vms.yaml) 的名称、VMID、IP、存储和内存预算。
- inventory 区分集群外 `foundation_hosts`（`admin`、`dns`、`harbor`、`gitlab`、`nexus`）与十台 `k8s_nodes`。`infra01/02` 是 K8s 基础设施工作节点，不承担基础服务或出网网关角色。

## 1. 准备当前 PVE Shell 与待建清单

**位置为 PVE Node → Shell，root，Bash。** 每次新建会话先执行 `source /root/cnpl-pve9/env.sh`，并加载 [04 的 `clone_rocky` 函数](admin-bootstrap.md#1-恢复参数并定义克隆函数)。

`/root/cnpl-pve9/remaining-vms.txt` 保存尚未创建的 VM 行（每行依次为 `VMID hostname vcpu ram_gib disk_gib ip`）；每台建机、初始化并验收通过后，从该清单移出对应行，避免重复创建或误操作已运行机器：

```text
1001 cp01      2  4 32 172.22.92.101
1002 cp02      2  4 32 172.22.92.102
1003 cp03      2  4 32 172.22.92.103
1004 infra01   4  6 32 172.22.92.104
1005 infra02   4  6 32 172.22.92.105
1006 storage01 4  6 32 172.22.92.106
1007 storage02 4  6 32 172.22.92.107
1008 storage03 4  6 32 172.22.92.108
1009 worker01  4  8 32 172.22.92.109
1010 worker02  4  8 32 172.22.92.110
```

> `storage01/02/03` 同时承担 Ceph、文件/对象网关与受限 K8s Worker，每台 `6 GiB` 为原起步值；[07-01](../kubernetes/README.md#07-01-十台节点建机与-base) 建机时调高内存并加 OSD 空盘，第 08 步启用 NFS/RGW/Samba 前再核算余量。

## 2. 合并推进顺序（同一步一次闭环）

每单元遵循统一顺序：**克隆启动 → 首启指纹与 `known_hosts` → `base` 初始化 →（若为服务机）部署并验证该服务 → 客户端试接入与回退核对 → 独立记录归档**。

### 单元 A：`dns` 服务化与内网时间/解析切换
1. 在已通过 `base` 的 `dns`（`172.22.92.11`）部署 `dns_server`（权威区 `internal.egon.top` 及 `mgmt`、`k8s`、`svc` 子域，登记 `admin`、`dns`、`gitlab`、`nexus`、`harbor`、`ProdPVE92` 与后续 K8s 节点记录，外部转发使用 `114.114.114.114` 不指回自身）。
2. 将 `ntp_server` 从“仅上游同步”切换为正式服务模式（`ntp_server_serve_clients: true`，允许 `172.22.92.0/24`），在 `host_firewall` 放行 DNS（`53/tcp,udp`）与 NTP（`123/udp`）。
3. 先在 `admin` 试点切换 `dns_client` 与 `ntp_client` 指向 `172.22.92.11`（保留回退路径），随后同步更新已建好的 `gitlab`（`172.22.92.13`），验证系统解析器内/外域名查询、时间同步与重启持久性。按需在 PVE 规则中开放 VPN 客户端访问内网 DNS。

### 单元 B：内部 CA 与系统信任链
1. 建立内部 CA（`pki_service`，根私钥离线/受控保存，服务叶私钥各自生成），确认签发与续期规程。
2. 部署 `trust_client` role，将公开根证书分发至 `admin`、`dns`、`gitlab` 并在 `base.yml` 中启用，实测 TLS 校验通过；在 `admin` 保留独立恢复副本。

### 单元 C：`gitlab` 服务化（补齐接入 + GitLab CE）
1. 将已建好的 `gitlab`（`172.22.92.13`）重跑 `base.yml --limit gitlab` 接入已验收的内网 DNS、NTP 与内部 CA 信任。若 Nexus 尚未就绪，本单元首次执行 `base.yml` 和 `gitlab.yml` 时均传入 `-e repo_client_enabled=false`，暂用引导源，单元 E 收口时迁移 GitLab CE RPM。
2. 按[GitLab CE 组件与内存配置](services.md#gitlab-ce-组件与内存配置)部署锁定版本的 GitLab CE（关闭内置 Prometheus/Alertmanager/Registry，`puma['worker_processes'] = 2`），签发内部 TLS 证书（`gitlab.svc.internal.egon.top`）并开放 `host_firewall` 所需端口。
3. 若启用公网入口 `gitlab.egon.top`，补齐阿里云 DNS 解析与 `pveprod/tls/gitlab/` 证书后，启用 `ProdPVE92` 上已预置的 `/etc/nginx/sites-available/gitlab-https`。
4. 验证 Web 登录（初始口令）、`git clone/push`、权限拒绝、内存基线与重启自恢复。

### 单元 D：`nexus`（DNF/RPM 与语言依赖仓库）
1. 克隆并启动 `nexus`（`914`，`4C / 8 GiB / 32 GiB`，`172.22.92.14`），直接以已验收的内网 DNS、NTP、CA 完成 `base`。首次引导执行 `base.yml --limit nexus -e repo_client_enabled=false`。
2. 部署 DNF/RPM 供应与 Nexus CE（Maven/npm/PyPI 等代理与 hosted 仓库），加载内部 TLS 证书并验证客户端安装/拉取与离线缓存范围。
3. 将 `repo_client` 纳入后续与已有主机的受控配置。

### 单元 E：`harbor`（OCI 镜像仓库）
1. 克隆并启动 `harbor`（`912`，`4C / 4 GiB / 32 GiB`，`172.22.92.12`），一步完成 `base` + 内网 DNS/NTP/CA/RPM 接入。
2. 部署锁定版本的 Harbor、内部 TLS、项目与最小权限发布/拉取身份，导入基础种子镜像，验证构建/拉取/推送与未授权拒绝。
3. 完成下面的制品源交接，再进入备份和 07 建机。

#### 制品源交接

在 `ProdPVE92` 的公网 Nginx 启用当前 [Harbor 虚拟主机](../host-network/nginx/harbor-https.conf)，使用 `nginx -t` 校验后 reload。公网入口应拒绝 `/v2/proxy-*/`，内网入口仍可访问代理缓存。随后在 `admin` 的 `pveprod/ansible` 执行：

```bash
ansible-playbook playbooks/artifact-upstreams.yml
ansible-playbook playbooks/artifact-clients.yml --limit foundation_hosts
ansible-playbook playbooks/verify-artifact-sources.yml --limit foundation_hosts
```

- Harbor 为 Docker Hub、Kubernetes Registry、Quay、GHCR、GCR、MCR、Public ECR 提供独立代理缓存。平台自举镜像及业务制品继续以显式 Harbor 地址发布。containerd 与 Podman/Skopeo 对登记的上游域名重写到 Harbor，其他来源需先登记代理或由 admin 校验后导入 Harbor。
- Nexus 代理 Rocky/EPEL、Docker CE、Kubernetes、Ceph、GitLab CE 以及 Maven Central、Gradle 插件、npm、PyPI、NuGet、Go、RubyGems、Ansible Galaxy 和 Node.js/Gradle 分发。正常 VM 的启用 DNF 源全部由 Nexus 提供，旧 RPM 源归档到 `/etc/yum.repos.d/cnpl-disabled`。构建端使用 [依赖与镜像入口](../../ci/README.md)。
- 保留 DNS 和 Nexus VM 的独立 Rocky RPM 源，以及 Harbor 服务自身的 Docker 自举、管理端物料导入和私服故障恢复路径。PVE 宿主机的 Debian/Proxmox APT 沿用宿主机源。恢复时从控制台确认故障后按需启用对应归档源，完成后重跑客户端配置并复验。
- 客户端接入后，在 PVE 运行 [apply-artifact-egress.sh](../host-network/egress/apply-artifact-egress.sh)，与同目录 renderer、overlay 一起部署。该入口测试候选配置并保留前一版供回退。以普通节点实际访问公网来源被拒、Harbor/Nexus 内网拉取成功为验收条件。

以上是 07-01 的准入条件。后续每批 VM 由 `base.yml` 下发配置，`verify-07-01.yml` 逐机复用制品源验收。在已运行的全量环境补齐时，将上述两个客户端命令的范围扩大到全部受管 VM。

[ProdPVE92 全量验收记录](../../records/05-vm-provisioning/2026-11-25-artifact-sources.md)

### 单元 F：基础服务备份与隔离恢复演练
1. 为 DNS 配置/区域、内部 CA、Nexus、Harbor 与 GitLab（含仓库、数据库及 `gitlab-secrets.json` / `gitlab.rb`）建立备份策略。
2. 将加密备份复制到当前 PVE 主机故障域之外的独立目标，完成至少一次隔离恢复校验并留档。

### 单元 G：十台 Kubernetes 节点（已移至 07-01）

十台节点的分批建机、OSD 空盘与 `base` 初始化改在[步骤 07-01](../kubernetes/README.md#07-01-十台节点建机与-base) 执行，仍使用下文第 3 节的单台标准步骤。

## 3. 单台 VM 建机与基础检查标准步骤

对每台新克隆的 VM，执行流程保持一致：

1. 使用 `clone_rocky` 从模板 `9000` 克隆并启动后，从 `ProdPVE92` 采集或经 `qm terminal VMID` 核对首次 ED25519 主机指纹，将其写入 `admin` 的 `/home/ops/.ssh/known_hosts`（始终保持 `StrictHostKeyChecking=yes`）。
2. 验证 `ops` 部署密钥 SSH 与 `sudo -n true`，核对 `cloud-init status --long`（`status: done`、`errors: []`）、主机名、IP/路由、根分区自动扩展与 Python 3.12。
3. 从 `admin` 运行 `ansible-playbook playbooks/base.yml --limit <host> -e @/home/ops/.cnpl-root-pw.json`（临时口令哈希文件用后即删），设置初始 `root` 口令并应用全部已启用客户端角色。
4. 负向验证 `ssh root@<ip>` 被拒绝，并在 `ProdPVE92` 经 `qm terminal VMID` 实测 `root` 控制台登录。
5. 执行 `base.yml --limit <host>` 幂等重跑（`changed=0`）、`qm agent VMID ping` 与 `qm reboot VMID` 重启；重启恢复后复验 `verify.yml --limit <host>`、再次重跑 `base.yml`，确认网络接口、DNS、时间同步、SELinux 与防火墙持久生效，再从 `/root/cnpl-pve9/remaining-vms.txt` 移出该行。

## 4. 按能力组合角色

role 表示职责，inventory 主机组表示承担职责的机器，playbook 表示执行顺序。一台机器可组合多个 role（例如 `dns` 同时属于 `dns_servers` 与 `ntp_servers`；`storage01/02/03` 同时属于 `k8s_nodes` 与 `ceph_hosts`）。各能力写入同一目标配置文件时只保留唯一所有者：

| 能力 | 提供端 role / 主机 | 消费端 role / 主机 | 验证后才能接入的内容 |
| --- | --- | --- | --- |
| DNS | `dns_server` / `dns` | `dns_client` / 需要内部解析的客体（含 `admin`） | 内部权威区域、外部转发（不指回自身）与 NetworkManager 持久化 |
| 时间 | `ntp_server` / `dns` | `ntp_client` / 其余客体（始终排除 `ntp_servers`） | 实际上游、允许来源与 `chronyc` 同步状态 |
| 信任 | `pki_service` / `admin` 离线根流程 | `trust_client` / 获准客户端 | 公开根证书与真实 TLS 校验；不分发根私钥 |
| 软件供应 | `rpm_server`、`nexus_server` / `nexus` | `repo_client` / 对应消费者 | 实际仓库端点、签名与锁定版本物料 |
| OCI 镜像 | `harbor_server` / `harbor` | `registry_client` / 运行时或构建工具 | CA、读取身份与镜像摘要；按运行时配置 |
| 源码与交付 | `gitlab_server` / `gitlab` | `git_client` / `admin` 等获准主机 | 受信任 Git 连接、仓库权限与内存裁剪 |
| 出网代理 / VPN | `egress_gateway` / `ProdPVE92`（Mihomo `172.22.92.1`） | `vmbr1` 全网段透明出网 + 宿主机显式 `127.0.0.1:7890` | 仅接管 `vmbr1` 外部 DNS/TCP，私网与 `egon.top` 直连；停止 `cnpl-pve-egress` 即退回 PVE NAT |
| Kubernetes | `k8s_node` / 十节点；`k8s_cluster` / `admin` | CNI、CSI 等集成 role 按 08 进入 | 07 的 OS/CRI 前置与 08 的控制面、网络分别验收 |
| Ceph | `ceph_host` / 三台 `storage`；`ceph_cluster` | `ceph_client`、`ceph_csi` / 各自获准对象 | 空盘清单、兼容运行时、集群健康及客户端读写 |

## 5. 能力发布、客户端切换与回退

每启用一项能力均按同一流程推进：

1. **提供端部署与独立验证**：不把尚未部署的能力写成前置；从 `admin` 或试点客户端验证真实数据路径（DNS 查询、TLS 握手、RPM 安装、镜像拉取、Git 读写），记录端点、版本、来源限制与证据。
2. **试点与扩批**：先在 `admin` 试接入并验证重启持久性与回退，再扩展到已建 VM；后续新建 VM 直接消费已验证配置，重跑 `base.yml` 不得将已接入的内网配置回退为引导默认值。
3. **失败回退**：保留变更前配置备份，仅恢复本轮修改；复验按 IP SSH 管理与当前可用服务，阻断依赖失败能力的后续部署，保留首错证据，不重新克隆已完成机器或全局清理。

### 管理 VPN 与出网能力分开

02 的 L2TP/IPsec 仅提供 Mac 到 PVE/`admin` 的管理通路；国际出网能力由步骤 02 第 4 节在 `ProdPVE92` 独立部署的 `mihomo.service` + `cnpl-pve-egress.service` 提供（见[02 国际出网代理](../host-network/README.md#4-部署-pve-国际出网代理clash--mihomo)），只作用于 `vmbr1` 外部流量与宿主机显式 `127.0.0.1:7890`，内网与国内资源保持直连；停用 `cnpl-pve-egress.service` 即可立即回退至纯 `vmbr0` NAT，不复用或改写管理 VPN。

## 验收与交接

本合并阶段完成五台基础服务 VM 后向[步骤 07](../kubernetes/README.md)交接；下表中涉及 15 台的检查在 07-01 十台节点建成后一并复核：

| 检查 | 完成标准 |
| --- | --- |
| 15 台 VM 与唯一身份 | 15 台 VM 与关机模板 `9000` 均已登记，vCPU/内存/系统盘与台账一致；hostname、IP、MAC/UUID、`/etc/machine-id` 与 ED25519 主机指纹逐台唯一核对。 |
| 管理路径与控制台 | Mac 经管理密钥登录 `admin`，`admin` 经部署密钥登录其余 14 台；各 VM 的 `root` 初始口令均通过 PVE 串口控制台实测登录。 |
| 客体基线与幂等 | 全部 15 台通过同一 `base.yml` 与 `verify.yml`；Cloud-Init 为 `done`，SELinux 为 `Enforcing`，`firewalld`、`chronyd`、`qemu-guest-agent` 活动；重跑无非预期变更且不覆盖已启用服务端口。 |
| 内网基础设施与服务 | 内网 DNS/NTP、内部 CA、Nexus/DNF 供应、Harbor 与 GitLab CE（关闭内置监控/Registry，Puma=2）均以匹配域名和受信任 TLS 通过读写与权限拒绝验收；干净客户端在断外网时可完成约定物料获取。 |
| 失败路径与恢复演练 | 至少验证一项客户端能力切换回退；基础服务备份在 PVE 主机故障域外可读取并完成隔离恢复演练；待接入的冗余 DNS/备份或出口能力显式登记。 |
| 重启与宿主余量 | 15 台齐开并完成分批重启复核；在 `ProdPVE92` 记录 `free -h`、`pvesm status` 与 `lvs` 实际余量。 |
