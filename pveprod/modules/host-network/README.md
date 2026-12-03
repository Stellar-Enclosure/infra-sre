# 02 VM 私网、L2TP/IPsec、域名与 TLS

[宿主机契约](host.md) · [冷启动顺序](../../bootstrap/README.md)

[部署总览](../../README.md) · [PVE 宿主机](host.md) · [Rocky 模板](../vm-foundation/rocky-template.md)

本步交付 PVE 的 SSH、Nginx HTTPS 面板，以及独立 VM 网桥、IPv4 出站 NAT、L2TP/IPsec 运维入口与 PVE 国际出网代理（Clash / Mihomo）。在完成网桥、L2TP/IPsec 与国际出网代理后，再部署 Nginx 并核对[域名清单](../../README.md#域名清单)，证书上线后通过 `https://pve.egon.top/` 登录。通过 L2TP/IPsec 和 admin 进入 VM 管理网。

## 1. 规划台账与地址

### 1.1 PVE 宿主机公网

| 项目 | 配置 |
| --- | --- |
| 宿主机 hostname | `ProdPVE92` |
| 物理网口 | `nic0` |
| 公网桥 | `vmbr0` |
| 公网 IPv4 | `125.94.244.47/24` |
| 默认网关 | `125.94.244.1` |
| 宿主机 DNS | `114.114.114.114` |

更多主机参数见[宿主机台账](../../inventory/host.yaml)。

### 1.2 VM 私网通用配置

| 项目 | 配置 |
| --- | --- |
| 私网网段 | `172.22.92.0/24` |
| VM 网桥 | `vmbr1` |
| VM 默认网关 | `172.22.92.1`，由 PVE 的 `vmbr1` 提供 |
| 地址分配 | 静态 IPv4，按下列 VM 台账逐台配置 |
| 引导 DNS | `114.114.114.114` |
| 内网 DNS | `172.22.92.11`，第 06 步完成验收后启用 |
| 出网方式 | 由 PVE 经公网桥 `vmbr0` 做出站 NAT；启用出网代理后，经 `vmbr1` 透明分流国际资源走 Mihomo |

以下 15 台 VM 均为规划，合计 54 vCPU、92 GiB 内存、488 GiB 系统盘。对应的结构化数据见 [VM 规划台账](../../inventory/vms.yaml)。第 03 步的 Rocky 模板为 VMID `9000`、名称 `rocky10-cloud-template`，克隆时再为每台 VM 分配固定地址。

### 1.3 集群外基础服务 VM

| VMID | hostname | 内网 IPv4 | 服务器功能 | vCPU | 内存（GiB） | 系统盘（GiB） |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 911 | `dns` | `172.22.92.11` | 内网 DNS 与 NTP | 2 | 2 | 24 |
| 912 | `harbor` | `172.22.92.12` | Harbor OCI 镜像仓库 | 4 | 4 | 32 |
| 913 | `gitlab` | `172.22.92.13` | GitLab CE 与 CI 编排 | 8 | 16 | 48 |
| 914 | `nexus` | `172.22.92.14` | Nexus RPM 与依赖制品仓库 | 4 | 8 | 32 |
| 915 | `admin` | `172.22.92.15` | SSH 跳板及 Ansible、Helm、kubectl 管理端 | 2 | 4 | 32 |

### 1.4 Kubernetes 节点 VM

| VMID | hostname | 内网 IPv4 | 服务器功能 | vCPU | 内存（GiB） | 系统盘（GiB） |
| --- | --- | --- | --- | ---: | ---: | ---: |
| 1001 | `cp01` | `172.22.92.101` | Kubernetes 控制平面与 etcd | 2 | 4 | 32 |
| 1002 | `cp02` | `172.22.92.102` | Kubernetes 控制平面与 etcd | 2 | 4 | 32 |
| 1003 | `cp03` | `172.22.92.103` | Kubernetes 控制平面与 etcd | 2 | 4 | 32 |
| 1004 | `infra01` | `172.22.92.104` | 网关与集群基础服务 | 4 | 6 | 32 |
| 1005 | `infra02` | `172.22.92.105` | 网关与集群基础服务 | 4 | 6 | 32 |
| 1006 | `storage01` | `172.22.92.106` | Ceph 存储与 NFS-Ganesha | 4 | 6 | 32 |
| 1007 | `storage02` | `172.22.92.107` | Ceph 存储与 RGW 对象服务 | 4 | 6 | 32 |
| 1008 | `storage03` | `172.22.92.108` | Ceph 存储与 Samba | 4 | 6 | 32 |
| 1009 | `worker01` | `172.22.92.109` | Kubernetes 业务工作节点 | 4 | 8 | 32 |
| 1010 | `worker02` | `172.22.92.110` | Kubernetes 业务工作节点 | 4 | 8 | 32 |

### 1.5 Kubernetes VIP 与集群网段

| 项目 | 地址 | 用途 |
| --- | --- | --- |
| Kubernetes API VIP | `172.22.92.100` | 由 kube-vip 提供控制平面统一入口 |
| MetalLB 地址池 | `172.22.92.201` 至 `172.22.92.210` | 供 LoadBalancer Service 分配 VIP |
| Pod 网段 | `10.244.0.0/16` | Pod IP 分配 |
| Service 网段 | `192.168.20.0/24` | ClusterIP 分配 |

### 1.6 L2TP/IPsec 地址

| 项目 | 地址 |
| --- | --- |
| VPN 公网服务端点 | `125.94.244.47` |
| PPP 服务端地址 | `10.77.21.1` |
| Mac 等客户端地址池 | `10.77.21.2` 至 `10.77.21.20` |
| VM 私网分流路由 | `172.22.92.0/24` |

### 1.7 公网域名

| 域名 | A 记录 | 用途 |
| --- | --- | --- |
| `egon.top` | `125.94.244.47` | PVE SSH，TCP 22。根域 HTTPS，TCP 443 |
| `pve.egon.top` | `125.94.244.47` | PVE 管理面板 HTTPS，TCP 443 |

其他域名在对应服务启用时登记。参见[域名清单](../../README.md#域名清单)。

### 1.8 国际出网网关（Clash / Mihomo）

| 项目 | 配置 |
| --- | --- |
| 运行位置 | `ProdPVE92` 宿主机（`mihomo.service` + `cnpl-pve-egress.service`） |
| 显式混合代理（HTTP + SOCKS5） | `127.0.0.1:7890`（宿主机本机按需使用）、`172.22.92.1:7890`（`vmbr1` 可用） |
| `vmbr1` 透明 TCP 重定向端口 | `:7892`（仅接管 `iifname "vmbr1"` 非私网目标 TCP，配合 `sniffer` 嗅探域名） |
| `vmbr1` DNS 防污染解析端口 | `:1053`（`enhanced-mode: redir-host`，接管 `iifname "vmbr1"` 外部 `53` 端口查询） |
| 控制器端口 | `127.0.0.1:9090`（仅本机回环监听，不向公网或 `vmbr1` 暴露） |
| 公网与 VPN 隔离 | `vmbr0` 与 `ppp*` 禁止访问 `7890`、`7892`、`1053`、`9090`；宿主机 APT 继续直连中科大镜像 |

## 2. VM 网桥、IPv4 转发和 NAT

宿主机配置使用仓库中的 [vmbr1](network/vmbr1)、[nftables 规则](network/pve-private.nft)和[独立 systemd 服务](network/cnpl-pve-network.service)。部署位置依次为 `/etc/network/interfaces.d/vmbr1`、`/etc/nftables.d/pve-private.nft`、`/etc/systemd/system/cnpl-pve-network.service`。通过 `/etc/sysctl.d/90-cnpl-pve-forward.conf` 持久配置 `net.ipv4.ip_forward = 1`。

实机启用前先执行 `nft -c -f /etc/nftables.d/pve-private.nft`。只对新桥执行 `ifup vmbr1`，启用规则服务并检查默认路由仍走 `vmbr0`。NAT 只作用于从 `172.22.92.0/24` 经 `vmbr0` 发出的连接。临时私网接口已实测网关、DNS、出网 HTTPS 和 masquerade 计数。

回退桥和 VPN 时，先停止 VPN，再停止 `cnpl-pve-network.service`，对 `vmbr1` 执行 `ifdown`。在确认桥上没有 VM 和其他使用者后撤掉本次配置，按变更前值恢复 IPv4 转发。

## 3. macOS L2TP/IPsec

- PVE 端由 Libreswan 和 xl2tpd 提供 L2TP/IPsec。UDP 500 和 4500 用于 IKE 与 NAT-T，UDP 1701 只接受已由 IPsec 处理的流量。VPN 服务依赖私网规则服务。
- 使用 [IKE 连接](l2tp/ipsec.conf)、[L2TP 配置](l2tp/xl2tpd.conf)与 [PPP 参数](l2tp/ppp-options)。服务端使用专用 VPN 用户 `mario-pve`、MS-CHAPv2 与独立的 IPsec 共享密钥。管理 Mac 的凭据文件为 `pveprod/.env.vpn`，权限 `0600`，由 Git 忽略。
- Mac 的 VPN 类型为 **L2TP over IPSec**，服务名为 **ProdPVE92 L2TP**，服务器地址 `125.94.244.47`，账户名 `mario-pve`。用户认证填 `VPN_PASSWORD`，机器认证的共享密钥填 `VPN_PSK`。保持分流模式，系统默认上网路径继续由本地网络提供。[Apple 的 Mac VPN 设置说明](https://support.apple.com/guide/mac-help/set-up-a-vpn-connection-on-mac-mchlp2963/mac)
- VPN 可访问 PVE 对端 `10.77.21.1` 的 SSH 和 8006，允许私网 ICMP 与 admin `172.22.92.15:22`。其余 VM 通过 admin 管理。Mac 连接后将 `172.22.92.0/24` 路由到该 PPP 接口。其他 VPN 配置走各自的路由。

```bash
scutil --nc start 'ProdPVE92 L2TP'
scutil --nc status 'ProdPVE92 L2TP'
route -n get 172.22.92.1
ping -c 2 172.22.92.1
nc -vz 10.77.21.1 8006
```

## 4. 部署 PVE 国际出网代理（Clash / Mihomo）

在部署 Nginx 前完成出网代理，使 `ProdPVE92` 本机（显式代理 `127.0.0.1:7890`）与 `vmbr1` 内全部 VM（透明分流）均可直接加速访问 GitHub、Rocky 官方源、Kubernetes/OCI 仓库与 PyPI，无需替换国内镜像站；同时保留 PVE 宿主机 `vmbr0` 默认路由与 Debian APT 中科大镜像直连，避免无 IPMI 主机因接管全局路由而失联。

- **配置与秘密隔离**：管理 Mac 上将订阅链接写入 `pveprod/.env.egress`（`CLASH_SUB_URL=...`，权限 `0600`，由 Git 忽略），运行 [fetch-clash-config.sh](egress/fetch-clash-config.sh) 下载为 `pveprod/modules/host-network/egress/clash.local.yaml`（同样由 Git 忽略）。仓库仅保存结构模板 [mihomo-overlay.yaml](egress/mihomo-overlay.yaml) 与合并脚本 [render-mihomo-config.py](egress/render-mihomo-config.py)。
- **透明分流与无感回退**：使用 [pve-egress.nft](egress/pve-egress.nft) 建立独立表 `table ip cnpl_pve_egress`（不修改 `pve-private.nft`）。`vmbr1` 的私网/集群网段（`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16` 等）、宿主机公网 IP `125.94.244.47` 与非 DNS UDP 流量直接旁路；其余外部 DNS（`53`）与 TCP 分别重定向至 `:1053`（`redir-host`）与 `:7892`（`redir-port` + `sniffer`），在原有自带分流规则顶部强制前置私网与 `egon.top` `DIRECT` 规则。[cnpl-pve-egress.service](egress/cnpl-pve-egress.service) 通过 `BindsTo=mihomo.service` 绑定，任一服务停止即自动销毁 `cnpl_pve_egress` 表，VM 立即回退至 `vmbr0` NAT。

1. **在管理 Mac 准备离线物料并上传到 `ProdPVE92`**（避免在 PVE 侧先遇 GitHub 访问鸡生蛋问题）：在 Mac 拉取当前 Clash 订阅、下载匹配 `x86-64-v3` 的 `mihomo-linux-amd64-v3` 二进制（含 SHA-256 校验）与 `GeoLite2-ASN.mmdb`，连同 `egress/` 文件一并传入 PVE。

```bash
(
  set -euo pipefail
  cd pveprod/modules/host-network/egress
  ./fetch-clash-config.sh
  # 从管理 Mac 下载最新稳定版 mihomo-linux-amd64-v3-*.gz（校验 SHA-256 并解压为 dist/mihomo-linux-amd64-v3）
  # 与 GeoLite2-ASN.mmdb 到 ./dist/ 后上传
  ssh ProdPVE92 'mkdir -p /root/cnpl-pve9/egress && chmod 700 /root/cnpl-pve9/egress'
  scp -p dist/mihomo-linux-amd64-v3 dist/GeoLite2-ASN.mmdb clash.local.yaml \
      mihomo-overlay.yaml render-mihomo-config.py apply-artifact-egress.sh \
      pve-egress.nft mihomo.service cnpl-pve-egress.service \
      ProdPVE92:/root/cnpl-pve9/egress/
)
```

2. **在 `ProdPVE92` 安装 Mihomo、生成配置并先验证本机显式代理**：

```bash
(
  set -euo pipefail
  apt-get update && apt-get install -y python3-yaml
  id mihomo >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin mihomo
  install -d -o mihomo -g mihomo -m 0750 /etc/mihomo
  install -m 0755 /root/cnpl-pve9/egress/mihomo-linux-amd64-v3 /usr/local/bin/mihomo
  install -o mihomo -g mihomo -m 0644 /root/cnpl-pve9/egress/GeoLite2-ASN.mmdb /etc/mihomo/ASN.mmdb
  install -m 0600 /root/cnpl-pve9/egress/clash.local.yaml /etc/mihomo/upstream.yaml

  python3 /root/cnpl-pve9/egress/render-mihomo-config.py \
    --upstream /etc/mihomo/upstream.yaml \
    --overlay /root/cnpl-pve9/egress/mihomo-overlay.yaml \
    --output /etc/mihomo/config.yaml
  chown mihomo:mihomo /etc/mihomo/upstream.yaml /etc/mihomo/config.yaml

  install -m 0644 /root/cnpl-pve9/egress/mihomo.service /etc/systemd/system/mihomo.service
  systemctl daemon-reload
  systemctl enable --now mihomo.service

  curl -fsSI -x http://127.0.0.1:7890 https://github.com | head -n 5
  curl -fsSI -x http://127.0.0.1:7890 https://download.rockylinux.org | head -n 5
)
```

3. **启用 `vmbr1` 透明引流规则并验收隔离与回退**：

```bash
(
  set -euo pipefail
  install -m 0644 /root/cnpl-pve9/egress/pve-egress.nft /etc/nftables.d/pve-egress.nft
  install -m 0644 /root/cnpl-pve9/egress/cnpl-pve-egress.service /etc/systemd/system/cnpl-pve-egress.service
  nft -c -f /etc/nftables.d/pve-egress.nft
  systemctl daemon-reload
  systemctl enable --now cnpl-pve-egress.service
  nft list table ip cnpl_pve_egress
)
```

- **验收清单**：
  - PVE 宿主机 `ip -4 route show default` 仍指向 `125.94.244.1 dev vmbr0`；APT 继续直连中科大源，按需使用 `http_proxy=http://127.0.0.1:7890 https_proxy=http://127.0.0.1:7890` 加速海外下载。
  - 从管理 Mac 或外网探测 `125.94.244.47` 的 `7890`、`7892`、`1053`、`9090` 均不可连接（被 `cnpl_pve_egress` `input` 链丢弃）。
  - 执行 `systemctl stop cnpl-pve-egress` 后确认 `nft list table ip cnpl_pve_egress` 不存在，再 `systemctl start cnpl-pve-egress` 恢复。
  - 后续订阅更新时，在 Mac 重跑 `./fetch-clash-config.sh` 并在 PVE 更新受控的 `/etc/mihomo/upstream.yaml`。05–06 [制品源交接](../vm-foundation/provisioning.md#制品源交接)前使用本节渲染命令，交接后运行 `bash /root/cnpl-pve9/egress/apply-artifact-egress.sh`。该脚本保留已启用的私服出网规则，验证候选配置并重载服务。

## 5. 部署 Nginx 与面板证书

`ProdPVE92` 已启用 Nginx 面板和根域站点。两张证书到期日均为 2027-02-21。

1. 在阿里云数字证书管理服务为 `pve.egon.top` 和 `egon.top` 分别申请证书，选择 DNS 验证，按控制台要求添加验证记录。个人测试证书有效期为 90 天。[阿里云免费证书说明](https://help.aliyun.com/zh/ssl-certificate/purchase-an-individual-test-certificate) · [申请与 DNS 验证](https://help.aliyun.com/zh/ssl-certificate/application-for-individual-test-certificate)
2. 下载 **Nginx** 格式。面板材料放在 `pveprod/tls/pve/`，根域材料放在 `pveprod/tls/egontop/`。服务端分别使用 `/etc/nginx/tls/pve.egon.top/` 和 `/etc/nginx/tls/egon.top/`，文件名为 `fullchain.pem` 和 `privkey.pem`。证书链按叶证书、中间 CA 的顺序排列，私钥权限为 `0600`。`pveprod/tls/` 由 Git 忽略。
3. 面板使用 [panel-https.conf](nginx/panel-https.conf)，部署到 `/etc/nginx/sites-available/pve-panel-https`，由 `sites-enabled/pve-panel` 引用。Nginx 公网终止 TLS，并用 PVE 集群 CA 核验本机 8006 HTTPS 后端。代理支持 PVE 节点 Shell 和控制台 WebSocket。根域使用 [egon-https.conf](nginx/egon-https.conf)，部署到 `/etc/nginx/sites-available/egon-https`，由 `sites-enabled/egon-https` 引用。两站 HTTP 返回 308，根域 HTTPS 返回 204。[Nginx WebSocket 文档](https://nginx.org/en/docs/http/websocket.html)

首次部署与换证都先核验证书名称、有效期、完整链与密钥匹配，再检查配置并 reload。以下以面板为例，根域使用对应的名称和目录。

```bash
(
  set -euo pipefail
  cd /etc/nginx/tls/pve.egon.top
  cert=fullchain.pem
  key=privkey.pem
  openssl x509 -in "$cert" -noout -subject -issuer -dates
  openssl verify -purpose sslserver -verify_hostname pve.egon.top -untrusted "$cert" "$cert"
  cert_pub=$(openssl x509 -in "$cert" -pubkey -noout)
  key_pub=$(openssl pkey -in "$key" -passin pass: -pubout)
  test "$cert_pub" = "$key_pub"
  nginx -t
  systemctl reload nginx
)
```

## 6. 验证域名、证书与收口

从管理 Mac 验证公网入口。先通过[域名清单](../../README.md#域名清单)确认权威 DNS 返回正确 IPv4，再用已有的已知主机指纹确认根域 SSH。

```bash
dig +short A egon.top
dig +short A pve.egon.top
ssh -o BatchMode=yes egon.top hostname -s
curl --fail --silent --show-error --output /dev/null https://pve.egon.top/
curl -I http://pve.egon.top/
curl -I https://egon.top/
```

用浏览器打开 `https://pve.egon.top/`，检查证书信任、`root@pam` 登录和节点 Shell。换证后复核浏览器信任和新的证书到期日。

完成面板和独立恢复路径验收后，再收口公网直接访问 8006 的引导入口。根域 SSH 继续使用 TCP 22，按已确认的管理来源配置 ACL。单独验证 L2TP/IPsec 隧道入口和 VM 管理链路。

## 7. 文件服务接入（在第 08 步启用）

第 08 步交付后，按实际客户端授权在 [私网规则](network/pve-private.nft) 中扩展 `ppp*` 到 `vmbr1` 的目标地址和端口。各端点使用内网解析。

| 目的地址 | 协议 | 用途 |
| --- | --- | --- |
| DNS `172.22.92.11` | UDP/TCP 53 | 按已登记区域分流解析 |
| NFS `172.22.92.106` | TCP 2049 | NFSv4 文件共享 |
| SMB `172.22.92.108` | TCP 445 | SMB3 文件共享 |
| S3 `172.22.92.107` | TCP 443 | RGW HTTPS 对象接口 |

使用 `nft -c -f /etc/nftables.d/pve-private.nft` 检查变更，然后 reload `cnpl-pve-network.service`。同步 VM 防火墙和服务级来源限制，保留 PPP 源地址。验证 DNS、挂载或对象读写、越权拒绝及断线重连。后续公开 S3 时，在步骤 09 确认入口归属与证书。

## 8. 验收与交接

2026-11-24 复核结果

| 项目 | 验收结果 |
| --- | --- |
| VM 私网 | `vmbr1` 与 IPv4 转发已启用。临时私网接口已通过网关、引导 DNS 和 NAT 出网测试。 |
| L2TP/IPsec | Mac 已拨入，PVE 可见 ESP 会话，Mac 分配到 `10.77.21.2`。Mac 实测私网网关以及经 VPN 访问 PVE SSH 和 8006。 |
| PVE 国际出网代理 | 2026-11-25 实测通过：`mihomo v1.19.34` 与 `cnpl-pve-egress.service` 已启用并设置开机自启；`admin`（`172.22.92.15`）无代理环境变量实测内网 DNS、国内站点（`mirrors.ustc.edu.cn` `DIRECT`）及海外站点（`github.com`、`download.rockylinux.org`、`registry.k8s.io`）均通过；`vmbr0` 对 `7890/7892/1053/9090` 端口隔离（含停用 `cnpl-pve-egress` 回退期间）及 `stop` 回退 PVE NAT 验收通过。注：当前订阅为直连海外 VLESS+Reality 节点，受机房国际上行突发限速影响，大文件直传速率取决于所选线路质量。 |
| DNS 和公网入口 | 两条权威 A 记录均指向 `125.94.244.47`。面板 `pve.egon.top` HTTPS 按用户的 Chrome 验收记为通过。根域 `egon.top` 用于 SSH，根域 HTTPS 返回 204。 |
| 管理入口收尾 | 保留公网 8006 作为恢复入口。无 IPMI，待确认供应商的独立恢复方式和日常管理来源后，再执行 8006 收口和 SSH 来源 ACL。 |
| 重启复验 | 私网规则、VPN 和 Nginx 已设置开机启动。重启后的恢复检查留到维护窗口。 |

- 向[步骤 03](../vm-foundation/rocky-template.md)交接 `vmbr1`、`172.22.92.1/24`、引导 DNS `114.114.114.114` 和已验证的 VPN 管理入口。[步骤 04](../vm-foundation/admin-bootstrap.md) 实测 VPN → admin、来宾 DNS 和 Rocky 软件源访问。
- [步骤 07](../kubernetes/README.md#07-04-kubernetes-与-cilium) 复核 Pod/Service CIDR、kube-vip 地址和 API 证书 SAN。[步骤 09](../gateway/README.md) 按获准业务域名配置 Cilium Gateway API 的 HTTPS 和独立证书，并核对公网入站、私网回程与 TLS 的完整链路。
- 第 08 步完成后补验 VPN → 内部 DNS → NFS/SMB/S3 的实际客户端链路，交接每个 VPN 客户端的目标路由、ACL、域名和协议权限。
