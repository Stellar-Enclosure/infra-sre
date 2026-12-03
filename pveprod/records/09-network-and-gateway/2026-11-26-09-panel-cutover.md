# 2026-11-26 第 09 步面板切换与旧入口收口

[阶段说明](../../modules/gateway/README.md) · [首批部署记录](2026-11-25-09-management-gateway.md)

| 日常入口 | 生效链路 | 来源 |
| --- | --- | --- |
| `https://dashboard.k8s.internal.egon.top/` | 内网 DNS `172.22.92.201` → Cilium Gateway → Console 代理 → Headlamp | 管理 VPN、admin |
| `https://hubble.k8s.internal.egon.top/` | 内网 DNS `172.22.92.201` → Cilium Gateway → Console 代理 → Hubble UI | 管理 VPN、admin |
| `https://rancher.egon.top/` | 公网 `125.94.244.47` 或内网 `172.22.92.1` → PVE Nginx → 校验证书的 `172.22.92.201:443` → Rancher ClusterIP | 公网和登记的内网回连来源，应用身份由 Rancher 校验 |

Headlamp 与 Hubble 保留独立 host、旧路径和双域名证书。根路径分别返回 308 到 `/dashboard/` 和 `/hubble/`。VPN 上的旧静态地址 `.104/.105:443` 由 PVE DNAT 到 `.201:443`，共用相同的 Gateway 和后端。公网解析无这两个管理域名的记录，PVE 公网监听拒绝两个管理域名及 Host/SNI 混用请求。

## 验收

- VPN 上用独立 Chrome 配置定向两个正式域名，复用已用内网 CA 验证的证书公钥。Headlamp 页面显示十个节点，并从浏览器读取到 Pod 日志。Hubble 页面、静态资源、control stream 和 service-map stream 正常。切换后用 VPN 和现有 Mac 静态映射复验，PVE DNAT 计数增长。
- 内网 DNS 的 UDP 和 TCP 查询均返回两个面板的 `.201` 和 Rancher 私网入口 `.1`。Cilium listener 和 HTTPRoute 均已编程，两个 Console 代理副本 Ready。管理网络以外的 worker01 和 GitLab VM 请求被拒绝。
- 用户从手机蜂窝网络访问 Rancher `/ping` 得到 `pong`。PVE 记录外部来源请求的 HTTP 200 和上游 `172.22.92.201:443` 的 HTTP 200。同一公网监听由 admin 实测安全登录和实际订阅，`/v1/subscribe` 与 `/k8s/clusters/local/v1/subscribe` 均返回 101 及 `resource.start`。手机验证前的 Mac 直连和三个独立探针遇到 TLS 握手连接重置，PVE 抓包确认接收到外部方向的 TCP RST。[独立探测](https://api.globalping.io/v1/measurements/20kwB09CsNpbR9mWJ00021ZZl)
- Rancher Pod 通过正常 DNS 和 strict CA 访问 `/ping`、`/cacerts` 和 `/v3/settings/cacerts`，均通过 TLS 校验并返回 200。PVE 日志确认三条请求均经 `.1` 转至 `.201:443`。Rancher local Ready、Connected，Fleet local Ready，fleet-agent 有一个可用副本。该环境当前只有本地集群。
- 撤下旧入口后再次验证两个面板的浏览器页面和 API、Rancher 两条监听的认证 WebSocket、Rancher Pod 回连。第 08 步的 Gateway 探针返回 200，VPN 直连 RGW 使用可信 TLS，匿名访问业务 Bucket 返回 403。

## 清理和回退

清理三个旧 NodePort Service、原 infra 直连面板 DaemonSet、相应策略、旧 PVE Console 虚拟主机和三组 NodePort upstream。两台 infra 撤回旧端口范围与 Pod 转发策略，保留 PVE 到 VIP TCP 443 的精确授权。PVE 撤回 VPN 到旧 infra 的直连放行，静态地址兼容规则转发至新 VIP。Rancher CNP 保留 Fleet 与聚合 API 所需的权限。

- admin 验收日志位于 `/home/ops/.local/share/cnpl/pveprod-09-cutover.I5CzOpyp/`。Kubernetes 旧入口快照位于 `/home/ops/.local/state/cnpl/pveprod-09/legacy-panels.json`，通过 `retire-legacy-panels restore` 恢复。
- PVE Nginx 的切换及清理备份位于 `/var/lib/cnpl-09-rancher-gateway/20261126T035507Z-c5932e38` 和 `/var/lib/cnpl-09-rancher-gateway/20261126T040126Z-66ed6785`。PVE nftables 备份也保存在该父目录，两台 infra 的旧防火墙状态位于 `/var/lib/cnpl-09-panel-firewall/`。
- 如需回到旧入口，先恢复旧集群资源和相应主机防火墙，随后回退 PVE Nginx、DNS 和 VPN 静态地址兼容规则，再复验浏览器和 Rancher 回连。网关和已停用的回退声明均按各自所有者维护。

尚未部署的应用发布、数据服务和可观测组件随对应阶段建设后接入。
