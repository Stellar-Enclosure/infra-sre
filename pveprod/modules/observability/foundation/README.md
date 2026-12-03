# 第 12 阶段观测底座

在 `admin` 以 `ops` 执行。本目录的入口核对登记的 Kubernetes 集群 UID、Cilium 节点选择器和 `observability` 所有权。将目录同步到管理端后运行：

```bash
./stage bootstrap
./stage metrics ./metrics-server.lock.json
./stage verify-metrics
```

- `bootstrap` 创建 `observability`、资源配额、双向默认拒绝策略及所需的端口例外。命名空间执行 Restricted v1.35，配额为五个 PVC、16 GiB RBD。Alertmanager 仅可向 `api.telegram.org:443` 发起外部 HTTPS。后续服务用 `observability.egon.top/component` 标签绑定各自策略。
- 第 06 步 CA 签发 `stage12-{grafana,prometheus,alertmanager,ingest}-tls`。四个叶证书位于 `observability`，Gateway listener 及 DNS 随 Wave 2 接入。浏览器或代理使用对应的独立 SNI 名称。内部 CA 公钥在 `stage12-internal-ca` ConfigMap，私钥由 `admin` 本机受控保管。
- `metrics` 通过只读 Harbor 机器人按 OCI 摘要拉取 Chart，复核本地包 SHA-256，运行 Helm lint 和服务端预检，再部署摘要锁定镜像。机器人材料由本阶段制品入口准备，Kubernetes 拉取 Secret 为 `observability/stage12-harbor-pull`。
- Metrics Server 向 kubelet 使用短主机名及逐节点签发 CA。CA 从已登记 SSH 主机读取，发布前逐台比对实时叶证书指纹。聚合 API 使用第 06 步 CA 和 `metrics-server.observability.svc` 证书。两段链路都校验 TLS。
- Metrics Server 限定在 `infra01/02`。本机 Pod 到本机 kubelet 保留 Pod 源地址，两个节点各添加一条 firewalld ingress 规则，来源为本节点 PodCIDR，目的为本节点 IP 的 TCP 10250，保留 kubelet 鉴权。规则同时写入 permanent 和 runtime，无需 reload。
- `verify-metrics` 等待 APIService Available，核对聚合 CA、10 节点采样、`kubectl top pods -A`，通过 Headlamp 实际 TLS 入口比较两轮 CPU 和内存数据的更新时间。

证书更新时可重跑对应入口，距到期两周内会重新签发。节点替换或 kubelet 证书变更后重跑 `metrics`，核对新 SSH 主机身份和 kubelet 服务证书，CA 内容变化会滚动部署。通过 `helm -n observability history metrics-server` 复核可用修订，故障时可回退到已有可用修订。完全退役该独立 release 时，另外撤销其两个 infra 主机上的精确防火墙规则。
