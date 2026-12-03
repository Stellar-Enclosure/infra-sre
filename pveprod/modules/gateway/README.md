# 09 业务入口、TLS 与访问策略

[初始 Gateway 与外部存储交付](bootstrap.md) · [冷启动顺序](../../bootstrap/README.md)

[部署总览](../../README.md) · [上一步](bootstrap.md) · [下一步](../storage-data/README.md) · [网络基线](../../SELECTIONS.md#网络组合)

本阶段使用第 07 步交付的 Service 数据面与 MetalLB VIP 宣告者、第 08 步交付的网关控制器，建立实际业务入口、证书、网络隔离与流量验收。网络按方案 B 使用 Cilium Gateway API 及其 Envoy，MetalLB L2 宣告业务池，kube-vip 负责 API VIP。每个 GatewayClass 和域名由已登记的控制者管理。

首批为 Headlamp、Hubble UI 和 Rancher 交付各自域名的 Gateway 路由。第 10 步已在同一 Gateway 为 RabbitMQ 测试、生产管理面及 RedisInsight 接入独立内网域名。Argo CD、可观测组件和 Java/SPA 随各阶段部署，具备 Ready EndpointSlice 后按服务登记和发布域名。[首批部署记录](../../records/09-network-and-gateway/2026-11-25-09-management-gateway.md) · [切换与收口记录](../../records/09-network-and-gateway/2026-11-26-09-panel-cutover.md)

## 前置条件

- Kubernetes、Cilium、Ceph、CSI、PVC 和 MetalLB 已完成第 07 步交接。Gateway API 和 Ceph RGW S3 已完成第 08 步交接。
- API VIP `172.22.92.100` 与业务池 `172.22.92.201–210` 的归属已确定，核对唯一宣告者和实际占用。
- 内部 DNS、信任、L2TP/IPsec 管理入口及公网 IPv4 可达性已核实，登记要发布的域名、协议和用户范围。

## 工作顺序

1. 复验 Service、EndpointSlice、CoreDNS 和实际网关路径。用 Cilium 控制器的 GatewayClass、Gateway、HTTPRoute/GRPCRoute 配置 Host、路径、TLS 终止和后端。
2. 按服务和环境登记独立 FQDN，在 Gateway 上按 hostname 匹配。内网 Web 使用 `*.k8s.internal.egon.top` 命名，逐个在内网 DNS 登记，验收管理 VPN 的访问。公网业务按获准 FQDN 在 PVE Nginx 的 443 入口配置转发，核对来源授权、回程、源 IP 与 IPv6。
3. 为实际公开的 FQDN 申请阿里云证书，内部端点由第 06 步内部 PKI 签发。使用完整证书链和独立私钥构造网关引用的 TLS Secret，验收 DNS、SNI、链完整性、权限和换证。PVE 管理证书按步骤 02 管理。
4. 按命名空间建立网络默认拒绝与必要放行。使用 Cilium 网关时分别核验外部到 ingress 身份、ingress 到应用的策略，以及应用到 DNS/数据服务的路径。
5. 为角色设置污点、亲和性、配额、PDB、优先级和真实物理拓扑标签。收集受控维护期间的请求结果。
6. 测试 HTTP/HTTPS/gRPC、长连接、WebSocket 等实际协议，验证客户端地址和代理头信任。公网 NAT 后的源地址以实测为准。启用 TLS passthrough 时核对后端看到的代理地址及审计需求。
7. 验证证书轮换、后端终止、网关节点重启和地址宣告切换，检查中止条件与回退路径。

Cilium Gateway API 和 Cilium Ingress 使用其管理的 Envoy 数据面，具体源地址与 NetworkPolicy 行为需要按对应实现验证。[官方流量路径与源地址说明](https://docs.cilium.io/en/stable/network/servicemesh/ingress-reference/)

## 独立子域名与路由

`k8s.internal.egon.top` 下的管理入口共用 Cilium Gateway VIP `172.22.92.201`。内网 DNS `172.22.92.11` 为各域名返回 VIP，证书 SAN 覆盖实际 hostname。已交付的日常入口如下。

| 服务 | 入口 | 路径与来源 |
| --- | --- | --- |
| Headlamp | `https://dashboard.k8s.internal.egon.top/` | 根路径返回 308 到 `/dashboard/`，保留应用 base URL。管理 VPN、admin。 |
| Hubble UI | `https://hubble.k8s.internal.egon.top/` | 根路径返回 308 到 `/hubble/`，保留应用 base URL。管理 VPN、admin。 |
| Rancher | `https://rancher.egon.top/` | 根路径由 PVE Nginx 转发到 Gateway。公网及登记的内网来源。 |
| RabbitMQ Test | `https://rabbit-test.k8s.internal.egon.top/` | 根路径和 `/api/...` 转发至测试管理面。管理 VPN、admin。 |
| RabbitMQ Prod | `https://rabbit-prod.k8s.internal.egon.top/` | 根路径和 `/api/...` 转发至生产管理面。管理 VPN、admin。 |
| RedisInsight | `https://redis.k8s.internal.egon.top/` | 根路径接入 RedisInsight。管理 VPN、admin。 |

`console.k8s.internal.egon.top` 为 Headlamp `/dashboard/` 和 Hubble `/hubble/` 提供内网兼容访问。RabbitMQ 与 RedisInsight 的授权、后端 TLS 和访问验收见[第 10 步本地连接手册](../../records/10-storage-and-data/2026-11-26-10-local-access.md)。

第 11 步为 Argo CD 与各应用登记各自域名，第 12 步为需通过 Gateway 访问的观测服务登记各自域名。Web UI 默认从各自的 `/` 提供服务。协议自带的路径按后端契约保留，例如 Loki 的 `/loki/api/v1/...`。

HTTPRoute 声明精确的 `hostnames` 并绑定对应 HTTPS listener。应用内有多个后端时再用 PathPrefix 分流。需要路径改写时，登记后端原生路径并用 `URLRewrite/ReplacePrefixMatch` 明确转换。未知 hostname 及未配置的路由按网关策略拒绝。

Rancher 使用 `https://rancher.egon.top` 的完整根路径，Helm `hostname` 和 Rancher `server-url` 沿用该域名。公网和私网均由 PVE Nginx 接入，再以固定上游 `172.22.92.201:443` 建立校验证书的 HTTPS，SNI 和 Host 均为 `rancher.egon.top`。Cilium HTTPRoute 按 `PathPrefix: /` 把 UI、认证 API 和 WebSocket 转发到 `cattle-system/rancher:80`。来源授权匹配 PVE 反代的 `172.22.92.1/32`，后端身份由 Rancher 验证。[Rancher agent 路径](https://github.com/rancher/rancher/blob/v2.15.3/cmd/agent/main.go#L267-L292)

管理域名沿用管理 VPN 和管理身份授权。按 hostname 登记允许的来源与身份，用 Cilium 策略限制网关到后端的流量。登录回调、WebSocket、静态资源和重定向使用应用登记的 hostname 与路径。Cookie 默认限定在当前主机，应用鉴权与浏览器 origin 按各域名单独验收。

Kubernetes 控制面通过已登记的 API VIP `172.22.92.100:6443` 完成 kubeadm、kubelet 和 CNI 自举。集群内数据库、AMQPS、存储与服务发现使用各自的协议端点和 Service DNS，Web 路径表登记它们实际提供的页面或 HTTP API。集群外 GitLab、Harbor、Nexus 与 Ceph 文件/对象服务的入口按对应阶段登记。

## 默认轮询负载均衡

提供同等服务能力的多个健康副本默认采用等权轮询（Round Robin）。PVE Nginx 的 HTTP upstream 使用等权 server，Cilium Gateway 的 Envoy upstream cluster 验收 `ROUND_ROBIN`，后端集合来自 Service 的 Ready EndpointSlice。Cilium v1.20.4 的 Gateway 转译代码已设置该算法，实施时检查所选发行版生成的 CiliumEnvoyConfig 和实际 Envoy 配置，升级时复验。[Cilium Gateway 负载均衡实现](https://github.com/cilium/cilium/blob/v1.20.4/operator/pkg/model/translation/envoy_cluster.go)

- HTTPRoute `backendRefs.weight` 表达多个 Service 间的流量比例，同一个 Service 内 Pod 的轮询由 Envoy endpoint 策略负责。日常发布使用等权配置，灰度按该次发布明确登记权重。
- Service 设置 `sessionAffinity: None`，多副本应用采用可跨副本使用的会话与共享密钥。WebSocket 和流式 gRPC 在建立连接时选择后端，已有长连接保持在该后端。
- 普通 ClusterIP/NodePort 的 Cilium eBPF 转发按自身支持的算法工作。要求请求级轮询的 HTTP 路径经 Gateway/Envoy，核对负载均衡发生的实际层次。MetalLB 与 kube-vip 负责 VIP 宣告/切换，记录与应用副本轮询各自的验收结果。
- PostgreSQL 写请求按 CNPG 主库角色进入 `-rw` Service，读副本按已选读策略接入。AMQP 连接和 Alertmanager HA 告警投递遵循各自协议及客户端规则，管理 Web 多副本入口采用上述轮询约定。
- 验收至少两个健康、等权副本，用带后端标识的响应或访问日志统计连续请求，再执行一个副本失效、恢复及滚动更新测试。记录活跃副本、分布、错误率和恢复耗时，单副本阶段记录为待扩副本验证。

## Headlamp、Rancher 与 Hubble 管理入口

1. 在第 08 步的 `cnpl-0801/internal` Gateway 上为两个原内网域名、Rancher 和共享 Console 兼容域名配置独立 HTTPS listener，共用 VIP `172.22.92.201`。Headlamp 和 Hubble 经两副本内部代理保留根路径重定向与 Hubble HTML base 修正。VPN 访问两个原域名沿用原认证方式，共享 Console 的 Hubble 路径保留 Basic Auth。
2. 先用 VPN 浏览器定向验收两个原域名，再切内网 DNS。客户端用 DNS 时直接到 VIP。PVE 对仍固定使用 `.104/.105` 的 VPN 客户端保留 TCP 443 DNAT，实际后端也走同一 Gateway。
3. PVE Nginx 的 Rancher 上游固定为 `.201:443` 并校验 SNI 和证书。Rancher 公网 DNS 指向 PVE 公网 IP，内部 DNS 指向 PVE 私网 `.1`，所以现有 Pod 和 Fleet 可以沿用同一个域名，经 PVE 进入 Cilium。复验 UI 登录、认证 WebSocket、Pod 回连、非管理来源拒绝和管理域名的公网拒绝。
4. 三个面板均通过后收口 07-04 旧入口。集群内用 [retire-legacy-panels](retire-legacy-panels) 删除三组 NodePort 和旧直连代理，PVE 端用 [pve-rancher-gateway](pve-rancher-gateway) 清理旧 Console 虚拟主机和 NodePort 上游。按实际回退点恢复相应声明、PVE 配置及 DNS，再复验。

### 首批操作入口

在 admin 上以 `ops` 执行，保留仓库相对目录。将 PVE Nginx 当前使用的两个域名证书链和对应私钥，以及 Hubble 的 `console-auth-07-04.htpasswd`，经受控通道放入 `0700` 的暂存目录。域名材料分别使用 `<hostname>.crt` 和 `<hostname>.key`，Hubble 哈希使用 `console.htpasswd`，文件权限均为 `0600`。

```bash
stage=pveprod/modules/gateway/stage-panels
"$stage" stage /path/to/private-material
"$stage" verify
```

脚本用独立的服务端字段管理器追加和撤回本批 listener。发布前服务端校验确认第 08 步探针 listener 仍在。DNS 保持原值时，可用 `stage-panels rollback` 撤回本批路由、策略和运行材料。TLS 续期时更新本批 Kubernetes TLS Secret，使用相同 SNI 复验两条入口和旧入口的信任链。

两个内网面板的 VPN 浏览器验收完成后，从 admin 的仓库根目录执行以下命令。切换和回退分别使用 `true` 与 `false`。切换前从 admin 复验路由，解析检查失败时 playbook 尝试恢复原 include 并重新加载区域。

```bash
cd pveprod/ansible
~/.venvs/cnpl-ansible/bin/ansible-playbook playbooks/k8s-access-dns.yml \
  -e '{"k8s_access_dns_console_gateway":true}'
```

切换和观察完成后，在 [DNS 主机变量](../../ansible/inventories/pveprod/host_vars/dns.yml)同步记录最终值，供 Ansible 常规重跑使用。

Gateway/TLS/路由声明随 Git 管理，Cilium 控制器通过已有 Helm release 升级。第 11 步新增 Argo CD 和第 12 步新增 Grafana 等管理入口沿用本节的域名、信任与来源验证流程。[第 11 步应用 Chart 与 GitOps](../delivery/README.md#应用-chart-与-gitops)

## Java 与 SPA 的业务路由

每个应用按环境登记独立 hostname。内网入口采用 `https://<app>.k8s.internal.egon.top/` 命名，测试与生产各自登记。HTTPRoute 按 hostname 匹配，将同源的 `/api` PathPrefix 路由到 Java Service，`/` 路由到对应 SPA Service。核对匹配优先级、前端构建 base、路由 basename 与后端 context path。SPA 的历史路由回退只覆盖本应用页面，API 404/5xx 保持后端状态。应用 Chart、构建与发布由[第 11 步](../delivery/README.md)交付。

网关只暴露业务 API 和页面；应用到 PostgreSQL `5432/TCP`、Redis `6379/TCP`（集群总线 `16379/TCP` 仅限同组 Pod）、RabbitMQ AMQPS `5671/TCP` 的通信按 namespace/身份和实际目标授权，TLS 在相应数据服务终止。数据库、Redis、AMQP、RabbitMQ 管理面、Java 管理/指标端点分别保持内部授权；浏览器不持有数据服务凭据。同步验证登录回调、Cookie/代理头信任、WebSocket 及实际文件上传大小与超时。

## 集群外文件服务入口

第 08 步的 RGW 直接使用 `storage02` 的 `172.22.92.107:443`。本步复验已登记的内部解析、VPN 去回程、端口授权和协议身份。主机 firewalld/PVE ACL 管理其来源，Kubernetes NetworkPolicy 覆盖 Pod 一侧的实际流量。NFS、SMB 和面向外部客户端的原生 CephFS 入口，随对应服务部署再开放并验收。[文件与对象服务](bootstrap.md#082-交付集群外文件与对象服务)

S3 的内部 CA 证书在 RGW 终止，验证客户端 SNI、链完整性及换证后的对象读写。Loki 部署时验证专用 Bucket 和应用身份。NFS/SMB 启用后按步骤 02 验证 VPN 和 SMB3 加密。S3 后续若需公开，先确认公网入口归属并验证 S3 Host、签名语义与回程。

## 完成标准

- 实际业务域名、路由、可信 TLS 和授权范围明确，成功和拒绝请求均有记录。
- 已发布子域名的登录、静态资源、深层刷新、回调、Cookie、WebSocket 和 API 路径通过。未知 hostname、未配置路由及越权访问按预期拒绝。多副本入口的轮询、失效摘除与恢复有实测记录。
- PVE 管理、Kubernetes API、仓库和数据端点通过各自登记的管理或业务路径访问。
- 两个原内网面板域名经 VPN 访问 Gateway，Rancher 公网及 Pod 回连经 PVE Nginx 转发到 Gateway。浏览器与可用的 agent 路径通过，旧 NodePort 与反代按资源归属清理，回退配置可取得。
- 同一业务 VIP、GatewayClass、HTTPRoute 和 TLS Secret 有唯一管理者，证书到期及换证责任明确。
- 源 IP、DNS、gRPC/长连接、证书更新与网关故障的验收符合实际应用要求。
- 已启用的集群外服务有 VPN 客户端的成功和拒绝记录。S3 证书轮换和 Kubernetes 网关停用后的独立访问各自留存证据。
- SPA 深层链接刷新、Java API 路由与状态码、应用到 PostgreSQL/Redis/RabbitMQ 的允许与拒绝路径通过，测试与生产命名空间互访被拒绝。

向步骤 10 交接应用到数据服务的策略和端点，向步骤 11 交接可复用的应用发布入口。
