# 2026-11-25 第 09 步管理入口首批部署

[阶段说明](../../modules/gateway/README.md) · [管理入口声明](../../modules/gateway/panel-listeners.yaml) · [发布及复验脚本](../../modules/gateway/stage-panels)

ProdPVE92 的 Cilium Gateway `cnpl-0801/internal` 在 MetalLB VIP `172.22.92.201` 上新增 Console 和 Rancher 两个 HTTPS listener。两条路由与第 08 步探针共用 VIP。Console 路由经两台 infra 上的两副本代理接入 Headlamp 和 Hubble。Rancher 的根路径路由接入现有 Helm Service，并使用 PVE 入口同一张 DigiCert 证书。

| 检查 | 实测 |
| --- | --- |
| Gateway 和状态 | 四个 listener 均为 `Accepted=True`、`ResolvedRefs=True`、`Programmed=True`。两条新增 HTTPRoute 均被接受，后端引用解析成功。 |
| Headlamp | `/dashboard` 返回 308，旧登录路径返回 302，节点页面返回 200。读取 NodeList 得到登记的十个节点。 |
| Hubble | 匿名页面和数据接口均返回 401。使用既有身份通过认证后，验证 HTML base 为 `/hubble/`、JavaScript 返回 200，且 `control-stream` 和 `service-map-stream` 均返回 protobuf 数据。 |
| Rancher | `/ping` 返回 `pong`，两个 CA 端点返回 200，匿名 `/v3/clusters` 和 `/v3/connect` 返回 401。定向访问的叶证书指纹与 PVE 入口一致。本地账号登录后读取 `local` 集群成功，临时测试会话已撤销。 |
| 来源与分流 | `worker01` 定向请求两个 hostname 均返回 403，GitLab VM 连接超时。Console 后端日志使用 Envoy 观察到的 admin 地址，客户端传入的另一条 XFF 地址没有成为转发地址。Envoy 的 Console upstream 采用默认 `ROUND_ROBIN`，20 次独立 HTTPS 请求平均落到两台代理。 |
| 兼容与回退 | 第 08 步 HTTPS 探针继续返回 200，RGW 的匿名 Bucket 访问返回 403。Gateway 服务端回退预演移除本批两个 listener，保留第 08 步两个探针 listener。Console 区域文件通过 `named-checkzone`，Ansible playbook 通过语法检查及现场 `--check`。 |

实际 DNS 查询确认 Console 和 Rancher 均使用 PVE 内部地址 `172.22.92.1`。本轮从 admin 做定向验证，Console 正式切换等待 VPN 浏览器验证。Rancher Pod 使用旧解析能够通过 strict CA 访问 `/ping`。其到管理 VIP 的探针超时，Rancher DNS、回连和旧入口收口在单独验收后推进。

RabbitMQ、Argo CD、可观测组件及 Java/SPA 路径随后端部署接入。NFS、SMB 和外部原生 CephFS 随对应服务启用。admin 部署日志保存在 `/home/ops/.local/share/cnpl/pveprod-09-stage.gTLDdqWC/`。
