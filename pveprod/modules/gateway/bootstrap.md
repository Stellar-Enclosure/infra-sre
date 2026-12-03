# 08 Gateway API 与 S3 对象存储

[部署总览](../../README.md) · [上一步](../kubernetes/README.md) · [下一步](README.md) · [完整选型分析](../../SELECTIONS.md)

ProdPVE92 已部署 Gateway 最小入口与 `business-files` Bucket。实际端点、访问方式、漂移和 S3 验收结果见[第 08 步执行记录](../../records/08-kubernetes/2026-11-25-08-gateway-rgw.md)。

本阶段在[第 07 步](../kubernetes/README.md)的交付基础上，启用 Cilium Gateway API，并通过 Ceph RGW 提供 S3 Bucket，供业务文件服务存取对象。第 07 步已交付的 RBD/CephFS CSI 继续提供集群内持久卷。网络沿用已确认的[方案 B](../../SELECTIONS.md#网络组合)。

RGW 和 Ceph daemon 由 cephadm 统一管理。存储主机重启须同时满足 Kubernetes 与 Ceph 的维护条件。

## 前置

- 第 07 步交接项全部通过：十节点 Ready、Ceph `HEALTH_OK` 且 CephFS/MDS 可用、RBD/CephFS PVC 验收、MetalLB 地址池可分配。
- 已取得 07-04 的 Helm release/values 清单，以及 `console.k8s.internal.egon.top` 的首级路径、`rancher.egon.top` 根路径入口、证书、NodePort、PVE 内部反代、agent 回连与学习 namespace 记录。
- 核对 `storage02` 的 `443/TCP`、Ceph 容量及 RGW 的内存余量，确认 S3 域名、TLS 证书和业务文件服务的访问来源。

## 08.1 Gateway API 最小入口

1. 安装与 Cilium 版本匹配的 Gateway API CRD，在 Git 中更新完整 Cilium values，用 Helm 升级 07-04 已有的 `cilium` release，启用 `gatewayAPI.enabled=true` 和 `l7Proxy=true`。核对现有网络、Hubble、镜像、资源与调度设置，按 [07-04 的升级流程](../kubernetes/README.md#helm-工具物料与升级)验证升级和恢复。
2. 核对 Gateway 生成的 LoadBalancer Service 由 MetalLB 从 `172.22.92.201–210` 分配地址，Cilium LB IPAM 保持未配置地址池。
3. 验证最小内部 HTTP/HTTPS 路径。第 09 步登记正式服务子域名，承接来源授权和入口切换。
4. 从现有 MetalLB 地址池分配 Gateway VIP，创建 `console.k8s.internal.egon.top` 的内部 HTTPS listener 与按首级路径匹配的 HTTPRoute。首期管理入口由 VPN 授权，后续按第 09 步登记的服务 hostname 接入。TLS Secret 放在 Gateway 所在 namespace，路由按 namespace 授权附着，HTTPRoute 放在各面板 namespace 并引用同 namespace 的 Service。Headlamp `/dashboard`、Hubble `/hubble` 保留前缀，Rancher 使用 `rancher.egon.top`，配置匹配该 hostname 的 HTTPS listener、证书和 `PathPrefix: /` 路由，原样转发 UI/API/WebSocket。先用定向解析验证 VIP 上的登录、日志、WebSocket、CA 信任及 agent 回连，保存 DNS/反代回退配置。核对后端实际收到的 Host、`X-Forwarded-Proto`、`X-Forwarded-Port` 与可信 `X-Forwarded-For`，网关缺少端口头时用该 HTTPS 路由的 filter 显式设置 `X-Forwarded-Port: 443`。
5. 按第 09 步验证 Envoy upstream 的 `ROUND_ROBIN`，对多 Ready 副本记录请求分布、失效摘除及恢复。首期单副本的面板登记实际副本数，多副本验收随扩容执行。[负载均衡约定](README.md#默认轮询负载均衡)

管理面板路径为 `VPN 管理端或获准组件 → MetalLB VIP → Cilium Gateway → 按 Host/首级路径选择 Service`。Rancher 继续使用 `tls=external` 和已登记的信任链，入口资源由本阶段的平台声明管理。Gateway 使用上游 Helm 管理的 ClusterIP Service。第 09 步切换验证后，清理 07-04 单独管理的临时 NodePort。每次变更记录 release revision 与完整外部 URL 的实际访问结果。

[Cilium Gateway API](https://docs.cilium.io/en/stable/network/servicemesh/gateway-api/gateway-api/)

<a id="082-交付集群外文件与对象服务"></a>

## 08.2 业务文件服务的 S3 Bucket

业务文件服务通过 S3 API 将上传的文件存入专用 Bucket，应用后端持有受限 S3 凭据，客户端通过应用接口访问文件。第 08 步用代表业务文件服务的 S3 客户端完成读写和权限验证，应用接入随第 11 步交付。

1. **部署 RGW。** 首期在 `storage02` 的 `172.22.92.107:443` 运行一个 RGW 实例。登记内网域名（候选 `s3.svc.internal.egon.top`），用匹配的证书由 RGW 终止 TLS，客户端使用 path-style S3。应用后端和获准的内网或 VPN 客户端直接访问该端点，S3 可独立于 Kubernetes API 和 Cilium Gateway 运行。[RGW HTTPS](https://docs.ceph.com/en/tentacle/cephadm/services/rgw/#setting-up-https)
2. **创建业务 Bucket 和身份。** 给业务文件服务独立凭据，按应用所需授予上传、读取、删除和必要的列表权限。登记配额、版本保留、生命周期和凭据轮换策略。后续消费者各自使用独立 Bucket 和身份。
3. **验收业务读写。** 用应用身份做普通和分段上传、下载及 SHA-256 校验，验证缺少凭据、访问其他 Bucket 及超出配额时被拒绝。重启 RGW 后复验现有对象读写，记录恢复时间。从集群外客户端在测试 Gateway 停用时重复读写，完整 Kubernetes API 停机验证安排在维护窗口。
4. **验证恢复。** 用测试对象演练误删恢复，校验恢复后内容及访问权限。备份覆盖对象和所需版本、RGW 用户和 Bucket 策略、证书及 cephadm 服务声明；异机恢复材料和最终演练交接给第 13 步。

记录普通和分段上传时的吞吐、延迟及宿主机 I/O。首期 RGW 为单实例，Ceph 后端三副本保护对象数据，端点恢复时间以 RGW 重启实测为准。

### 恢复 Dashboard 的 Object Gateway 管理配置

先在 `storage01` 和 `storage02` 分别生成信任文件。用当前 Manager 镜像里的原始 CA 文件加上宿主机的内网根 CA。

```bash
(
  set -e
  mgr=$(sudo podman ps --filter name=-mgr- --format '{{.Names}}')
  image=$(sudo podman inspect --format '{{.Image}}' "$mgr")
  bundle=$(mktemp)
  trap 'rm -f "$bundle"' EXIT
  sudo podman run --rm --pull=never --network=none --entrypoint /usr/bin/cat "$image" \
    /etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem > "$bundle"
  printf '\n' >> "$bundle"
  ca=/etc/pki/ca-trust/source/anchors/cnpl-lab-root-ca.crt
  cat "$ca" >> "$bundle"
  openssl verify -CAfile "$bundle" "$ca"
  sudo install -D -m 0644 "$bundle" /etc/ceph/cnpl-dashboard-trust/tls-ca-bundle.pem
)
```

在 `storage01` 导出当前 Manager 服务规格，检查其中的放置和其他参数，再依据 [mgr 服务声明](dashboard-mgr.yaml) 合并只读挂载和应用配置。cephadm 更新 Manager 容器时会触发主备切换。

```bash
sudo ceph orch ls --service_type mgr --export
sudo ceph orch apply -i dashboard-mgr.yaml --dry-run
sudo ceph orch apply -i dashboard-mgr.yaml
sudo ceph orch ps --service_name rgw.business-files
sudo ceph dashboard set-rgw-hostname business-files.storage02.ipbsgd s3.svc.internal.egon.top
sudo ceph dashboard get-rgw-api-ssl-verify
```

RGW 重建后，使用 `ceph orch ps` 返回的当前实例 ID，去掉 `rgw.` 前缀。若只更新了信任文件，先用 `ceph orch daemon redeploy` 重部署备用 Manager，确认就绪并切换主备后，再重部署另一台。确认 TLS 校验为 `True`，两台 Manager 轮流接管时都能在 Dashboard 的 **Object Gateway → Buckets** 中看到 `business-files`。

## 08.3 交付验收

| 交接项 | 应有证据 |
| --- | --- |
| 网关 | Gateway API CRD 与 Cilium 版本匹配，Gateway 地址由 MetalLB 分配，最小 HTTP/HTTPS 请求和策略正反测试通过。 |
| 业务文件 Bucket | 上传、下载、校验、删除及误删恢复通过。跨 Bucket 拒绝、配额和凭据轮换有实测记录。 |
| S3 入口 | 精确域名、固定端点、内网来源授权、TLS 验证及 RGW 重启恢复有记录。测试 Gateway 停用后从集群外重复读写通过，API 停机演练单独记录。 |
| 恢复 | 对象和版本、RGW 身份和策略、证书及服务声明已列入异机恢复清单。 |

步骤 09 复验 S3 域名、访问授权和证书轮换，第 11 步将业务文件服务接入 S3 Bucket。
