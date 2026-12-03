# 07-04 Kubernetes、Cilium 和管理面板

[回到第 07 步](../README.md#07-04-kubernetes-与-cilium) · [交付检查记录](../../../records/07-node-baseline/2026-11-25-07-04-delivery.md) · [ProdPVE92 部署记录](../../../records/07-node-baseline/2026-11-25-07-04-kubernetes.md)

## 执行前

- 本批目标为 `ProdPVE92` 上现有的 `cp01–03`、`infra01–02`、`storage01–03`、`worker01–02`。在 admin（`172.22.92.15`）以 `ops` 执行，使用已完成 04 的 Ansible 环境、内网 DNS/NTP/CA、已验收的 Ceph 和 Harbor。
- 保持 PVE 控制台或第二条独立管理连接。提前安排 API 短暂切换窗口。HA 脚本在移出静态 Pod 声明前启动四分钟主机本地恢复定时器，演练后立即恢复声明。
- 按[初始管理员口令约定](../../../README.md#初始管理员口令)将 Rancher bootstrap 口令原值经受控渠道交给 admin 的 `/home/ops/.cnpl-secrets/rancher-bootstrap.password`，由 `ops` 独占，权限 `0600`。Harbor 使用已有管理凭据与 robot 清单。保管 Helm release Secret 和备份，浏览器完成首次改密后移除一次性口令文件。
- Headlamp 和 Hubble 使用内网域名 `console.k8s.internal.egon.top`，解析到 PVE `172.22.92.1`。在 admin 用 `manage-pki.sh issue console.k8s.internal.egon.top 172.22.92.1` 签发内网证书。Rancher 公网域名指向 PVE `125.94.244.47`，继续使用 `pveprod/tls/rancher/` 下的公网证书。向 `stage` 提供权限为 `0700` 的 TLS 目录，包含两个域名各自的 `.crt` 和 `.key`，私钥权限为 `0600`。`ca.crt` 和 `rancher-public-ca.crt` 继续分别存放公开信任根和 Rancher 完整信任链。Headlamp 和 Hubble 使用已登记的实验室 CA。
- Hubble 的 Nginx 认证使用同一目录的 `console.htpasswd`。通过 stdin 将项目 `.env` 的 `PASSWORD` 传给 `htpasswd -niBC 12 root`，保存单行 bcrypt 哈希，权限为 `0600`。
- 版本及摘要见 [release-set.json](helm/release-set.json)。Kubernetes 沿用已部署的 v1.35.10。Rancher 2.15.3 的厂商矩阵覆盖 v1.35 Generic 下游集群，Rancher Server 认证宿主发行版另列。因此此处在 kubeadm 的 `local` 集群内运行的 Rancher 单副本仅用于学习。[SUSE Rancher 2.15.3 支持矩阵](https://www.suse.com/suse-rancher/support-matrix/all-supported-versions/rancher-v2-15-3/)

## 首次交付

将本次工作树的 `pveprod/ansible/`、`pveprod/inventory/` 和 `pveprod/modules/kubernetes/control-plane/` 保持相对路径同步到 admin 工作副本，保留 admin 已安装的 Ansible collections。以下从完整仓库布局的根目录执行。按阶段保留 stdout/stderr，失败后先核对运行记录和现场状态。kubeadm 初始化及加入的私有日志在相关目标的 `/root/cnpl-pveprod-07-04/` 下。使用同一份已校验物料重跑，检测到中断标记、节点注册与主机状态不一致时，自举入口停止以保留现场。自举、面板与升级命令共用 admin 侧操作锁。

```bash
stage="$PWD/pveprod/modules/kubernetes/control-plane"
"$stage/run-07-04" prepare
"$stage/run-07-04" preflight
"$stage/run-07-04" bootstrap
"$stage/run-07-04" ha
"$stage/run-07-04" stage /home/ops/.local/state/cnpl/pveprod-07-04/pve-stage /path/to/private-panel-tls
```

`prepare` 建立独立的 Chart OCI 项目、发布者及只读 robot，并把上游 Chart 与镜像同步到 Harbor。初次同步时间取决于上游与出网。镜像锁定实际节点所需的 Linux/amd64 manifest，现有 07-02 Pause 镜像沿用已验收的摘要。出网较慢时可通过 [分批物料发布](helm/README.md)先准备 Kubernetes 和 Cilium。 `bootstrap` 创建 stacked etcd 控制平面、安装 Cilium/Hubble，先应用 Hubble Relay 到节点 4244 的主机防火墙规则，再验证十节点、CoreDNS、远端 Pod 和主机至 ClusterIP，并清理本轮临时探测 namespace。 `ha` 动态选取 API VIP 当前主控，以两台存活的 etcd 节点完成 API 写入和读回，恢复后复验三成员。日志保存在 admin 的 `~/.local/state/cnpl/pveprod-07-04/`。

`stage` 部署 Headlamp 和 Rancher，并使用准备好的两个域名证书。PVE 私网 HTTPS 入口提供 Headlamp `/dashboard/` 和 Hubble `/hubble/`，Rancher 同时提供公网入口。Headlamp 从管理网免登录打开，并使用只读 Kubernetes 身份。Hubble 经 PVE Nginx 验证 `root` 口令，Rancher 使用自己的 `root` 账号。三个上游 Helm release 保有各自的 ClusterIP Service。07-04 独立管理三个 HTTP NodePort、访问策略和 PVE 入口，便于 08–09 迁移后清理。NodePort 以本节点 Ready 后端为准，Cilium 仅在 infra 节点注册 NodePort 地址。主机防火墙撤回 07-02 的网段级放行。两个 infra 节点的 firewalld 转发策略仅放行 PVE 到 Pod CIDR 的 TCP 80、4466、8081，以匹配 Cilium 改写后的目标端口。入口在创建 Service 前等待相应 Cilium ingress 策略生效。Rancher 的 Fleet 控制器使用内部端口 444，聚合 API 使用端口 6666。

通过受控 SSH 将导出目录传给 PVE root，目录权限保持 `0700`。以下是在已配置 `ProdPVE92` 别名的 Mac 上流式传输的示例。归档从 admin 到 PVE，Mac 没有私钥中间文件。

```bash
set -o pipefail
ssh -J ProdPVE92 -i ~/.ssh/id_ed25519_prodpve92 -o IdentitiesOnly=yes ops@172.22.92.15 \
  'tar -C /home/ops/.local/state/cnpl/pveprod-07-04/pve-stage -cf - .' |
  ssh ProdPVE92 'umask 077 && mkdir -m 0700 /root/cnpl-pve9/07-04-stage && tar --no-same-owner --no-same-permissions -xf - -C /root/cnpl-pve9/07-04-stage'
```

在 PVE root 应用并检查。安装器用独立站点文件、证书目录和带标记的两条 VPN 防火墙规则。保留安装器与部署 UID，导出私钥副本按 PKI 临时材料清理。

```bash
bundle=/root/cnpl-pve9/07-04-stage
"$bundle/pve-access.sh" apply "$bundle"
"$bundle/pve-access.sh" verify
```

回到 admin 启用两条精确内部 DNS 区域。 `finish` 先按实际 SNI 验证 PVE HTTPS，再发布 DNS，最后检查 Rancher 的 `local` 状态、派生组件与 Headlamp RBAC。Rancher 首次启动收敛较慢时保留输出，就绪后重跑。

```bash
"$stage/run-07-04" finish
"$stage/run-07-04" verify
```

将同一口令经受控 stdin 传给 admin 上的 `access/rancher-root.py`，创建并验证 Rancher 本地管理员 `root`。同样运行 `access/verify-console-root.py`，复验 Headlamp 内网免登录、Hubble 内网登录及两个面板的公网拒绝。两个脚本通过 `python3` 执行。

## 浏览器和来源验收

管理 Mac 经 VPN 可直接访问 infra 上的两个独立 HTTPS 入口。将以下记录写入 Mac 的 `/etc/hosts`。

```text
172.22.92.104 dashboard.k8s.internal.egon.top
172.22.92.105 hubble.k8s.internal.egon.top
```

打开 [Headlamp](https://dashboard.k8s.internal.egon.top/) 或 [Hubble](https://hubble.k8s.internal.egon.top/) 即可进入面板。两个入口由 `access/infra-panels.yaml` 管理，使用 `access/infra-nginx.conf` 和实验室 CA 签发的双域名证书。访问不经过 PVE Nginx。PVE 转发仅放行管理 VPN 到 infra 两个地址的 TCP 443，Cilium 将其交给 infra 上的面板入口 Pod。原 `console.k8s.internal.egon.top` 可作为临时回退入口。

部署或更新此入口时，在 admin 使用 `manage-pki.sh issue dashboard.k8s.internal.egon.top 172.22.92.104 hubble.k8s.internal.egon.top` 签发证书。将证书和私钥通过 `kubectl create secret tls panel-tls` 装入 `cnpl-panel-ingress` namespace，将 `access/infra-nginx.conf` 装入同 namespace 的 `panel-nginx` ConfigMap，键为 `nginx.conf`。应用 `access/infra-panels.yaml`。配置或证书更新后滚动重启 `panel-ingress` DaemonSet，核对 VPN 到两个域名的 HTTPS、Headlamp 十节点及 Hubble 前端资源。

使用 PVE 临时回退入口时，可通过内部 DNS 或 `/etc/hosts` 将 `console.k8s.internal.egon.top` 解析到 `172.22.92.1`。下表覆盖该回退入口及 Rancher 的检查。

| 来源 | 验收 |
| --- | --- |
| admin | 核对 `run-07-04 verify` 和已安装 Helm release、镜像、节点资源占用。 |
| VPN 客户端 | 运行 `access/verify-access.sh vpn system <ports.json>` 验证内网 DNS、TLS、三个 HTTPS URL 以及 NodePort 直连拒绝。浏览器核对实际登录。 |
| PVE | `pve-access.sh verify` 检查实际规则和三个 TLS 路径，通过 `ports.json` 及 Ready Pod 位置验证 PVE 到实际 NodePort。 |
| 非管理 VM / 公网 | 在 worker01 或 worker02 运行 `access/verify-access.sh worker system <ports.json>`，验证私网入口和 NodePort 拒绝。从公网运行 `access/verify-access.sh public system 125.94.244.47`，验证 Headlamp、Hubble 面板和 API 在公网被拒绝，Rancher 公开登录页通过。 |
| Rancher 派生组件 | 检查 Rancher webhook、Fleet 和 agent Ready。核对本地 Fleet agent 经集群内部 API 连接及授权。用 Rancher Pod 验证 `rancher.egon.top` 的实测 DNS、CA、HTTPS 和 `/ping`，用浏览器验证登录及认证 WebSocket。Rancher 的 `server-url` 必须为 `https://rancher.egon.top`。 |

- **Headlamp** 入口为 `https://console.k8s.internal.egon.top/dashboard/`。从管理网打开即可进入只读面板。旧的 Token 链接会回到 `/dashboard/`。验证十节点、事件及日志。刷新深层路径，核对静态资源、Secret 和越权写入拒绝。
- **Hubble UI** 入口为 `https://console.k8s.internal.egon.top/hubble/`。经管理网络在浏览器认证提示输入 `root`，确认跳转及 UI/Relay 能显示探测流。
- **Rancher** 入口为 `https://rancher.egon.top/`。在常规用户名和密码表单使用本地管理员 `root` 登录，核对 `local` 集群，再执行[学习验收](../../../drills/rancher-fleet-learning/README.md)。

## 升级与退回

续期时从 PVE root 运行 `pve-access.sh rotate-tls <tls-dir> <cluster-uid>`，暂存目录包含 `ca.crt` 和两对证书、私钥。仅变更证书发行链时，同步更新 Rancher 的 `tls-ca` 并滚动重启 Rancher，验证该 Pod 以 strict CA 回连及 Fleet local 健康。修改 Nginx 时，用当前 `ports.json` 渲染配置并运行 `pve-access.sh update-nginx <stage-dir>`，脚本会验证两个网络入口并在失败时恢复旧配置。

Helm CLI 用 `run-07-04 upgrade-helm` 安装已登记版本。Chart 候选物料通过 `run-07-04 prepare --release-set <候选清单>` 发布，再用 `run-07-04 plan` 比较候选 values、镜像及准入结果，保存计划及当前 revision。按组件准备 CRD 迁移和集群外备份后，以同一候选物料、上一 revision 和已审阅计划运行 `run-07-04 upgrade`。参数见各入口的 `--help`。升级后使用 `verify`、实际应用操作和接入检查复验。Rancher 管理资源恢复依照[第 13 步](../../security-dr/README.md#helm-与管理组件的升级和恢复)。

入口回退先在 PVE root 执行 `pve-access.sh rollback <cluster-uid>`，UID 取自本轮 `ports.json`。再在 admin 运行 `run-07-04 withdraw`，撤回 07-04 的两条内部解析、两台 infra 的面板转发策略和三组 NodePort/Cilium 策略。保留收紧后的主机入口规则和集群本身。故障时使用 admin 受控 kubeconfig 由 API VIP 检查集群，管理面板、网络入口和 kubeadm 属于独立的变更范围。

控制平面定期核对 kubeadm 证书和每台节点的 `/etc/kubernetes/kube-vip.conf` 客户端证书。kube-vip 使用独立的一年期 Lease 身份，轮换时逐台核验本机 API、Lease 和 VIP。内置 kubeadm 证书按 kubeadm 的维护流程轮换。
